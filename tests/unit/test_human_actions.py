"""Every human input primitive, from a planned step down to Swoopr's own mouse/keyboard."""

from test_brain_support import FakeDesk

from swoopr.brain.executor import Executor
from swoopr.desktop.cul import CulDesktop
from swoopr.types import ActionResult, Image, Step


class Ptr:
    def __init__(self, log):
        self.log = log

    def glide(self, x, y, duration_s=0.25):
        self.log.append(("glide", x, y))

    def button(self, name, down):
        self.log.append(("button", name, down))

    def click(self, x, y, button="left", count=1):
        self.log.append(("click", x, y, button, count))

    def hscroll(self, x, y, dx):
        self.log.append(("hscroll", dx))

    def scroll(self, x, y, dy):
        self.log.append(("scroll", dy))


class Kb:
    def __init__(self, log):
        self.log = log

    def key_down(self, c):
        self.log.append(("down", c))

    def key_up(self, c):
        self.log.append(("up", c))

    def hold(self, c, s):
        self.log.append(("hold", c, s))

    def press(self, c):
        self.log.append(("press", c))


def desk(monkeypatch):
    import swoopr.desktop.cul as cul

    async def no_sleep(_):
        pass

    monkeypatch.setattr(cul.asyncio, "sleep", no_sleep)
    d, log = CulDesktop("/nonexistent"), []

    async def own_ptr():
        return Ptr(log)

    async def own_kb():
        return Kb(log)

    async def key(combo, observe=False):
        log.append(("press", combo))
        return ActionResult(True, "")

    d._own_pointer, d._own_keyboard, d.key = own_ptr, own_kb, key
    return d, log


async def test_pointer_primitives(monkeypatch):
    d, log = desk(monkeypatch)
    assert (await d.human("hover", x=5, y=6, duration_ms=300)).ok
    assert (await d.human("long_press", x=1, y=2)).ok
    assert (await d.human("click", x=3, y=4, keys="ctrl")).ok
    assert (await d.human("triple_click", x=3, y=4)).ok
    assert (await d.human("back_button", x=0, y=0)).ok
    assert log == [
        ("glide", 5, 6),
        ("glide", 1, 2), ("button", "left", True), ("button", "left", False),
        ("down", "ctrl"), ("click", 3, 4, "left", 1), ("up", "ctrl"),
        ("click", 3, 4, "left", 3),
        ("click", 0, 0, "back", 1),
    ]


async def test_keys_gestures_and_zoom(monkeypatch):
    d, log = desk(monkeypatch)
    await d.human("hold_key", keys="BackSpace", duration_ms=1500)
    await d.human("swipe", text="up")
    await d.human("zoom", x=10, y=10, text="2")
    await d.human("hscroll", x=1, y=1, text="9")
    assert log == [("hold", "BackSpace", 1.5), ("press", "super"),
                   ("down", "ctrl"), ("scroll", -2), ("up", "ctrl"), ("hscroll", 3)]
    assert not (await d.human("swipe", text="sideways")).ok


async def test_executor_maps_frame_pixels_for_human_steps():
    calls = []

    class D(FakeDesk):
        async def human(self, op, **kw):
            calls.append((op, kw["x"], kw["y"], kw["keys"]))
            return ActionResult(True, "")

    ex = Executor(D([]), None)
    ex.frame = Image(b"", 640, 360, coord_width=1280, coord_height=720)
    assert (await ex.run_step(Step(id=1, do="hover", x=100, y=50))).ok
    assert (await ex.run_step(Step(id=2, do="click", x=10, y=10, keys="ctrl"))).ok
    assert (await ex.run_step(Step(id=3, do="key_down", keys="shift"))).ok
    assert calls == [("hover", 200, 100, None), ("click", 20, 20, "ctrl"),
                     ("key_down", None, None, "shift")]
    assert not (await ex.run_step(Step(id=4, do="long_press"))).ok  # needs a point


async def test_step_that_changes_nothing_switches_to_its_other_way_at_once(monkeypatch):
    import swoopr.brain.executor as exm

    async def no_sleep(_):
        pass

    monkeypatch.setattr(exm.asyncio, "sleep", no_sleep)
    state = {"big": False}
    did = []

    class D(FakeDesk):
        async def key(self, combo, observe=False):
            did.append(("key", combo))  # this app ignores the shortcut
            return ActionResult(True, "")

        async def human(self, op, **kw):
            did.append((op, kw["x"], kw["y"]))
            state["big"] = True  # dragging the corner works
            return ActionResult(True, "")

        async def screenshot(self, **kw):
            return Image(bytes([200 if state["big"] else 10]) * 4, 2, 2,
                         thumb=bytes([200 if state["big"] else 10]) * 4)

    ex = Executor(D([]), None)
    ex.frame = Image(b"", 100, 100, coord_width=100, coord_height=100)
    step = Step.model_validate({"id": 1, "do": "shortcut", "keys": "super+Up", "alt": [
        {"do": "mouse_down", "x": 99, "y": 99}]})
    r = await ex.run_step(step)
    assert r.ok and did == [("key", "super+Up"), ("mouse_down", 99, 99)]
