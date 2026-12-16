"""Always-on app: wake toggles, one command per wake, spoken yes/no confirmations."""

import asyncio

from swoopr.app import SwooprApp, is_yes


def test_is_yes():
    assert is_yes("Yes.") and is_yes("yeah do it") and is_yes(" okay")
    assert not is_yes("no") and not is_yes(None) and not is_yes("not yet")


class FakeVoice:
    def __init__(self, *texts):
        self.texts = list(texts)

    async def listen_once(self, **kw):
        await asyncio.sleep(0)
        return self.texts.pop(0) if self.texts else None


class FakeAgent:
    def __init__(self):
        self.executor = type("E", (), {"confirm": None})()
        self.goals = []

    async def warm(self):
        return {}

    async def run(self, goal):
        self.goals.append(goal)
        ok = await self.executor.confirm("Delete 3 files?") if "delete" in goal else True
        return type("R", (), {"ok": ok, "say": None, "error": None})()


class FakeOverlay:
    def __init__(self):
        self.lips, self.on_event = [], None

    async def lip(self, state, text=None):
        self.lips.append(state)


async def test_wake_listens_once_runs_and_returns_to_idle():
    ag, ov = FakeAgent(), FakeOverlay()
    app = SwooprApp(ag, FakeVoice("open files"), ov)
    assert app.wake() == "listening"
    await app.task
    assert ag.goals == ["open files"] and ov.lips == ["listen", "idle"]


async def test_spoken_yes_and_no_answer_the_confirm_shelf():
    ag = FakeAgent()
    app = SwooprApp(ag, FakeVoice("delete the old logs", "yes please"), FakeOverlay())
    assert await app.confirm("Delete 3 files?") is False  # nothing queued -> silence = no
    app.voice = FakeVoice("delete the old logs", "yes")
    app.wake()
    await app.task
    assert ag.goals == ["delete the old logs"]


async def test_second_press_cancels_and_click_on_lip_wakes():
    class SlowVoice(FakeVoice):
        async def listen_once(self, **kw):
            await asyncio.sleep(10)

    ov = FakeOverlay()
    app = SwooprApp(FakeAgent(), SlowVoice(), ov)
    ov.on_event({"event": "click", "button": 1})
    await asyncio.sleep(0)
    assert app.wake() == "cancelled"
    await asyncio.gather(app.task, return_exceptions=True)
    assert ov.lips[-1] == "idle"


async def test_silence_after_wake_does_nothing():
    ag, ov = FakeAgent(), FakeOverlay()
    app = SwooprApp(ag, FakeVoice(None), ov)
    app.wake()
    await app.task
    assert ag.goals == [] and ov.lips == ["listen", "idle"]
