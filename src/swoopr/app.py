"""The always-on Swoopr app: the Horizon lip sits on the bottom edge; press the shortcut (default
Super+/) or click the lip, say what you want, and Swoopr does it. No terminal, no typing.

- One instance per user, controlled through a unix socket ($XDG_RUNTIME_DIR/swoopr.sock):
  ``swoopr wake`` (what the shortcut runs) opens the mic for ONE command; pressing it again while
  Swoopr listens or works cancels that.
- The mic is only open while the lip shows "listen": nothing is heard otherwise.
- Risky steps raise the confirm shelf and wait for a short spoken "yes"; "no" or silence = no,
  and longer speech is not taken as an answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|confirm|confirmed|correct)\b",
                 re.I)


STOP = re.compile(r"^\W*(?:ok(?:ay)?\W+)?(?:swoopr\W+)?(?:stop listening|close|go to sleep|"
                  r"goodbye|bye(?: bye)?|that'?s all|stop)\W*$", re.I)
NAMED = re.compile(r"^\W*(?:hey\W+|ok(?:ay)?\W+)?(?:swoopr|swooper|super|swupper)\b[\s,.:!-]*",
                   re.I)
ADDRESSEE_PROMPT = (
    "You filter a voice stream for Swoopr, an assistant that operates the user's computer "
    "(apps, browser, files, windows). The microphone hears everything in the room: the user "
    "talking to Swoopr, to people, to OTHER AI assistants (for example a chat app in voice "
    "mode), the replies of those assistants, calls and media. Decide if the LAST utterance is "
    "meant for Swoopr.\n\n"
    "COMMAND (for Swoopr):\n"
    "- Any request to do, open, type, send, click, scroll, check or show something on the "
    "computer, even short ('open Disk Manager', 'third option', 'enter', 'go back') and even "
    "if it repeats an earlier command (a retry).\n"
    "- Asking Swoopr to pass words on: 'tell Claude he did a good job', 'ask him which model "
    "he uses', 'write to Anna that I'm late'. The person or app is only MENTIONED; Swoopr is "
    "the one asked.\n"
    "- Reactions to what Swoopr is doing or just did: corrections ('no, inside StudyWise', "
    "'no, don't scroll'), stopping ('stop it', 'let's stop'), complaints about that task ('it "
    "doesn't work', 'why is it not working?'), follow-ups ('a little more', 'back again'), "
    "answers to a question Swoopr asked.\n"
    "- The rest of a command that was cut off (the earlier command ends mid-sentence).\n\n"
    "OTHER (not for Swoopr):\n"
    "- Speaking directly TO another assistant or a person ('Claude, great job', 'you did a "
    "really good job actually', 'did you see my last messages?', 'do you know when it's "
    "ready?').\n"
    "- Talking ABOUT Swoopr or its design rather than giving it a task: how it should work, "
    "what it gets wrong in general, ideas, costs ('it fails in multi-step tasks', 'it should "
    "cache everything', 'the frames from the stream').\n"
    "- What an assistant or a recording says: replies, status, offers, questions back ('I'll "
    "look into that', 'still on it', 'noted', 'could you clarify?', 'welcome to the show', "
    "tutorials).\n"
    "- A bare list of names; 'okay', 'yeah', 'nice', 'let's go' and other filler on their "
    "own; thinking aloud; lyrics.\n\n"
    "Answer with exactly one word: COMMAND or OTHER."
)
KIND_PROMPT = (
    "Swoopr (a computer-operating assistant) is busy with a task. The user just said something "
    "to it. Is it a CORRECTION of the current task (changes, stops or redirects it: 'no, keep "
    "the description', 'not that one', 'stop'), a NEW task to do after it ('also open my "
    "email', 'then play music'), or NONE: it changes nothing about the work (acknowledgements "
    "like 'okay', 'yes', 'good', 'nice', thinking aloud, unfinished words). Answer with exactly "
    "one word: CORRECTION, NEW or NONE."
)


async def task_kind(llm: Any, text: str, current: str) -> str:
    """While busy: "correction" (interrupt and redo), "new" (queue it) or "none" (let the work
    go on: 'okay', 'yes'). Errors -> correction."""
    msgs = [{"role": "system", "content": KIND_PROMPT},
            {"role": "user", "content": f"Current task: {current!r}\nUser now says: {text!r}"}]
    try:
        out = await asyncio.wait_for(llm.complete(msgs, max_tokens=3), 6.0)
    except Exception:  # noqa: BLE001
        return "correction"
    word = out.strip().upper()
    return "new" if word.startswith("NEW") else "none" if word.startswith("NONE") else "correction"


def corrected_goal(said: list[str]) -> str:
    """The goal after corrections: the user's LATEST words first, the task they interrupt (and
    the one before them) only as context. Leading with the first words made the planner redo
    them: "Scroll left" + "Scroll right" + "Close this" scrolled left again."""
    if len(said) == 1:
        return said[0]
    before = "; ".join(repr(s) for s in said[-2:-1] if s != said[0])
    return (f"{said[-1]}\n\n(Said while you were working on {said[0]!r}"
            + (f", after {before}" if before else "")
            + ". Do what these latest words ask, from the screen as it is now; use the earlier "
            "words only to understand them. Don't redo earlier steps unless asked.)")


MEMORY_FULL_S = 2 * 3600  # owner's choice: the last two hours word for word
SUMMARY_PROMPT = (
    "You keep the memory of a computer assistant's session. Merge the summary so far and the "
    "older commands into one short summary (at most 8 lines): what the user asked for and what "
    "happened. Keep names of apps, files, websites, people and any details the user gave. "
    "Output only the summary."
)


_MOTION_START = re.compile(
    r"\b(?:(keep|continue|start)\s+)?scroll(?:ing)?\s*(down|up)?\b(.*)", re.I)
_CONT = re.compile(r"\b(slow(?:ly)?|keep|continu|until|all the way|through|all (?:the )?"
                   r"sections|to the (?:end|bottom|top)|fast(?:er)?|quick(?:ly)?)", re.I)
_STOP_MOTION = re.compile(r"^\W*(?:ok(?:ay)?\W+)?(stop|pause|wait|hold on|enough|that'?s "
                          r"(?:good|enough)|there)\b", re.I)
_FASTER = re.compile(r"\b(faster|speed (?:it )?up|quicker|more speed)\b", re.I)
_SLOWER = re.compile(r"\b(slower|slow (?:it )?down|less fast)\b", re.I)


class ScrollMotion:
    """Continuous scrolling at a speed the user steers by voice: "scroll down slowly",
    "faster", "slower", "stop", "go through all the sections" (stops when the page stops
    moving). One wheel notch at a time at an even rhythm, so it never jumps."""

    SPEEDS = {"slow": 2.0, "normal": 4.0, "fast": 9.0}  # notches per second

    def __init__(self, desktop: Any) -> None:
        self.desktop = desktop
        self.task: asyncio.Task | None = None
        self.rate = 4.0
        self.direction = 1
        self.to_end = False

    @property
    def active(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self, direction: int, speed: str = "normal", to_end: bool = False) -> None:
        self.stop()
        self.direction, self.rate, self.to_end = direction, self.SPEEDS[speed], to_end
        self.task = asyncio.ensure_future(self._run())

    def faster(self) -> None:
        self.rate = min(self.rate * 1.6, 30.0)

    def slower(self) -> None:
        self.rate = max(self.rate / 1.6, 0.5)

    def stop(self) -> None:
        if self.active:
            self.task.cancel()
        self.task = None

    async def _run(self) -> None:
        last_frame, still, t_check = None, 0, time.monotonic()
        loop_end = time.monotonic() + 600  # never runs away forever
        while time.monotonic() < loop_end:
            await self.desktop.scroll(None, 3 * self.direction)  # one notch
            await asyncio.sleep(1.0 / self.rate)
            if time.monotonic() - t_check >= 1.0:  # end of the page? (frame stopped moving)
                t_check = time.monotonic()
                try:
                    frame = await self.desktop.screenshot(window_only=True, max_width=320)
                except Exception:  # noqa: BLE001
                    continue
                still = still + 1 if last_frame is not None and not frame.differs(
                    last_frame, tol=0.5) else 0
                last_frame = frame
                if still >= 2:
                    print("  scroll: reached the end", flush=True)
                    return


_STOP_ANY = re.compile(r"\b(stop|enough|pause|wait|hold on|halt)\b", re.I)
_DANGLING = {"the", "a", "an", "to", "and", "or", "of", "in", "on", "at", "with", "for", "into",
             "my", "your", "this", "that", "then", "but", "so", "from", "go", "open", "click"}


def is_incomplete(text: str) -> bool:
    """A sentence cut off by a pause ("Go to the", "open the", "and then..."): wait for the
    rest instead of acting on half of it."""
    t = text.strip()
    if t.endswith(("...", "…")):
        return True
    words = re.findall(r"[\w']+", t.lower())
    return bool(words) and t[-1:] not in ".!?" and words[-1] in _DANGLING and len(words) <= 12


def motion_command(text: str) -> tuple[str, Any] | None:
    """Voice control of continuous scrolling, no model: ("start", (dir, speed, to_end)) /
    ("faster",) / ("slower",) / ("stop",) or None."""
    t = text.strip().lower()
    if _FASTER.search(t):
        return ("faster", None)
    if _SLOWER.search(t) and "scroll" not in t:
        return ("slower", None)
    if re.search(r"\b(go|read|move)\s+through\s+(all\s+)?(the\s+)?(sections|page|"
                 r"whole page)|all the way (down|to the bottom)", t):
        return ("start", (1, "slow" if "slow" in t else "normal", True))
    m = _MOTION_START.search(t)
    if m and (m.group(1) or _CONT.search(m.group(3) or "") or _CONT.search(t[:m.start()])):
        if re.search(r"\b(little|bit|slightly)\b", t) and not m.group(1):
            return None  # "scroll down a little" stays a single step
        direction = -1 if (m.group(2) or "").lower() == "up" or "to the top" in t else 1
        speed = "slow" if "slow" in t else "fast" if re.search(r"\b(fast|quick)", t) else "normal"
        to_end = bool(re.search(r"until|all the way|through|sections|to the (end|bottom|top)", t))
        return ("start", (direction, speed, to_end))
    return None


def _is_nav(text: str) -> bool:
    from swoopr.agent import parse_scroll

    return parse_scroll(text) is not None


def socket_path() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/swoopr-{os.getuid()}"
    return Path(base) / "swoopr.sock"


_NO = re.compile(r"\b(no|nope|nah|not|don'?t|do not|cancel|stop|wait|never ?mind|abort)\b", re.I)


def confirm_answer(text: str | None) -> bool | None:
    """A spoken answer to "Send it?": True (yes), False (no), or None when it is no answer at all
    (a longer sentence such as a correction, someone else talking, noise, a question). A "yes"
    with any "no/wait/don't" in it is a no: when unsure, don't do the risky step."""
    t = (text or "").strip()
    if not t or len(t.split()) > 6:
        return None
    if _NO.search(t):
        return False
    return True if YES.match(t) else None


