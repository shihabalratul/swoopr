"""Horizon overlay: scene timing/geometry, client protocol, mark steps, lip states."""

import json
import sys
from pathlib import Path

import pytest
from test_brain_support import FakeDesk, FakeServer, el

from swoopr.agent import Agent
from swoopr.brain.executor import Executor
from swoopr.brain.replay import ReplayCache
from swoopr.types import Image, Rect, Step
from swoopr.ui import scene as S
from swoopr.ui.overlay import Overlay

FAKE = str(Path(__file__).with_name("fake_overlay_app.py"))


# --------------------------------------------------------------------------- scene


def test_mark_timing_draw_on_hold_fade():
    m = S.Mark.from_json({"kind": "circle", "x": 10, "y": 10, "ttl": 2}, now=100.0)
    assert m.w == 48 and m.progress(100.0) == 0 and m.progress(100.0 + S.DRAW_ON_S) == 1
    assert m.alpha(101.0) == 1 and 0 < m.alpha(102.0 + S.FADE_S / 2) < 1
    assert m.dead(102.0 + S.FADE_S + 0.01) and not m.dead(101.0)


def test_mark_validation():
    with pytest.raises(ValueError):
        S.Mark.from_json({"kind": "smiley", "x": 1, "y": 1})
    with pytest.raises(ValueError):
        S.Mark.from_json({"kind": "arrow", "x": 1, "y": 1})  # needs a target point
    long = S.Mark.from_json({"kind": "label", "x": 1, "y": 1, "text": "x" * 200, "ttl": 999})
    assert len(long.text) == 80 and long.ttl == 60


def test_scene_keeps_only_a_few_marks_and_hides():
    sc = S.Scene()
    for i in range(S.MAX_MARKS + 2):
        sc.apply({"cmd": "mark", "kind": "box", "x": i, "y": 0, "w": 5, "h": 5}, now=1.0)
    assert len(sc.marks) == S.MAX_MARKS and sc.marks[0].x == 2
    assert sc.visible_marks(1.1)
    sc.apply({"cmd": "hide"}, 1.1)
    assert sc.visible_marks(1.1) == []
    sc.apply({"cmd": "show"}, 1.1)
    sc.prune(1.0 + S.DEFAULT_TTL_S + S.FADE_S + 1)
    assert sc.marks == []
    with pytest.raises(ValueError):
        sc.apply({"cmd": "explode"}, 1.0)


def test_lip_opens_sideways_first_then_taller():
    sc = S.Scene()
    sc.apply({"cmd": "lip", "state": "listen"}, 10.0)
    w, h, _ = sc.lip_geometry(10.0 + S.LIP_ANIM_S / 2)  # halfway: full width, height not yet
    assert w == pytest.approx(S.LIP["listen"][0]) and h == pytest.approx(S.LIP["idle"][1])
    assert sc.lip_geometry(10.0 + S.LIP_ANIM_S)[:2] == S.LIP["listen"][:2]
    sc.apply({"cmd": "lip", "state": "confirm", "text": "Delete 14 files?"}, 20.0)
    assert sc.lip_text == "Delete 14 files?" and sc.animating(20.1)
    with pytest.raises(ValueError):
        sc.set_lip("dancing", 0)


# --------------------------------------------------------------------------- client


@pytest.fixture
def ovl(tmp_path, monkeypatch):
    monkeypatch.setenv("SWOOPR_OVERLAY", "1")
    log = tmp_path / "cmds.jsonl"
    return Overlay([sys.executable, FAKE, str(log)]), log


def sent(log):
    return [json.loads(x)["cmd"] for x in log.read_text().splitlines()] if log.exists() else []


async def test_client_marks_and_hides_only_when_marks_are_up(ovl):
    o, log = ovl
    async with o.hidden():  # nothing drawn: no round trip at all
        pass
    assert (await o.lip("work"))["ok"]
    assert (await o.mark("circle", 100, 100, text="this one", ttl=3))["ok"]
    assert o.marks_visible() and o.size == (1920, 1080)
    async with o.hidden():
        pass
    assert not (await o.mark("smiley", 1, 1))["ok"]
    await o.close()
    assert sent(log) == ["lip", "mark", "hide", "show", "quit"]


async def test_client_disabled_or_broken_overlay_never_raises(tmp_path, monkeypatch):
    o = Overlay([sys.executable, "-c", "print('nope')"])
    assert not await o.start() and not o.available
    assert not (await o.mark("circle", 1, 1))["ok"]
    monkeypatch.setenv("SWOOPR_OVERLAY", "0")
    assert not Overlay([sys.executable, FAKE, str(tmp_path / "x")]).available


