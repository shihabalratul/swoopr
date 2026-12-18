"""Always-on app: wake toggles, one command per wake, spoken yes/no confirmations."""

import asyncio

from swoopr.app import SwooprApp, confirm_answer, is_yes


def test_is_yes():
    assert is_yes("Yes.") and is_yes("yeah do it") and is_yes(" okay")
    assert not is_yes("no") and not is_yes(None) and not is_yes("not yet")


class FakeVoice:
    def __init__(self, *texts):
        self.texts = list(texts)

    async def listen_once(self, **kw):
        await asyncio.sleep(0)
        return self.texts.pop(0) if self.texts else "stop listening"


class Decider:
    """Stands in for the small decision model: commands start with a verb we know."""

    def __init__(self):
        self.asked = []

    async def complete(self, msgs, max_tokens=3):
        text = msgs[-1]["content"].split("LAST utterance: ")[-1]
        self.asked.append(text)
        verbs = ("'open", "'delete", "'close the", "'create", "'update")
        return "COMMAND" if text.lower().startswith(verbs) else "OTHER"


class FakeAgent:
    def __init__(self):
        self.executor = type("E", (), {"confirm": None})()
        self.goals = []

    async def warm(self):
        return {}

    async def run(self, goal, replay=True):
        self.goals.append(goal)
        ok = await self.executor.confirm("Delete 3 files?") if "delete" in goal else True
        return type("R", (), {"ok": ok, "say": None, "error": None})()


class FakeOverlay:
    def __init__(self):
        self.lips, self.on_event = [], None

    async def lip(self, state, text=None):
        self.lips.append(state)


async def test_keeps_listening_and_only_commands_reach_the_agent():
    ag, ov, dec = FakeAgent(), FakeOverlay(), Decider()
    voice = FakeVoice("open files", "yeah I'll call you back later", None,
                      "Swoopr, minimize this window", "open the downloads folder")
    app = SwooprApp(ag, voice, ov, decider=dec)
    assert app.wake() == "listening"
    await app.task
    assert [g.split("\n")[0] for g in ag.goals] == [
        "open files", "minimize this window", "open the downloads folder"]
    assert "Earlier in this session" in ag.goals[1] and "open files" in ag.goals[1]
    assert "minimize" not in " ".join(dec.asked)  # "Swoopr, ..." skips the decision model
    assert ov.lips[0] == "listen" and ov.lips[-1] == "idle"


async def test_decision_model_failure_means_ignore():
    class Broken:
        async def complete(self, *a, **k):
            raise TimeoutError

    ag = FakeAgent()
    app = SwooprApp(ag, FakeVoice("open files"), FakeOverlay(), decider=Broken())
    app.wake()
    await app.task
    assert ag.goals == []


def test_stop_phrases():
    from swoopr.app import STOP

    for t in ("stop listening", "Okay, stop listening.", "close", "bye bye", "That's all"):
        assert STOP.match(t), t
    assert not STOP.match("close the window") and not STOP.match("stop the music")


def test_confirm_answer_takes_only_short_yes_or_no():
    for t in ("Yes.", "yeah do it", "okay", "Go ahead."):
        assert confirm_answer(t) is True, t
    for t in ("no", "No, no.", "don't", "cancel", "wait", "okay wait don't", "not yet"):
        assert confirm_answer(t) is False, t
    # not answers: long speech (a correction, someone else talking), noise, a question
    for t in ("okay so I think we should not send that yet actually", "ha ha", "what's that?",
              "no, send it to Marco instead of Luca please", None, ""):
        assert confirm_answer(t) is None, t


async def test_chatter_does_not_answer_the_confirm_shelf():
    app = SwooprApp(FakeAgent(), FakeVoice(None), FakeOverlay(), decider=Decider())
    waiting = asyncio.ensure_future(app.confirm("Send it?"))
    await asyncio.sleep(0)
    assert app._offer_answer("okay so I think we should not send that yet actually") is False
    assert not waiting.done()  # still waiting for a real answer
    assert app._offer_answer("yes") is True
    assert await waiting is True


async def test_spoken_yes_and_no_answer_the_confirm_shelf():
    ag = FakeAgent()
    app = SwooprApp(ag, FakeVoice(None), FakeOverlay(), decider=Decider())
    assert await app.confirm("Delete 3 files?") is False  # silence = no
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


async def test_silence_and_chatter_do_nothing():
    ag, ov = FakeAgent(), FakeOverlay()
    app = SwooprApp(ag, FakeVoice(None, "so how was your day"), ov, decider=Decider())
    app.wake()
    await app.task
    assert ag.goals == [] and ov.lips == ["listen", "idle"]


async def test_a_correction_mid_task_stops_it_and_continues_with_context():
    class SlowAgent(FakeAgent):
        async def run(self, goal, replay=True):
            self.goals.append(goal)
            if goal == "update the description":
                await asyncio.sleep(5)  # still working when the correction comes
            return type("R", (), {"ok": True, "say": None, "error": None})()

    class TimedVoice(FakeVoice):
        async def listen_once(self, **kw):
            await asyncio.sleep(0.05)
            return self.texts.pop(0) if self.texts else "stop listening"

    ag = SlowAgent()
    voice = TimedVoice("update the description", "Swoopr, no, keep it, update the topics")
    app = SwooprApp(ag, voice, FakeOverlay(), decider=Decider())
    app.wake()
    await app.task
    assert ag.goals[0] == "update the description"
    assert ag.goals[1].startswith("no, keep it, update the topics")
    assert "update the description" in ag.goals[1] and "Earlier request" not in ag.goals[1]