def is_yes(text: str | None) -> bool:
    return confirm_answer(text) is True


class VoiceInput:
    """Opens the mic for exactly one utterance (VAD start -> end -> transcript)."""

    def __init__(self, engine: Any, device: str | int | None = None) -> None:
        self.engine = engine
        self.device = device
        self.loaded = False

    async def load(self) -> None:
        if not self.loaded:
            await asyncio.to_thread(self.engine.load)
            self.loaded = True

    async def listen_once(self, start_timeout: float = 6.0, max_s: float = 20.0,
                          cancel: threading.Event | None = None) -> str | None:
        await self.load()
        return await asyncio.to_thread(self._capture, start_timeout, max_s,
                                       cancel or threading.Event())

    def _capture(self, start_timeout: float, max_s: float, cancel: threading.Event) -> str | None:
        from swoopr.voice.listener import Listener
        from swoopr.voice.mic import Microphone

        out: list[str | None] = [None]
        started, done = threading.Event(), threading.Event()

        def final(text: str) -> None:
            out[0] = text
            done.set()

        # 0.4 s minimum: breathing, clicks and room noise are not commands
        lis = Listener(self.engine, on_speech_start=started.set, on_final=final, min_speech_ms=400,
                       min_silence_ms=400)  # end of a sentence after 0.4 s of quiet (was 0.6)
        self.listener = lis
        mic = Microphone(self.device)
        mic.start()
        t0 = time.monotonic()
        try:
            for chunk in mic.chunks():
                lis.process(chunk)
                el = time.monotonic() - t0
                if done.is_set() or cancel.is_set() or el > max_s:
                    break
                if not started.is_set() and el > start_timeout:
                    break  # pressed the shortcut but said nothing
        finally:
            mic.stop()
            if not done.is_set():
                with contextlib.suppress(Exception):
                    self.engine.cancel()
        return out[0]


