"""Warm start: open capture/input devices and model connections before the first command."""

import httpx
from test_brain_support import FakeDesk, FakeServer

from swoopr.agent import Agent
from swoopr.brain.llm import LLM
from swoopr.brain.replay import ReplayCache
from swoopr.config import ModelConfig
from swoopr.desktop.cul import CulDesktop
from swoopr.types import Image


def mk_llm(tmp_path, handler):
    cfg = ModelConfig(base_url="http://fake.test/v1", api_key="k", model="m")
    return LLM(cfg, transport=httpx.MockTransport(handler), cache_dir=tmp_path)


async def test_llm_warm_is_header_only_and_never_raises(tmp_path):
    seen = []

    def ok(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, req.content))
        return httpx.Response(404)  # any answer means the connection is open

    assert await mk_llm(tmp_path, ok).warm()
    assert seen == [("HEAD", "/v1/models", b"")]

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    assert not await mk_llm(tmp_path, down).warm()


class FakeCap:
    def __init__(self, approved=True):
        self.approved, self.disabled_reason, self.grabs = approved, None, 0

    async def grab(self, **k):
        self.grabs += 1
        return Image(b"j", 320, 180, coord_width=1920, coord_height=1080)


async def test_cul_warm_opens_stream_only_when_already_approved(monkeypatch):
    monkeypatch.setenv("SWOOPR_CAPTURE", "screencast")
    d = CulDesktop("/nonexistent")
    d._cap = FakeCap()
    out = await d.warm()
    assert out["capture"] and d._cap.grabs == 1 and d._shot["screen"] == (1920, 1080)
    assert out["pointer"] is False and out["keyboard"] is False  # conftest: uinput off

    d2 = CulDesktop("/nonexistent")
    d2._cap = FakeCap(approved=False)  # never pop the share dialog from a warm start
    out2 = await d2.warm()
    assert "capture" not in out2 and d2._cap.grabs == 0


async def test_agent_warm_runs_desktop_and_models_once_each(tmp_path):
    hits = []

    def ok(req):
        hits.append(req.method)
        return httpx.Response(200)

    llm = mk_llm(tmp_path, ok)

    class WarmDesk(FakeDesk):
        warmed = 0

        async def warm(self):
            WarmDesk.warmed += 1
            return {"capture": True}

    events = []
    ag = Agent(WarmDesk([]), llm, llm, replay=ReplayCache(tmp_path / "r.json"),
               on_event=events.append)
    out = await ag.warm()
    assert out["capture"] and out["models"] and WarmDesk.warmed == 1 and hits == ["HEAD"]
    assert events[-1]["type"] == "warm"


async def test_agent_warm_tolerates_desktop_without_warm(tmp_path):
    srv = FakeServer()
    llm = srv.llm(tmp_path)  # fake server cannot answer HEAD: models just stay cold
    out = await Agent(FakeDesk([]), llm, llm, replay=ReplayCache(tmp_path / "r.json")).warm()
    assert out["models"] is False and "capture" not in out


async def test_mcp_state_reuses_one_agent_with_per_call_events_and_risk(monkeypatch):
    import swoopr.mcp.server as srvmod

    made = []

    class A:
        def __init__(self, desktop):
            self.desktop, self.on_event = desktop, None
            self.executor = type("E", (), {"confirm": None})()

    def fake_make(desktop, on_event, allow, factory):
        made.append(1)
        return A(desktop)

    monkeypatch.setattr(srvmod, "_make_agent", fake_make)
    st = srvmod._State(None, None)
    desk = object()
    a1 = st.get_agent(desk, print, False)
    a2 = st.get_agent(desk, repr, True)
    assert a1 is a2 and len(made) == 1 and a2.on_event is repr
    assert await a2.executor.confirm("send?") is True
