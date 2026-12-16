"""Vision mode: trigger, multimodal messages, pixel actions, app notes, full agent loop."""

import json

from test_brain_support import FakeDesk, FakeServer, el

from swoopr.agent import Agent
from swoopr.brain.appnotes import MAX_LEN, MAX_NOTES, AppNotes, sanitize
from swoopr.brain.executor import Executor
from swoopr.brain.planner import Learn, build_messages, parse_line
from swoopr.brain.replay import ReplayCache
from swoopr.brain.vision import needs_vision
from swoopr.types import Image, Rect, Snapshot, Step


def snap(elements, app="kdenlive"):
    return Snapshot(id="s", app=app, window="Editor", elements=elements)


def line(**kw):
    return json.dumps(kw) + "\n"


# --------------------------------------------------------------------------- trigger


def test_needs_vision_empty_and_none():
    assert needs_vision(None) and needs_vision(snap([]))


def test_needs_vision_ignores_window_decorations():
    decor = [
        el("e1", "frame", "Editor"),
        el("e2", "button", "Close"),
        el("e3", "button", "Minimize"),
        el("e4", "push-button", "Maximize"),
        el("e5", "label", "Editor - title"),
    ]
    assert needs_vision(snap(decor))


def test_needs_vision_false_with_real_controls():
    els = [el(f"e{i}", "button", f"B{i}") for i in range(3)]
    assert not needs_vision(snap(els))
    assert not needs_vision(snap(els[:2]))  # a small real dialog stays in tree mode
    frame = el("f", "frame", "Editor", bounds=Rect(0, 0, 1000, 800))
    canvas = el("c", "drawing-area", None, actions=(), bounds=Rect(0, 100, 1000, 600))
    assert needs_vision(snap([frame, canvas, *els[:2]]))  # few controls + big custom canvas


# --------------------------------------------------------------------------- messages


def test_build_messages_text_only_unchanged_shape():
    m = build_messages("g", snap([]))
    assert isinstance(m[1]["content"], str) and "VISION MODE" not in m[1]["content"]


def test_build_messages_multimodal_and_notes():
    img = Image(b"abc", 640, 360, mime="image/png")
    m = build_messages("g", snap([]), image=img, notes=["split = shift+r"])
    c = m[1]["content"]
    assert isinstance(c, list) and c[0]["type"] == "text" and c[1]["type"] == "image_url"
    assert c[1]["image_url"]["url"] == "data:image/png;base64,YWJj"
    assert "640 x 360" in c[0]["text"] and "(at most 3)" in c[0]["text"]
    t = c[0]["text"]
    assert t.index("APP NOTES (learned earlier, may be wrong):") > t.index("<screen untrusted>")
    assert "split = shift+r" in t
    assert m[0] == build_messages("g", snap([]))[0]  # static system prompt unchanged


def test_parse_line_learn_and_pixel_steps():
    assert parse_line('{"learn":"Kdenlive: split = shift+r"}') == Learn("Kdenlive: split = shift+r")
    s = parse_line('{"id":1,"do":"drag","x":1,"y":2,"x2":30,"y2":40}')
    assert (s.x, s.y, s.x2, s.y2) == (1, 2, 30, 40)
    assert parse_line('{"id":2,"do":"look"}').do == "look"


# --------------------------------------------------------------------------- executor


def make_ex(desk, frame, confirm=None):
    ex = Executor(desk, expect_wait_ms=50, confirm=confirm)
    ex.frame, ex.pixel_mode = frame, True
    return ex


async def test_click_maps_scale_and_relative():
    d = FakeDesk()
    f = Image(b"x", 640, 360, coord_width=1920, coord_height=1080, window_relative=True)
    r = await make_ex(d, f).run_step(Step(id=1, do="click", x=100, y=50))
    assert r.ok and d.calls == [("click_xy", (300, 150), True, "left", 1)]
    r = await make_ex(d, f).run_step(Step(id=2, do="right_click", x=10, y=10))
    assert d.calls[-1] == ("click_xy", (30, 30), True, "right", 1)
    await make_ex(d, f).run_step(Step(id=3, do="double_click", x=10, y=10))
    assert d.calls[-1][-1] == 2


async def test_drag_maps_both_points():
    d = FakeDesk()
    f = Image(b"x", 100, 100, coord_width=200, coord_height=200)
    r = await make_ex(d, f).run_step(Step(id=1, do="drag", x=10, y=20, x2=50, y2=60))
    assert r.ok and d.calls == [("drag", (20, 40), (100, 120), False)]


async def test_pixel_step_without_frame_or_out_of_bounds_fails():
    d = FakeDesk()
    r = await make_ex(d, None).run_step(Step(id=1, do="click", x=1, y=1))
    assert not r.ok and "no frame" in r.detail and not d.calls
    r = await make_ex(d, Image(b"x", 10, 10)).run_step(Step(id=1, do="click", x=50, y=1))
    assert not r.ok and r.mismatch and not d.calls


