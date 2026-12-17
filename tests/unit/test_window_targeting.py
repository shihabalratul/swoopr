# ruff: noqa: E501
# ruff: noqa: E501
import asyncio

import pytest

from swoopr.agent import Agent
from swoopr.desktop import windowsel
from swoopr.desktop.atspi import parse_combo
from swoopr.desktop.fake import FakeDesktop, make_snapshot

WINS = [
    {"window_id": 1, "title": "Main stage", "app_id": "gnome-shell", "focused": True},
    {"window_id": 2, "title": "Notes - Editor", "app_id": "gedit", "focused": False},
    {"window_id": 3, "title": "Swoopr Scratch ab12", "app_id": "scratch_app.py", "focused": False},
]


def test_shell_never_focused_when_real_window_exists():
    assert windowsel.pick_window(WINS)["window_id"] == 3  # most recent real window
    wins = [dict(w) for w in WINS]
    wins[1]["focused"] = True
    assert windowsel.pick_window(wins)["window_id"] == 2  # active real window beats recency


def test_shell_only_falls_back_to_shell():
    assert windowsel.pick_window(WINS[:1])["app_id"] == "gnome-shell"
    assert windowsel.pick_window([]) is None


def test_query_matching():
    assert windowsel.pick_window(WINS, "scratch ab12")["window_id"] == 3
    assert windowsel.pick_window(WINS, r"Notes.*Editor")["window_id"] == 2
    assert windowsel.pick_window(WINS, "gedit")["window_id"] == 2
    assert windowsel.pick_window(WINS, "nonexistent") is None


def test_goal_detection():
    assert windowsel.find_in_text('In the window "Swoopr Scratch ab12", click Go', WINS) == "Swoopr Scratch ab12"
    assert windowsel.find_in_text("open gedit and type", WINS) == "gedit"
    assert windowsel.find_in_text("click the button", WINS) is None
    assert windowsel.find_in_text('click "Main stage"', WINS) is None  # shell is never auto-targeted


def test_parse_combo():
    assert parse_combo("Return") == [0xFF0D]
    assert parse_combo("ctrl+shift+T") == [0xFFE3, 0xFFE1, ord("t")]
    assert parse_combo("alt+F4") == [0xFFE9, 0xFFC1]
    with pytest.raises(ValueError):
        parse_combo("hyper+x")


def test_fake_snapshot_window_and_activate():
    async def go():
        d = FakeDesktop(make_snapshot([("button", "Go")]), windows=[dict(w) for w in WINS])
        await d.snapshot(window="scratch")
        assert d.actions[-1][2]["window"] == "scratch"
        with pytest.raises(LookupError):
            await d.snapshot(window="zzz")
        r = await d.activate("Notes")
        assert r.ok and (await d.windows())[1]["focused"]
        assert not (await d.activate("zzz")).ok

    asyncio.run(go())


def test_agent_uses_target_for_every_snapshot():
    class Boom:
        planner_llm = None

    async def go():
        d = FakeDesktop(make_snapshot([("button", "Go")]), windows=[dict(w) for w in WINS])
        a = Agent.__new__(Agent)
        a.desktop, a.window, a.target_window = d, None, None
        await a._resolve_target('In "Swoopr Scratch ab12" click Go')
        assert a.target_window == "Swoopr Scratch ab12"
        await a._snapshot()
        assert d.actions[-1][2]["window"] == "Swoopr Scratch ab12"
        a.window = "gedit"
        await a._resolve_target("anything")
        assert a.target_window == "gedit"  # explicit target wins

    asyncio.run(go())


def test_gnome_refuses_focus_so_agent_uses_the_overview(monkeypatch):
    """GNOME Wayland ignores activate(): Super -> wait for GNOME Shell's stage -> type -> Enter."""
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")

    class Desk:
        def __init__(self):
            self.focus, self.keys = "Claude", []

        async def activate(self, w):
            return type("R", (), {"ok": True, "detail": "ignored by GNOME"})()

        async def windows(self):
            return [{"title": t, "focused": t == self.focus}
                    for t in ("Claude", "Main stage", "GitHub — Zen Browser")]

        async def key(self, k):
            self.keys.append(k)
            if k == "super":
                self.focus = "Main stage"
            if k == "Return" and self.focus == "Main stage":
                self.focus = "GitHub — Zen Browser"

        async def type(self, text):
            assert self.focus == "Main stage"  # never types into an app
            self.keys.append(f"type:{text}")

    async def go():
        a = Agent.__new__(Agent)
        a.desktop, a.window, a.target_window = Desk(), "Zen", None
        await a._resolve_target("open github")
        assert a.desktop.focus.endswith("Zen Browser")
        assert a.desktop.keys == ["super", "type:Zen", "Return"]

    asyncio.run(go())


def test_overview_not_opening_types_nothing(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")

    class Desk:
        typed = []

        async def activate(self, w):
            return type("R", (), {"ok": True, "detail": ""})()

        async def windows(self):
            return [{"title": "Claude", "focused": True}]

        async def key(self, k):
            pass

        async def type(self, text):
            Desk.typed.append(text)

    async def go():
        a = Agent.__new__(Agent)
        a.desktop, a.window, a.target_window = Desk(), "Zen", None
        await a._resolve_target("x")
        assert Desk.typed == []

    asyncio.run(go())


def test_unfocusable_target_stops_early_with_a_clear_message(monkeypatch, tmp_path):
    """No 20 s of refused clicks: if the target can't be brought forward, say so and stop."""
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")  # no overview trick here
    from test_brain_support import FakeDesk, FakeServer

    from swoopr.brain.replay import ReplayCache

    class Desk(FakeDesk):
        async def windows(self):
            return [{"title": "Claude", "focused": True}, {"title": "Zen Browser", "focused": False}]

        async def activate(self, w):
            from swoopr.types import ActionResult

            return ActionResult(True, "ignored")

    srv = FakeServer()
    llm = srv.llm(tmp_path)
    ag = Agent(Desk([]), llm, llm, replay=ReplayCache(tmp_path / "r.json"), window="Zen")
    res = asyncio.run(ag.run("open github"))
    assert not res.ok and "couldn't bring 'Zen'" in res.error and not srv.requests