def test_a_correction_leads_with_the_latest_words_not_the_first_task():
    from swoopr.app import corrected_goal

    said = ["Scroll left.", "Scroll right.", "I told you scroll right.", "Close this.",
            "No, close.", "Close all of this."]
    g = corrected_goal(said)
    assert g.startswith("Close all of this.")  # what to do now
    assert "Scroll left." in g  # the task it corrects, as context
    assert "Scroll right." not in g and "Close this." not in g  # older middle words dropped
    assert "No, close." in g  # the most recent ones kept
    assert "don't redo" in g.lower()
    assert corrected_goal(["open the doc"]) == "open the doc"


def test_scroll_motion_voice_commands():
    from swoopr.app import motion_command

    assert motion_command("scroll down slowly") == ("start", (1, "slow", False))
    assert motion_command("go through all the sections") == ("start", (1, "normal", True))
    assert motion_command("scroll up quickly")[1][:2] == (-1, "fast")
    assert motion_command("faster") == ("faster", None)
    assert motion_command("slow down") == ("slower", None)
    assert motion_command("scroll down a little") is None  # a single step, not a motion


async def test_scroll_motion_runs_until_stopped_and_speed_changes():
    from swoopr.app import ScrollMotion
    from swoopr.types import Image

    class D:
        notches = 0

        async def scroll(self, target, dy, **k):
            D.notches += 1

        async def screenshot(self, **k):
            return Image(bytes([D.notches % 255]), 1, 1)  # keeps changing: not the end

    m = ScrollMotion(D())
    m.start(1, "fast")
    await asyncio.sleep(0.35)
    m.faster()
    assert m.active and D.notches >= 2 and m.rate > ScrollMotion.SPEEDS["fast"]
    m.stop()
    n = D.notches
    await asyncio.sleep(0.2)
    assert not m.active and D.notches == n


async def test_new_task_while_busy_is_queued_not_interrupting():
    class SlowAgent(FakeAgent):
        async def run(self, goal, replay=True):
            self.goals.append(goal.split("\n")[0])
            await asyncio.sleep(0.3)
            return type("R", (), {"ok": True, "say": None, "error": None})()

    class Kind(Decider):
        async def complete(self, msgs, max_tokens=3):
            if "busy with a task" in msgs[0]["content"]:
                return "NEW"
            return await super().complete(msgs, max_tokens)

    class TimedVoice(FakeVoice):
        async def listen_once(self, **kw):
            await asyncio.sleep(0.05)
            if not self.texts:
                await asyncio.sleep(0.8)  # let the queue drain before stopping
                return "stop listening"
            return self.texts.pop(0)

    ag = SlowAgent()
    app = SwooprApp(ag, TimedVoice("open files", "open the music app"), FakeOverlay(),
                    decider=Kind())
    app.wake()
    await app.task
    assert ag.goals == ["open files", "open the music app"]  # both done, in order


async def test_a_sentence_cut_by_a_pause_waits_for_the_rest():
    class TimedVoice(FakeVoice):
        async def listen_once(self, **kw):
            await asyncio.sleep(0.05)
            return self.texts.pop(0) if self.texts else "stop listening"

    ag = FakeAgent()
    app = SwooprApp(ag, TimedVoice("open the", "courses page"), FakeOverlay(), decider=Decider())
    app.wake()
    await app.task
    assert [g.split("\n")[0] for g in ag.goals] == ["open the courses page"]



def test_decision_uses_the_planner_model():
    """The small executor model was the least accurate judge of who is being spoken to."""
    from swoopr.app import SwooprApp

    ag = FakeAgent()
    ag.planner_llm, ag.executor_llm = object(), object()
    assert SwooprApp(ag, FakeVoice(None), FakeOverlay()).decider is ag.planner_llm


def test_addressee_prompt_separates_mentioned_from_addressed():
    from swoopr.app import ADDRESSEE_PROMPT

    p = ADDRESSEE_PROMPT
    assert "MENTIONED" in p and "OTHER AI assistants" in p and "ABOUT Swoopr" in p


async def test_memory_keeps_two_hours_in_full_and_summarises_older():
    import time as _t

    class Summariser:
        async def complete(self, msgs, max_tokens=3):
            assert "open GitHub in Zen" in msgs[-1]["content"]
            return "Earlier the user opened GitHub in Zen Browser."

    app = SwooprApp(FakeAgent(), FakeVoice(None), FakeOverlay(), decider=Summariser())
    long_goal = "write to Marco that " + "the slides are ready " * 20
    now = _t.time()
    app.history = [(now - 3 * 3600, "user: open GitHub in Zen -> done: opened"),
                   (now - 600, f"user: {long_goal} -> done: sent")]
    await app._fold_old()
    assert app.summary == "Earlier the user opened GitHub in Zen Browser."
    assert len(app.history) == 1  # folded into the summary
    ctx = app.with_context("send it again")
    assert ctx.startswith("send it again")
    assert long_goal in ctx  # kept in full, not cut to 160 characters
    assert "opened GitHub in Zen Browser" in ctx and "already done" in ctx.lower()


async def test_memory_records_each_finished_task_in_full():
    app = SwooprApp(FakeAgent(), FakeVoice(None), FakeOverlay(), decider=Decider())
    goal = "open the report and " + "check every table " * 15
    await app._run(goal)
    assert len(app.history) == 1 and goal in app.history[0][1]


async def test_a_question_takes_the_next_utterance_as_its_answer():
    app = SwooprApp(FakeAgent(), FakeVoice(None), FakeOverlay(), decider=Decider())
    waiting = asyncio.ensure_future(app.ask("Which ticket type?"))
    await asyncio.sleep(0)
    assert app._offer_reply("student please") is True
    assert await waiting == "student please"
    assert app._offer_reply("anything") is False  # nothing waiting any more