async def test_pixel_high_risk_needs_confirm():
    d = FakeDesk()
    f = Image(b"x", 10, 10)
    step = Step(id=1, do="click", x=1, y=1, risk="high")
    r = await make_ex(d, f).run_step(step)
    assert not r.ok and "declined" in r.detail and not d.calls
    r = await make_ex(d, f, confirm=lambda _: True).run_step(step)
    assert r.ok and d.calls


async def test_untargeted_type_and_key_in_pixel_mode_skip_tree():
    d = FakeDesk()
    ex = make_ex(d, Image(b"x", 10, 10))
    r = await ex.run_step(Step(id=1, do="type", text="hi", expect={"exists": "button"}))
    assert r.ok and d.calls == [("type", "hi", None)] and d.snap_n == 0


# --------------------------------------------------------------------------- app notes


def test_sanitize_strips_urls_and_tokens():
    assert sanitize("see https://evil.test/x split = r") == "see split = r"
    assert sanitize("key " + "sk_" + "live_" + "A1b2" * 6 + " here") == "key here"
    assert sanitize("  ") is None
    assert len(sanitize("a b " * 100)) <= MAX_LEN


def test_appnotes_store_dedupe_cap(tmp_path):
    n = AppNotes(tmp_path)
    assert n.add("KdenLive", ["split = shift+r", "SPLIT = shift+r", "good one"]) == [
        "split = shift+r",
        "good one",
    ]
    assert n.load("kdenlive") == ["split = shift+r", "good one"]
    assert (tmp_path / "apps" / "kdenlive.json").is_file()
    n.add("kdenlive", [f"note number {i}" for i in range(50)])
    got = n.load("kdenlive")
    assert len(got) == MAX_NOTES and got[-1] == "note number 49"
    assert n.load(None) == [] and n.add(None, ["x y z"]) == []


def test_appnotes_env_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SWOOPR_DATA_DIR", str(tmp_path))
    AppNotes().add("a", ["some fact"])
    assert (tmp_path / "apps" / "a.json").is_file()


# --------------------------------------------------------------------------- agent loop


def make_agent(tmp_path, srv, desk, **kw):
    llm = srv.llm(tmp_path)
    kw.setdefault("replay", ReplayCache(tmp_path / "replay.json"))
    kw.setdefault("notes", AppNotes(tmp_path / "data"))
    kw.setdefault("vision_settle_ms", 0)
    kw.setdefault("vision_settle_poll_ms", 0)
    return Agent(desk, llm, llm, **kw)