# --------------------------------------------------------------------------- mark steps


class RecOverlay:
    available = True
    origin = (0, 0)

    def __init__(self):
        self.calls = []

    async def mark(self, kind, x, y, **kw):
        self.calls.append((kind, x, y, kw))
        return {"ok": True}

    async def lip(self, state, text=None):
        self.calls.append(("lip", state))
        return {"ok": True}


async def test_mark_step_on_element_boxes_its_bounds():
    d = FakeDesk([el("e1", "button", "Settings", bounds=Rect(100, 50, 80, 30))])
    ex = Executor(d, None)
    ex.overlay = RecOverlay()
    r = await ex.run_step(Step(id=1, do="mark", target="e1", text="here"))
    assert r.ok and ex.overlay.calls == [("box", 96, 46, {"w": 88.0, "h": 38.0, "text": "here"})]
    r = await ex.run_step(Step(id=2, do="mark", target="e1", shape="circle"))
    kind, x, y, kw = ex.overlay.calls[-1]
    assert (kind, x, y) == ("circle", 140, 65) and kw["w"] == 50


async def test_mark_step_in_pixels_maps_frame_coords_and_arrow():
    ex = Executor(FakeDesk([]), None)
    ex.overlay = RecOverlay()
    ex.frame = Image(b"", 640, 360, coord_width=1280, coord_height=720)
    await ex.run_step(Step(id=1, do="mark", x=100, y=50, text="volume"))
    await ex.run_step(Step(id=2, do="mark", x=10, y=10, x2=100, y2=50))
    assert ex.overlay.calls[0][:3] == ("circle", 200, 100)
    assert ex.overlay.calls[1][0] == "arrow" and ex.overlay.calls[1][3]["x2"] == 200


async def test_mark_without_overlay_is_a_harmless_noop():
    r = await Executor(FakeDesk([]), None).run_step(Step(id=1, do="mark", target="e9"))
    assert r.ok and r.detail == "no overlay"


async def test_agent_lip_goes_work_then_idle(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[json.dumps({"done": True, "say": "ok"}) + "\n"]]
    llm = srv.llm(tmp_path)
    ov = RecOverlay()
    els = [el(f"e{i}", "button", f"B{i}") for i in range(4)]
    ag = Agent(FakeDesk(els), llm, llm, replay=ReplayCache(tmp_path / "r.json"), overlay=ov,
               vision=False)
    res = await ag.run("nothing to do")
    assert res.ok and [c for c in ov.calls if c[0] == "lip"] == [("lip", "work"), ("lip", "idle")]


async def test_capture_waits_until_marks_are_gone_from_the_frame():
    from contextlib import asynccontextmanager

    from swoopr.desktop.cul import CulDesktop

    marked, clean = Image(b"m", 4, 4, thumb=bytes([200]) * 48), Image(b"c", 4, 4, thumb=bytes(48))
    frames = iter([marked, marked, marked, clean])  # compositor lags behind the hide

    class C:
        async def grab(self, **k):
            return next(frames)

    class Ov:
        hid = shown = 0

        @asynccontextmanager
        async def hidden(self):
            Ov.hid += 1
            yield
            Ov.shown += 1

    img = await CulDesktop._grab_without_marks(C(), Ov(), 1280)
    assert img is clean and Ov.hid == Ov.shown == 1


# --------------------------------------------------------------------------- label placement


def test_label_goes_below_unless_that_covers_text_or_leaves_the_screen():
    m = S.Mark.from_json({"kind": "box", "x": 100, "y": 100, "w": 80, "h": 30, "text": "here"})
    assert S.place_label(m, 60, (1920, 1080)) == (100, 100 + 30 + S.LABEL_GAP + S.LABEL_H / 2)
    m.avoid = [(90, 135, 200, 20)]  # text right below the box
    x, y = S.place_label(m, 60, (1920, 1080))
    assert y < 100  # went above
    low = S.Mark.from_json({"kind": "box", "x": 100, "y": 1050, "w": 80, "h": 25, "text": "x"})
    assert S.place_label(low, 60, (1920, 1080))[1] < 1050  # no room below the screen edge


def test_arrow_label_sits_at_the_tail_not_on_the_target():
    m = S.Mark.from_json({"kind": "arrow", "x": 400, "y": 150, "x2": 280, "y2": 100, "text": "t"})
    x, y = S.place_label(m, 40, (1920, 1080))
    assert x == 400 and y > 150


