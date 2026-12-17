"""The always-on Swoopr app: the Horizon lip sits on the bottom edge; press the shortcut (default
Super+/) or click the lip, say what you want, and Swoopr does it. No terminal, no typing.

- One instance per user, controlled through a unix socket ($XDG_RUNTIME_DIR/swoopr.sock):
  ``swoopr wake`` (what the shortcut runs) opens the mic for ONE command; pressing it again while
  Swoopr listens or works cancels that.
- The mic is only open while the lip shows "listen": nothing is heard otherwise.
- Risky steps raise the confirm shelf and wait for a spoken "yes" (anything else = no).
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
    "(apps, browser, files, windows). The microphone also hears the user talking to other "
    "people, phone or video calls, and media. Decide if the LAST utterance is meant for Swoopr. "
    "It IS for Swoopr when it asks for something to be done or checked on the computer, OR it "
    "reacts to what Swoopr is doing or just did: corrections ('no, keep the description'), "
    "complaints ('you didn't do anything'), follow-ups ('add more', 'keep going', 'now the "
    "topics'), questions about its work ('is everything okay?'), or answers to Swoopr. "
    "It is NOT for Swoopr when it is conversation with another person about something else, "
    "narration, song lyrics or filler. Answer with exactly one word: COMMAND or OTHER."
)


def _is_nav(text: str) -> bool:
    from swoopr.agent import parse_scroll

    return parse_scroll(text) is not None


def socket_path() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/swoopr-{os.getuid()}"
    return Path(base) / "swoopr.sock"


def is_yes(text: str | None) -> bool:
    return bool(text and YES.match(text.strip()))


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
        lis = Listener(self.engine, on_speech_start=started.set, on_final=final, min_speech_ms=400)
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
        self.decider = decider if decider is not None else getattr(agent, "executor_llm", None)
        self.recent: list[str] = []
        self.last: tuple[str, bool, str, float] | None = None  # text, ok, outcome, when
        self.task: asyncio.Task | None = None
        self.working: str | None = None
        self._answer: asyncio.Future | None = None
        self._cancel = threading.Event()
        agent.executor.confirm = self.confirm
        if overlay is not None:
            overlay.on_event = self._on_overlay_event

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
                t0 = time.perf_counter()
                text = await self.voice.listen_once(start_timeout=3600, max_s=60,
                                                    cancel=self._cancel)
                stamp = time.strftime("%H:%M:%S")
                if self._cancel.is_set():
                    break
                if not text or not text.strip():
                    continue
                if self._answer is not None and not self._answer.done():
                    self._answer.set_result(text)  # a risky step is waiting for yes/no
                    continue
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
                    ok = await is_for_swoopr(self.decider, text, self.recent, self.state())
                print(f"[{stamp}] heard {text!r} ({(time.perf_counter() - t0) * 1000:.0f} ms)"
                      f" -> {'command' if ok else 'ignored'}", flush=True)
                if not ok:
                    continue
                goal = text
                if run is not None and not run.done():
                    run.cancel()  # a correction / new instruction mid-task
                    await asyncio.gather(run, return_exceptions=True)
                    goal = f"Earlier request: {current}. The user now says: {text}"
                    print(f"  interrupted -> {goal!r}", flush=True)
                self.recent.append(text)
                current = goal
                run = asyncio.ensure_future(self._run(goal))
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
            await self._lip("idle")

    async def _run(self, goal: str) -> None:
        self.working = goal
        try:
            res = await self.agent.run(goal)
            print(f"  {'done' if res.ok else 'FAILED'}: {res.say or res.error or ''}", flush=True)
            self.last = (goal, res.ok, (res.say or res.error or "")[:120], time.monotonic())
        finally:
            self.working = None
            if not self._cancel.is_set():
                await self._lip("listen")

    async def confirm(self, question: str) -> bool:
        """Risky step: the executor already raised the confirm shelf; the session's listener
        hands the next utterance here. Silence for 10 s or anything but yes = no."""
        print(f"  confirm? {question}", flush=True)
        loop = asyncio.get_running_loop()
        self._answer = loop.create_future()
        try:
            text = await asyncio.wait_for(self._answer, 10.0)
        except asyncio.TimeoutError:
            text = None
        finally:
            self._answer = None
        ok = is_yes(text)
        print(f"  heard {text!r} -> {'yes' if ok else 'no'}", flush=True)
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