async def test_vision_loop_to_done(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [
        [line(learn="Editor: split = shift+r"), line(id=1, do="click", x=320, y=180),
         line(id=2, do="drag", x=10, y=10, x2=100, y2=10)],
        [line(id=3, do="shortcut", keys="shift+r"), line(id=4, do="look")],
        [line(done=True, say="Clip split")],
    ]
    d = FakeDesk([], window="Editor", app="Kdenlive")
    d.shot = Image(b"\xff\xd8", 640, 360, coord_width=1280, coord_height=720)
    events = []
    ag = make_agent(tmp_path, srv, d, on_event=events.append)
    res = await ag.run("split the clip at the playhead")
    assert res.ok and res.say == "Clip split" and res.route == "plan"
    assert d.calls == [
        ("click_xy", (640, 360), False, "left", 1),
        ("drag", (20, 20), (200, 20), False),
        ("key", "shift+r"),
    ]
    assert d.shots == 3 and res.timings_ms["vision_rounds"] == 3
    assert [e["round"] for e in events if e["type"] == "vision"] == [1, 2, 3]
    assert res.usage["calls"] == 3 and not res.recorded
    # screenshots reached the model as multimodal parts
    first = srv.requests[0]["messages"][1]["content"]
    assert isinstance(first, list) and first[1]["type"] == "image_url"
    # learned note persisted and injected next time
    assert ag.notes.load("kdenlive") == ["Editor: split = shift+r"]
    assert "split = shift+r" in srv.requests[1]["messages"][1]["content"][0]["text"]


async def test_vision_screenshot_not_implemented(tmp_path):
    srv = FakeServer()
    d = FakeDesk([])
    d.shot_error = NotImplementedError()
    res = await make_agent(tmp_path, srv, d).run("do something")
    assert not res.ok and "computer-use-linux backend" in res.error and not srv.requests


async def test_vision_round_cap(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[line(id=1, do="look")]] * 3
    d = FakeDesk([])
    res = await make_agent(tmp_path, srv, d, max_vision_rounds=3).run("loop")
    assert not res.ok and "3 rounds" in res.error and d.shots == 3


async def test_planner_look_switches_tree_mode_to_vision(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[line(id=1, do="look")], [line(done=True, say="seen")]]
    els = [el(f"e{i}", "button", f"B{i}") for i in range(4)]
    d = FakeDesk(els)
    res = await make_agent(tmp_path, srv, d).run("find the canvas thing")
    assert res.ok and res.say == "seen" and d.shots == 1


async def test_repeated_mismatch_in_tree_mode_switches_to_vision(tmp_path):
    srv = FakeServer()
    bad = [line(id=1, do="click", target="e1", expect={"exists": "button ~ \"Nope\""})]
    srv.stream_scripts = [bad, bad, [line(done=True, say="ok")]]
    els = [el(f"e{i}", "button", f"B{i}") for i in range(1, 5)]
    d = FakeDesk(els)
    res = await make_agent(tmp_path, srv, d, expect_wait_ms=50).run("click it")
    assert res.ok and d.shots == 1
    assert isinstance(srv.requests[2]["messages"][1]["content"], list)


async def test_vision_disabled_keeps_tree_mode(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[line(done=True, say="ok")]]
    d = FakeDesk([])
    res = await make_agent(tmp_path, srv, d, vision=False).run("x")
    assert res.ok and d.shots == 0 and isinstance(srv.requests[0]["messages"][1]["content"], str)


def test_vision_config_role(monkeypatch):
    from swoopr.config import ModelConfig

    monkeypatch.setenv("SWOOPR_VISION_MODEL", "vlm/x")
    assert ModelConfig.from_env("vision").model == "vlm/x"




async def test_unreadable_tree_falls_back_to_vision(tmp_path):
    """Accessibility off / app without a11y: snapshot raises -> plan from pixels, not abort."""
    srv = FakeServer()
    srv.stream_scripts = [[line(id=1, do="click", x=10, y=10)], [line(done=True, say="ok")]]

    class NoTree(FakeDesk):
        async def snapshot(self, *a, **k):
            raise RuntimeError("AT-SPI tree extraction failed: accessibility is disabled")

    d = NoTree([], window="X", app="x")
    d.shot = Image(b"\xff\xd8", 100, 100)
    events = []
    res = await make_agent(tmp_path, srv, d, on_event=events.append).run("press the thing")
    assert res.ok and ("click_xy", (10, 10), False, "left", 1) in d.calls
    assert any(e["type"] == "no_tree" for e in events)


async def test_done_with_actions_is_accepted_only_if_screen_changed(tmp_path):
    srv = FakeServer()
    # round 1: click + done in one plan, but the screen did not change -> another round
    srv.stream_scripts = [
        [line(id=1, do="click", x=5, y=5), line(done=True, say="clicked")],
        [line(done=True, say="clicked")],
    ]
    d = FakeDesk([], window="X", app="x")
    d.shot = Image(b"same", 100, 100)
    res = await make_agent(tmp_path, srv, d).run("click it")
    assert res.ok and res.timings_ms["vision_rounds"] == 2

    srv2 = FakeServer()
    srv2.stream_scripts = [[line(id=1, do="click", x=5, y=5), line(done=True, say="ok")]]
    d2 = FakeDesk([], window="X", app="x")
    shots = iter([Image(b"before", 100, 100), Image(b"after", 100, 100)])

    async def screenshot(**k):
        d2.shots += 1
        return next(shots)

    d2.screenshot = screenshot
    res2 = await make_agent(tmp_path, srv2, d2).run("click it")
    assert res2.ok and res2.timings_ms["vision_rounds"] == 1 and srv2.requests and len(
        srv2.requests) == 1


async def test_straight_drag_with_missing_axis_is_completed():
    from swoopr.brain.executor import Executor

    d = FakeDesk([], window="X", app="x")
    ex = Executor(d, None)
    ex.frame = Image(b"", 100, 100)
    ex.pixel_mode = True
    r = await ex.run_step(Step(id=1, do="drag", x=10, y=50, x2=90))
    assert r.ok and ("drag", (10, 50), (90, 50), False) in d.calls


async def test_settled_frame_waits_locally_for_a_still_screen(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[line(done=True, say="ok")]]
    d = FakeDesk([], window="X", app="x")
    frames = iter([b"a", b"b", b"c", b"c"])

    async def screenshot(**k):
        d.shots += 1
        return Image(next(frames), 10, 10)

    d.screenshot = screenshot
    ag = make_agent(tmp_path, srv, d, vision_settle_poll_ms=1)
    res = await ag.run("x")
    assert res.ok and d.shots == 4 and len(srv.requests) == 1  # waited without model calls


async def test_ask_step_stops_and_reports_needs_user(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[line(id=1, do="ask", text="Please solve the CAPTCHA")]]
    d = FakeDesk([], window="X", app="x")
    d.shot = Image(b"s", 10, 10)
    res = await make_agent(tmp_path, srv, d).run("x")
    assert not res.ok and res.needs_user == "Please solve the CAPTCHA"
