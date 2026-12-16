from __future__ import annotations

import pytest
from mcp import Client

from swoopr.mcp.server import build_server, is_risky
from swoopr.types import ActionResult, Element, Image, Rect, Snapshot


class FakeDesk:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.started = 0
        self.closed = 0

    async def start(self):
        self.started += 1

    async def close(self):
        self.closed += 1

    def _snap(self) -> Snapshot:
        return Snapshot(
            id="s1", app="editor", window="Doc",
            elements=[
                Element("e1", "button", "Save", bounds=Rect(1, 2, 30, 10)),
                Element("e2", "button", "Send"),
                Element("e3", "entry", "Body", text="hello"),
            ],
        )

    async def snapshot(self, scope="focused_window", *, max_nodes=400):
        self.calls.append(("snapshot", scope))
        return self._snap()

    async def find(self, query, *, role=None, limit=10):
        return [e for e in self._snap().elements if query.lower() in (e.name or "").lower()][:limit]

    async def click(self, target, *, button="left", count=1, observe=False):
        self.calls.append(("click", target, button, count))
        return ActionResult(True, "clicked", route="fake")

    async def type(self, text, *, into=None, observe=False):
        self.calls.append(("type", text, into))
        return ActionResult(True)

    async def set_value(self, target, value, *, observe=False):
        return ActionResult(True)

    async def key(self, combo, *, observe=False):
        self.calls.append(("key", combo))
        return ActionResult(True)

    async def scroll(self, target, dy, *, observe=False):
        return ActionResult(True)

    async def launch(self, app, *, wait_window=10.0):
        self.calls.append(("launch", app))
        return ActionResult(True)

    async def open(self, uri):
        return ActionResult(True)

    async def windows(self):
        return [{"title": "Doc", "app": "editor", "focused": True}]

    async def screenshot(self, *, window_only=True, max_width=1280):
        return Image(b"\xff\xd8\xff", 1, 1)

    async def doctor(self):
        return {"backend": "fake"}


class FakeAgent:
    def __init__(self, desktop, on_event=None):
        self.on_event = on_event

    async def run(self, goal):
        for i in range(2):
            self.on_event(f"step {i} for {goal}")

        class R:
            ok = True
            say = "all done"

        return R()


@pytest.fixture
def desk():
    return FakeDesk()


@pytest.fixture
def server(desk):
    return build_server(lambda: desk, FakeAgent)


def text_of(res) -> str:
    return "\n".join(c.text for c in res.content if hasattr(c, "text"))


async def test_lists_tools(server):
    async with Client(server) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == {
        "observe", "act", "find", "screenshot", "windows", "do_task", "replay", "doctor", "mark",
    }


async def test_mark_tool_without_overlay_says_so(server):
    async with Client(server) as c:  # SWOOPR_OVERLAY=0 in unit tests
        t = text_of(await c.call_tool("mark", {"kind": "circle", "x": 10, "y": 10}))
    assert t.startswith("mark not shown")


async def test_instructions_warn_untrusted(server):
    from swoopr.mcp.server import INSTRUCTIONS

    assert "UNTRUSTED" in INSTRUCTIONS
    assert server.instructions == INSTRUCTIONS


async def test_observe_lazy_and_text(server, desk):
    assert desk.started == 0
    async with Client(server) as c:
        r = await c.call_tool("observe", {})
    assert desk.started == 1
    t = text_of(r)
    assert 'e1 button "Save"' in t and "snapshot=s1" in t


async def test_observe_query_filters(server):
    async with Client(server) as c:
        t = text_of(await c.call_tool("observe", {"query": "send"}))
    assert "e2" in t and "e1 " not in t


async def test_act_batch_and_state(server, desk):
    async with Client(server) as c:
        await c.call_tool("observe", {})
        r = await c.call_tool("act", {"actions": [
            {"do": "click", "target": "e1"}, {"do": "type", "text": "hi", "target": "e3"},
            {"do": "key", "keys": "ctrl+s"},
        ]})
    t = text_of(r)
    assert ("click", "e1", "left", 1) in desk.calls and ("key", "ctrl+s") in desk.calls
    assert "3. key: ok" in t and "--- state ---" in t


async def test_act_blocks_risky_without_confirm(server, desk):
    async with Client(server) as c:
        await c.call_tool("observe", {})
        t = text_of(await c.call_tool("act", {"actions": [{"do": "click", "target": "e2"}]}))
        assert "BLOCKED" in t and not any(x[0] == "click" for x in desk.calls)
        t = text_of(await c.call_tool(
            "act", {"actions": [{"do": "click", "target": "e2"}], "confirm": True}))
    assert any(x[0] == "click" for x in desk.calls)


async def test_find_windows_screenshot(server):
    async with Client(server) as c:
        assert "e2" in text_of(await c.call_tool("find", {"text": "send"}))
        assert "Doc" in text_of(await c.call_tool("windows", {}))
        r = await c.call_tool("screenshot", {})
    assert any(getattr(x, "type", "") == "image" for x in r.content)


async def test_do_task_delegates(server):
    async with Client(server) as c:
        t = text_of(await c.call_tool("do_task", {"goal": "open files"}))
    assert "all done" in t and "step 0 for open files" in t


async def test_doctor_tool(server):
    async with Client(server) as c:
        t = text_of(await c.call_tool("doctor", {}))
    assert "session" in t and "fake" in t


def test_is_risky():
    assert is_risky({"do": "click"}, "Send message")
    assert not is_risky({"do": "click"}, "Save")
    assert not is_risky({"do": "launch", "app": "x"}, None)