async def is_for_swoopr(llm: Any, text: str, recent: list[str], state: str = "") -> bool:
    """Small decision model: is this utterance for Swoopr? Errors -> no (never act blind)."""
    ctx = "\n".join(f"- {r}" for r in recent[-3:]) or "- (none)"
    msgs = [
        {"role": "system", "content": ADDRESSEE_PROMPT},
        {"role": "user", "content": f"Earlier commands to Swoopr:\n{ctx}\n"
                                    f"Swoopr right now: {state or 'idle'}\n\n"
                                    f"LAST utterance: {text!r}"},
    ]
    try:
        out = await asyncio.wait_for(llm.complete(msgs, max_tokens=3), 6.0)
    except Exception:  # noqa: BLE001 - no decision = do nothing
        return False
    return out.strip().upper().startswith("COMMAND")


class SwooprApp:
    def __init__(self, agent: Any, voice: VoiceInput, overlay: Any,
                 decider: Any = None) -> None:
        self.agent = agent
        self.voice = voice
        self.overlay = overlay
        if decider is None:
            # The planner model, not the small fast one: on 193 real utterances the small one
            # (racing it, it answered first 62% of the time) was right 76%, the planner 97%
            # with ADDRESSEE_PROMPT. Its own backup still covers a slow start, and when idle the
            # plan already starts while it decides.
            decider = getattr(agent, "planner_llm", None) or getattr(agent, "executor_llm", None)
        self.decider = decider
        self.recent: list[str] = []
        # The session's conversation: (time, "user: <words> -> done: <outcome>"). The last
        # MEMORY_FULL_S seconds stay word for word; older entries fold into self.summary.
        self.history: list[tuple[float, str]] = []
        self.summary = ""
        self._folding = False
        self.queue: list[str] = []
        self.said: list[str] = []  # the user's own words for the current task (+ corrections)
        self._fragment: tuple[str, float] | None = None  # an unfinished sentence
        self.next_run: asyncio.Task | None = None
        self.active: asyncio.Task | None = None  # the task acting on screen right now
        self.last: tuple[str, bool, str, float] | None = None  # text, ok, outcome, when
        self.task: asyncio.Task | None = None
        self.working: str | None = None
        self.motion = ScrollMotion(getattr(agent, "desktop", None))
        self._answer: asyncio.Future | None = None
        self._cancel = threading.Event()
        agent.executor.confirm = self.confirm
        agent.ask_fn = self.ask  # a question mid-task waits for the spoken answer
        self._reply: asyncio.Future | None = None
        if overlay is not None:
            overlay.on_event = self._on_overlay_event

    async def _refresh_hints(self) -> None:
        """Give speech recognition the names on screen (windows, apps), at most every 20 s."""
        eng = getattr(self.voice, "engine", None)
        if eng is None or not hasattr(eng, "hints"):
            return
        now = time.monotonic()
        if now - getattr(self, "_hints_at", -99.0) < 20:
            return
        self._hints_at = now
        names: list[str] = ["Swoopr"]
        try:
            for w in await self.agent.desktop.windows():
                t = str(w.get("title") or "")
                names += [p.strip() for p in re.split(r"[—–|·:-]", t) if 2 < len(p.strip()) < 30]
        except Exception:  # noqa: BLE001
            pass
        try:
            from swoopr.desktop.launch import list_desktop_apps

            apps = await asyncio.to_thread(list_desktop_apps)
            names += [str(a.get("name") or "") for a in apps][:80]
        except Exception:  # noqa: BLE001
            pass
        eng.hints = list(dict.fromkeys(n for n in names if n))

    def with_context(self, text: str) -> str:
        """The session so far, so follow-ups ("now send it", "the same file") make sense: the
        last two hours word for word, anything older as a summary. Marked as already done so
        the planner reads it as context, never as more to do."""
        if not self.history and not self.summary:
            return text
        parts = []
        if self.summary:
            parts.append(f"Summary of earlier: {self.summary}")
        parts += [f"- [{time.strftime('%H:%M', time.localtime(t))}] {h}" for t, h in self.history]
        return (f"{text}\n\n(Earlier in this session, oldest first. All of it is already done: "
                "use it only to understand what the user refers to; never redo it.\n"
                + "\n".join(parts) + ")")

    async def _fold_old(self) -> None:
        """Fold conversation older than MEMORY_FULL_S into the summary (one model call). On any
        error the entries stay as they are: nothing is dropped."""
        cut = time.time() - MEMORY_FULL_S
        old = [h for t, h in self.history if t < cut]
        if not old or self._folding or self.decider is None:
            return
        self._folding = True
        try:
            msgs = [{"role": "system", "content": SUMMARY_PROMPT},
                    {"role": "user", "content": (f"Summary so far: {self.summary or '(none)'}\n"
                                                 "Older commands:\n" + "\n".join(old))}]
            out = (await asyncio.wait_for(self.decider.complete(msgs, max_tokens=500), 30)).strip()
            if out:
                self.summary = out
                self.history = [(t, h) for t, h in self.history if t >= cut]
        except Exception as e:  # noqa: BLE001 - memory must never break the app
            print(f"  (memory summary failed: {type(e).__name__})", flush=True)
        finally:
            self._folding = False

    def state(self) -> str:
        """What Swoopr is doing / just did, for the "is this for me?" decision."""
        if self.working:
            return f"working on {self.working!r} right now"
        if self.last is None:
            return "idle, listening for a command"
        text, ok, outcome, when = self.last
        ago = int(time.monotonic() - when)
        return (f"{ago} s ago finished {text!r}: {'done' if ok else 'FAILED'}"
                f"{' - ' + outcome if outcome else ''}")

    async def _lip(self, state: str) -> None:
        if self.overlay is not None:
            with contextlib.suppress(Exception):
                await self.overlay.lip(state)

    def _on_overlay_event(self, ev: dict) -> None:
        if ev.get("event") == "click" and ev.get("button", 1) == 1:
            self.wake()

    def wake(self) -> str:
        """Shortcut / lip click: start one command, or cancel the one in progress."""
        if self.task is not None and not self.task.done():
            self._cancel.set()
            self.task.cancel()
            return "cancelled"
        self._cancel = threading.Event()
        self.task = asyncio.ensure_future(self.session())
        return "listening"

    async def session(self) -> None:
        """Listening stays on until "stop listening" / the shortcut / a click on the lip, also
        WHILE a task runs: a command heard mid-task stops it and continues with the correction.
        One listener only: a pending confirmation receives the next utterance instead."""
        run: asyncio.Task | None = None
        current: str | None = None
        try:
            await self._lip("listen")
            asyncio.ensure_future(self.agent.warm())  # reopen idle streams meanwhile
            while not self._cancel.is_set():
                await self._refresh_hints()
                text = await self.voice.listen_once(start_timeout=3600, max_s=60,
                                                    cancel=self._cancel)
                stamp = time.strftime("%H:%M:%S")
                if self._cancel.is_set():
                    break
                if not text or not text.strip():
                    continue
                if self._offer_reply(text):
                    continue  # it answered a question Swoopr asked mid-task
                if self._offer_answer(text):
                    continue  # it answered the risky step waiting for yes/no
                frag = self._fragment
                self._fragment = None
                if frag and time.monotonic() - frag[1] < 8.0:
                    text = f"{frag[0]} {text}"  # the sentence continued after a pause
                if is_incomplete(text):
                    self._fragment = (text, time.monotonic())  # wait for the rest
                    print(f"[{stamp}] heard {text!r} -> waiting for the rest", flush=True)
                    continue
                mc = motion_command(text)
                if self.motion.active and mc is None and _STOP_ANY.search(text):
                    mc = ("stop", None)
                if mc is not None:
                    print(f"[{stamp}] heard {text!r} -> scroll {mc[0]}", flush=True)
                    if mc[0] == "start":
                        self.motion.start(*mc[1])
                    elif mc[0] == "stop":
                        self.motion.stop()
                    elif self.motion.active:
                        getattr(self.motion, mc[0])()
                    continue
                if self.motion.active:
                    self.motion.stop()  # any other command takes over
                if STOP.match(text):
                    print(f"[{stamp}] heard {text!r} -> stop listening", flush=True)
                    break
                named = NAMED.match(text)
                if named:  # "Swoopr, ..." is always for Swoopr
                    text = text[named.end():].strip() or text
                    ok = bool(text)
                elif _is_nav(text):  # "scroll down a little", "go back": obviously for Swoopr
                    ok = True
                else:
                    td = time.perf_counter()
                    spec = None
                    if run is None or run.done():
                        # Start planning now; actions wait at the gate until the decision.
                        gate = asyncio.Event()
                        self.agent.executor.gate = gate
                        spec = asyncio.ensure_future(self._run(self.with_context(text)))
                    ok = await is_for_swoopr(self.decider, text, self.recent, self.state())
                    self.t_decide = (time.perf_counter() - td) * 1000
                    if spec is not None:
                        if ok:
                            gate.set()
                            self.recent.append(text)
                            current, run = text, spec
                            self.said = [text]
                            self.t_heard = time.perf_counter()
                            print(f"[{stamp}] heard {text!r} (decide {self.t_decide:.0f} ms, "
                                  "planned meanwhile) -> command", flush=True)
                            continue
                        spec.cancel()
                        await asyncio.gather(spec, return_exceptions=True)
                        self.agent.executor.gate = None
                lis = getattr(self.voice, "listener", None)
                stt = getattr(lis, "last_final_latency_ms", None)
                print(f"[{stamp}] heard {text!r} (speech->text {stt or 0:.0f} ms, decide "
                      f"{getattr(self, 't_decide', 0):.0f} ms) -> "
                      f"{'command' if ok else 'ignored'}", flush=True)
                self.t_decide = 0.0
                self.t_heard = time.perf_counter()
                if not ok:
                    continue
                said = [text]
                if self.active is not None and not self.active.done():
                    run = self.active
                    current = " ".join(self.said) or current
                    kind = await task_kind(self.decider, text, current or "")
                    if kind == "none":  # "okay", "yes": the work goes on untouched
                        print(f"  (no change to the task): {text!r}", flush=True)
                        continue
                    if kind == "new":
                        self.queue.append(text)  # done right after the current task
                        print(f"  queued ({len(self.queue)} waiting): {text!r}", flush=True)
                        continue
                    run.cancel()  # a correction of the current task
                    await asyncio.gather(run, return_exceptions=True)
                    said = [*self.said, text]  # flat: never "Earlier request: Earlier ..."
                    print(f"  correction -> {said!r}", flush=True)
                self.said = said
                goal = self.with_context(corrected_goal(said))
                self.recent.append(text)
                current = goal
                # a correction ("no, the other one") means something only right now
                run = asyncio.ensure_future(self._run(goal, replay=len(said) == 1))
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001 - the app must keep running
            import traceback

            print(f"  error: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
        finally:
            if run is not None and not run.done():
                run.cancel()
                await asyncio.gather(run, return_exceptions=True)
            self.motion.stop()
            self.queue.clear()
            for t in (self.active, self.next_run):
                if t is not None and not t.done():
                    t.cancel()
            await self._lip("idle")

    async def _run(self, goal: str, replay: bool = True) -> None:
        self.active = asyncio.current_task()
        self.working = goal
        try:
            res = await self.agent.run(goal, replay=replay)
            tm = getattr(res, "timings_ms", None) or {}
            since = time.perf_counter() - getattr(self, "t_heard", time.perf_counter())
            print(f"  timings: first plan step {tm.get('plan_first_step', 0):.0f} ms, total "
                  f"{tm.get('total', 0):.0f} ms, heard->done {since * 1000:.0f} ms", flush=True)
            print(f"  {'done' if res.ok else 'FAILED'}: {res.say or res.error or ''}", flush=True)
            self.last = (goal, res.ok, (res.say or res.error or "")[:120], time.monotonic())
            outcome = (res.say or res.error or "")[:600]
            self.history.append((time.time(), f"user: {goal.split(chr(10))[0][:1000]} -> "
                                              f"{'done' if res.ok else 'failed'}: {outcome}"))
            asyncio.ensure_future(self._fold_old())
        finally:
            self.working = None
            gate = getattr(self.agent.executor, "gate", None)
            if gate is not None and gate.is_set():
                self.agent.executor.gate = None
            if not self._cancel.is_set():
                await self._lip("listen")
                if self.queue:  # tasks said while this one ran: next one now
                    nxt = self.queue.pop(0)
                    print(f"  next from queue: {nxt!r}", flush=True)
                    self.recent.append(nxt)
                    self.next_run = asyncio.ensure_future(self._run(self.with_context(nxt)))

    async def ask(self, question: str) -> str | None:
        """Mid-task question ("Which ticket type?"): show it on the strip and take the next
        utterance as the answer. Silence for 30 s = no answer (the task hands over)."""
        print(f"  ask: {question}", flush=True)
        if self.overlay is not None:
            with contextlib.suppress(Exception):
                await self.overlay.lip("confirm", question[:60])
        self._reply = asyncio.get_running_loop().create_future()
        try:
            answer = await asyncio.wait_for(self._reply, 30.0)
        except asyncio.TimeoutError:
            answer = None
        finally:
            self._reply = None
            await self._lip("work")
        print(f"  answer: {answer!r}", flush=True)
        return answer

    def _offer_reply(self, text: str) -> bool:
        if self._reply is None or self._reply.done():
            return False
        self._reply.set_result(text)
        return True

    def _offer_answer(self, text: str) -> bool:
        """Give an utterance to a waiting confirmation; True if it was a yes/no answer. Anything
        else (a correction, chatter) goes on to the normal handling and the shelf keeps waiting."""
        if self._answer is None or self._answer.done():
            return False
        ans = confirm_answer(text)
        if ans is None:
            return False
        self._answer.set_result(ans)
        return True

    async def confirm(self, question: str) -> bool:
        """Risky step: the executor already raised the confirm shelf; the session's listener
        hands short yes/no answers here. Silence for 10 s or a no = no."""
        print(f"  confirm? {question}", flush=True)
        loop = asyncio.get_running_loop()
        self._answer = loop.create_future()
        try:
            ok = bool(await asyncio.wait_for(self._answer, 10.0))
        except asyncio.TimeoutError:
            ok = False
        finally:
            self._answer = None
        print(f"  answer -> {'yes' if ok else 'no'}", flush=True)
        return ok

    async def serve(self) -> None:
        path = socket_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()

        async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            try:
                cmd = (await asyncio.wait_for(r.readline(), 2)).decode().strip()
                if cmd == "wake":
                    reply = self.wake()
                elif cmd == "quit":
                    reply = "bye"
                    asyncio.get_running_loop().call_later(0.1, self._stop.set)
                else:
                    reply = "pong"
                w.write((reply + "\n").encode())
                await w.drain()
            finally:
                w.close()

        self._stop = asyncio.Event()
        server = await asyncio.start_unix_server(handle, path=str(path))
        os.chmod(path, 0o600)
        await self._lip("idle")
        print("Swoopr is ready: press the shortcut or click the lip, then speak.", flush=True)
        async with server:
            await self._stop.wait()


def send(cmd: str, timeout: float = 2.0) -> str | None:
    """Send one command to the running app; None if it is not running."""
    import socket

    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(socket_path()))
        s.sendall((cmd + "\n").encode())
        return s.recv(256).decode().strip()
    except OSError:
        return None
    finally:
        s.close()