def test_label_avoids_other_marks():
    a = S.Mark.from_json({"kind": "box", "x": 100, "y": 100, "w": 80, "h": 30, "text": "a"})
    b = S.Mark.from_json({"kind": "box", "x": 100, "y": 140, "w": 80, "h": 30})
    assert S.place_label(a, 60, (1920, 1080), [a, b])[1] < 100


async def test_element_mark_tells_overlay_which_nearby_text_to_avoid():
    els = [el("e1", "button", "+", bounds=Rect(80, 80, 100, 90)),
           el("e2", "label", "Count: 0", bounds=Rect(270, 130, 120, 30)),
           el("e3", "label", "Far away", bounds=Rect(1500, 900, 100, 30))]
    ex = Executor(FakeDesk(els), None)
    ex.overlay = RecOverlay()
    await ex.run_step(Step(id=1, do="mark", target="e1", text="press this"))
    assert ex.overlay.calls[0][3]["avoid"] == [[270, 130, 120, 30]]


# --------------------------------------------------------------------------- lip wiring


async def test_risky_step_raises_the_confirm_shelf_then_back_to_work():
    from swoopr.brain.executor import _confirm_title

    seen = []

    async def confirm(text):
        seen.append(("asked", text))
        return False

    d = FakeDesk([el("e1", "button", "Delete forever", bounds=Rect(0, 0, 10, 10))])
    ex = Executor(d, None, confirm=confirm)
    ex.overlay = RecOverlay()
    r = await ex.run_step(Step(id=1, do="click", target="e1", risk="high"))
    assert not r.ok
    lips = [c for c in ex.overlay.calls if c[0] == "lip"]
    assert lips[0] == ("lip", "confirm") and lips[-1] == ("lip", "work") and seen
    assert _confirm_title('click button "Delete forever"') == 'Click button "Delete forever"?'
    assert len(_confirm_title("x" * 90)) == 40


def test_listener_reports_speech_end_before_transcribing():
    from swoopr.voice.listener import Listener
    from swoopr.voice.vad import VadEvent

    order = []

    class Seg:
        active = False
        speech_chunks = 0
        min_silence_ms = 600

        def process(self, chunk):
            return [VadEvent("end", duration_ms=2000)] if chunk == "end" else []

    class Eng:
        def stop(self):
            order.append("stt")
            return "hello"

        def cancel(self):
            order.append("cancel")

    lis = Listener(Eng(), Seg(), on_speech_end=lambda: order.append("end"),
                   on_final=lambda t: order.append(t))
    lis.process("end")
    assert order == ["end", "stt", "hello"]


async def test_wayland_window_relative_bounds_mark_from_a_screenshot(tmp_path):
    """GNOME Wayland: AT-SPI bounds are window-relative -> the agent looks and marks by pixel."""
    srv = FakeServer()
    srv.stream_scripts = [
        [json.dumps({"id": 1, "do": "mark", "target": "e1", "text": "here"}) + "\n"],
        [json.dumps({"id": 2, "do": "mark", "x": 50, "y": 40, "text": "here"}) + "\n",
         json.dumps({"done": True, "say": "There"}) + "\n"],
    ]
    llm = srv.llm(tmp_path)

    class WaylandDesk(FakeDesk):
        BOUNDS_ARE_SCREEN = False

    els = [el(f"e{i}", "button", f"B{i}", bounds=Rect(10, 10, 20, 20)) for i in range(1, 5)]
    d = WaylandDesk(els)
    d.shot = Image(b"\xff\xd8", 100, 100, coord_width=200, coord_height=200)
    ov = RecOverlay()
    ag = Agent(d, llm, llm, replay=ReplayCache(tmp_path / "r.json"), overlay=ov,
               vision_settle_ms=0, vision_settle_poll_ms=0)
    res = await ag.run("show me B1")
    marks = [c for c in ov.calls if c[0] != "lip"]
    assert res.ok and marks == [("circle", 100, 80, {"w": 40.0, "text": "here"})]
    assert isinstance(srv.requests[1]["messages"][1]["content"], list)  # 2nd call had the image


def test_bounds_are_screen_defaults_by_session(monkeypatch):
    from swoopr.brain.executor import bounds_are_screen

    class D:
        pass

    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    assert not bounds_are_screen(D())
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    assert bounds_are_screen(D())
    D.BOUNDS_ARE_SCREEN = False
    assert not bounds_are_screen(D())