def wake_or_start() -> int:
    """What the shortcut runs: wake the app, starting it first if needed."""
    r = send("wake")
    if r is not None:
        return 0
    import subprocess

    log = open(os.devnull, "w")  # noqa: SIM115 - handed to the child
    subprocess.Popen([sys.executable, "-m", "swoopr", "app"], stdin=subprocess.DEVNULL,
                     stdout=log, stderr=log, start_new_session=True)
    for _ in range(150):  # up to ~30 s: first start loads the speech model
        time.sleep(0.2)
        if send("wake") is not None:
            return 0
    print("Swoopr did not start; run `swoopr doctor`.", file=sys.stderr)
    return 1


async def run_app(lang: str | None = None) -> int:
    from swoopr.config import load_env
    from swoopr.env import recover_session_env

    load_env()
    recover_session_env()
    if not sys.stdout.isatty():  # started by the shortcut/menu: keep a log for `swoopr doctor`
        from swoopr.settings import config_dir

        log = config_dir() / "swoopr.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(log, "a", buffering=1)  # noqa: SIM115, ASYNC230
        print(f"--- swoopr app start {time.strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
    import fcntl

    lock = open(socket_path().with_suffix(".lock"), "w")  # noqa: SIM115, ASYNC230
    try:  # one app per user, even when two starts race (shortcut + menu at once)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Swoopr is already running.")
        return 0
    from swoopr.agent import from_env
    from swoopr.desktop import get_desktop
    from swoopr.voice.registry import create_engine

    d = get_desktop()
    if asyncio.iscoroutine(d):
        d = await d
    await d.start()
    def log_event(ev: dict) -> None:
        t = ev.get("type")
        if t in ("route", "step", "replan", "finished", "no_tree", "say", "ask", "warm",
                 "vision_unchanged", "target_window", "activate"):
            r = ev.get("result")
            if r is not None:
                ev = {"type": t, "do": r.step.do, "ok": r.ok, "detail": r.detail[:120],
                      "target": r.step.target, "app": r.step.app, "uri": r.step.uri,
                      "keys": r.step.keys}
            print(f"  [{time.strftime('%H:%M:%S')}] {ev}", flush=True)

    agent = from_env(d, on_event=log_event)
    prefer = os.environ.get("SWOOPR_STT_PREFER", "auto")  # cloud = more accurate, ~0.5 s
    voice = VoiceInput(create_engine(lang or os.environ.get("SWOOPR_LANG", "en"), prefer))
    app = SwooprApp(agent, voice, agent.overlay)
    await asyncio.gather(agent.warm(), voice.load())
    try:
        await app.serve()
    finally:
        if agent.overlay is not None:
            await agent.overlay.close()
        await d.close()
        with contextlib.suppress(FileNotFoundError):
            socket_path().unlink()
    return 0
