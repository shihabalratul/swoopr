"""Agent: replay -> direct-action fast path -> streamed plan with concurrent execute+verify."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from swoopr.brain.appnotes import AppNotes
from swoopr.brain.decision import LazyDecider
from swoopr.brain.executor import (
    REASON_DECLINED,
    REASON_NEEDS_PIXELS,
    REASON_REFUSED,
    ConfirmFn,
    Executor,
    bounds_are_screen,
)
from swoopr.brain.llm import LLM, Ledger
from swoopr.brain.planner import Planner
from swoopr.brain.replay import Recipe, ReplayCache
from swoopr.brain.safety import SafetyPolicy
from swoopr.brain.verifier import Verifier
from swoopr.brain.vision import needs_vision
from swoopr.desktop.base import Desktop
from swoopr.types import Done, Image, Mismatch, Snapshot, Step, StepResult

EventFn = Callable[[dict[str, Any]], Any]

_MODS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "super": "super",
    "meta": "super",
    "win": "super",
}
_NAMED = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "home": "Home",
    "end": "End",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "pageup": "Page_Up",
    "pagedown": "Page_Down",
} | {f"f{i}": f"F{i}" for i in range(1, 13)}
_OPEN_RE = re.compile(
    r"^(?:please\s+)?(open|launch|start|run)\s+(?:up\s+)?(?:the\s+)?(.+?)"
    r"(?:\s+(?:app|application|program))?\s*[.!]?$",
    re.I,
)
_PRESS_RE = re.compile(r"^(?:please\s+)?(?:press|hit)\s+(.+?)\s*[.!]?$", re.I)
_CONJ = {"and", "then", "in", "on", "with", "for", "to", "that", "which", "so", "from", "at", "my"}
_URL_RE = re.compile(
    r"^(?:[a-z][a-z0-9+.-]*://|mailto:)\S+$|^www\.\S+$"
    r"|^[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:/\S*)?$",
    re.I,
)


_LEAD = re.compile(r"^(?:(?:ok(?:ay)?|now|so|and|just|please|can you|could you|swoopr)"
                   r"[\s,.!]+)+", re.I)
_SCROLL_RE = re.compile(r"^(?:(slowly)\s+)?scroll\s+(up|down)\b(.*)$", re.I)
_NAV = {"go back": "alt+Left", "back": "alt+Left", "go forward": "alt+Right",
        "page down": "Page_Down", "page up": "Page_Up", "scroll to the top": "ctrl+Home",
        "scroll to the bottom": "ctrl+End", "go to the top": "ctrl+Home",
        "go to the bottom": "ctrl+End"}


_JOINER = re.compile(r"\b(and|then|after(?:wards| that)?|also|plus)\b", re.I)

SPLIT_MAX_WORDS = 25  # longer requests are one job for the planner's to-do list
SPLIT_PROMPT = (
    "Split the user's request to a computer assistant into the parts a person would do one "
    "after another. One part per line, in order, no numbering, no headings, no extra text; "
    "every line is an action (starts with a verb) taken from the request, nothing added. "
    "Make each part "
    "self-contained: replace 'it'/'there'/'that' with what they mean (an app, a window, a "
    "file), say which app or window it happens in, and keep the user's exact words for text to "
    "type or send. Use the open windows and installed apps listed to name the right app (fix "
    "misheard names: 'cloud' is probably 'Claude' when Claude is installed). If the request is "
    "really one action, output it unchanged on one line. Never drop any part of the request.\n"
    "Example: 'open Chrome and go to wikipedia.org' ->\nOpen Google Chrome\n"
    "In Google Chrome, go to wikipedia.org"
)


def parse_scroll(goal: str) -> Step | None:
    """Universal scrolling/navigation needs no model: instant, and amounts mean something.
    Amounts are text lines (one wheel notch ~ 3 lines)."""
    g = _LEAD.sub("", goal.strip()).strip().rstrip(".!?").strip().lower()
    g = re.sub(r"[\s,]+(please|now|thanks|thank you)$", "", g).strip()
    if g in _NAV:
        return Step(id=1, do="key", keys=_NAV[g])
    m = _SCROLL_RE.match(g)
    if not m:
        return None
    rest = m.group(3)
    if re.search(r"\b(and|then|until|to find|click|open)\b", rest):
        return None  # more than a scroll: let the planner handle it
    slow = bool(m.group(1)) or "slow" in rest
    if re.search(r"\b(little|bit|slightly|tiny|touch)\b", rest):
        lines = 6
    elif re.search(r"\b(lot|far|much|way down|way up)\b", rest):
        lines = 45
    elif "page" in rest:
        lines = 24
    else:
        lines = 24 if slow else 12
    return Step(id=1, do="scroll", text=str(lines if m.group(2) == "down" else -lines),
                keys="slow" if slow else None)


def parse_direct(goal: str) -> Step | None:
    """Goals that map to one launch/open/shortcut action need no model at all."""
    nav = parse_scroll(goal)
    if nav is not None:
        return nav
    g = goal.strip()
    m = _PRESS_RE.match(g)
    if m:
        toks = [t for t in re.split(r"[\s+]+", m.group(1).lower()) if t and t != "plus"]
        if toks and all(t in _MODS for t in toks[:-1]):
            last = toks[-1]
            key = _NAMED.get(last) or (last if len(last) == 1 else None)
            if key and (len(toks) > 1 or key in _NAMED.values()):
                combo = "+".join([_MODS[t] for t in toks[:-1]] + [key])
                return Step(id=1, do="shortcut", keys=combo)
        return None
    m = _OPEN_RE.match(g)
    if not m:
        return None
    arg = m.group(2).strip().strip("\"'")
    words = arg.split()
    if not words or any(w.lower() in _CONJ for w in words):
        return None
    if len(words) == 1 and (arg.startswith(("/", "~/", "./")) or _URL_RE.match(arg)):
        uri = os.path.expanduser(arg)
        if uri.startswith("www.") or re.match(r"^[\w-]+(\.[\w-]+)*\.[a-z]{2,}(/\S*)?$", uri, re.I):
            uri = "https://" + uri
        return Step(id=1, do="open", uri=uri)
    if len(words) > 3 or not _installed(arg):
        return None  # "open GitHub here" is a task for the planner, not an app name
    return Step(id=1, do="launch", app=arg)


def _installed(name: str) -> bool:
    try:
        from swoopr.desktop.launch import resolve_app

        return resolve_app(name) is not None
    except Exception:  # noqa: BLE001 - no GObject: keep the fast path
        return True


@dataclass
class RunResult:
    ok: bool
    say: str | None = None
    route: str = "plan"  # "replay" | "direct" | "plan"
    steps: list[StepResult] = field(default_factory=list)
    replans: int = 0
    timings_ms: dict[str, float] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    recorded: bool = False
    needs_user: str | None = None  # set when Swoopr stopped to hand over (CAPTCHA, password, ...)


class Agent:
    def __init__(
        self,
        desktop: Desktop,
        planner_llm: LLM,
        executor_llm: LLM | None = None,
        *,
        confirm: ConfirmFn | None = None,
        on_event: EventFn | None = None,
        replay: ReplayCache | None = None,
        max_replans: int = 3,
        max_rounds: int = 30,
        max_actions: int = 150,
        expect_wait_ms: int = 800,
        window: str | None = None,
        focus_guard: bool = True,
        vision_llm: LLM | None = None,
        notes: AppNotes | None = None,
        vision: bool = True,
        max_vision_rounds: int = 60,
        vision_steps: int = 8,
        vision_settle_poll_ms: float = 80,
        vision_settle_ms: int = 0,
        replay_tol: float = 3.0,
        see_first: bool = False,
        replay_poll_ms: float = 60,
        overlay: Any = None,
        split: bool = False,
    ):
        self.desktop = desktop
        self.window = window  # explicit target (constructor); never overwritten
        self.target_window: str | None = window  # effective target for the current run
        self.focus_guard = focus_guard
        self.planner_llm = planner_llm
        self.executor_llm = executor_llm or planner_llm
        self.planner = Planner(planner_llm)
        self.vision_llm = vision_llm or planner_llm
        self.vision_settle_poll_ms = vision_settle_poll_ms
        self.vision_planner = Planner(self.vision_llm, max_steps=vision_steps)
        self.vision_planner.vision_steps = vision_steps
        self.vision = vision
        # Look at the screen in the FIRST call (with the element list), like a person: one call
        # instead of a text round that ends in "look"/mismatch; a frame costs no extra latency.
        self.see_first = see_first
        self.max_vision_rounds = max_vision_rounds
        self.vision_settle_ms = vision_settle_ms
        self.replay_tol = replay_tol
        self.replay_poll_ms = replay_poll_ms  # replay settles faster: the steps are known
        self._last_frame: Image | None = None
        self._apps_cache: tuple[float, list[str]] | None = None
        self._unverified_focus: str | None = None
        self.split = split  # split "do X and then Y" into parts, each run on its own
        self.notes = notes if notes is not None else AppNotes()
        self.executor = Executor(
            desktop,
            LazyDecider(self.executor_llm),
            verifier=Verifier(),
            policy=SafetyPolicy(),
            confirm=confirm,
            expect_wait_ms=expect_wait_ms,
            snapshot_fn=self._snapshot,
        )
        self.replay = replay if replay is not None else ReplayCache()
        self.overlay = overlay  # swoopr.ui.overlay.Overlay (Horizon lip + marks) or None
        self.executor.overlay = overlay
        self.executor.focus_fn = self.focus_window
        if overlay is not None and hasattr(desktop, "overlay"):
            desktop.overlay = overlay  # captures hide Swoopr's own marks
        self.on_event = on_event
        # Long jobs: stop when STUCK (max_replans failed rounds in a row with no progress on the
        # to-do list), not after a fixed count. The other limits are only a safety net.
        self.max_replans = max_replans
        self.max_rounds = max_rounds
        self.max_actions = max_actions
        self.max_seconds = 900.0
        self._todo: list[str] | None = None
        self._todo_done: set[int] = set()
        self._stuck = 0
        self._t_run = 0.0
        # Ask the user and wait for the answer (set by the app); None = hand over instead.
        self.ask_fn: Callable[[str], Awaitable[str | None]] | None = None
        self._qa: list[tuple[str, str]] = []
        self._replay_on = True
        self._pushbacks = 0

    async def _emit(self, type_: str, **data: Any) -> None:
        on_event = getattr(self, "on_event", None)
        if on_event is None:
            return
        r = on_event({"type": type_, **data})
        if inspect.isawaitable(r):
            await r

    def _ledgers(self) -> list[Ledger]:
        ls: list[Ledger] = []
        for llm in (self.planner_llm, self.executor_llm, self.vision_llm):
            if not any(llm.ledger is x for x in ls):
                ls.append(llm.ledger)
        return ls

    async def _snapshot(self) -> Snapshot:
        """All agent/executor/verifier snapshots go through here (one shared window target)."""
        try:
            if self.target_window:
                return await self.desktop.snapshot(window=self.target_window)
            snap = await self.desktop.snapshot()
            if self.vision and not await self._snapshot_is_focused(snap):
                # The focused app exposes no accessibility tree, so AT-SPI answered with some
                # other app (e.g. Files). Planning from that tree is planning blind: use pixels.
                if not getattr(self, "_tree_warned", False):
                    self._tree_warned = True
                    await self._emit("no_tree", detail=f"tree is from {snap.window!r}, "
                                                       "not the focused window")
                return Snapshot(id="no-tree", app=None, window=None)
            return snap
        except Exception as e:  # noqa: BLE001
            if not self.vision:
                raise
            # No readable accessibility tree (a11y off, app without a11y): plan from pixels.
            if not getattr(self, "_tree_warned", False):
                self._tree_warned = True
                await self._emit("no_tree", detail=f"{type(e).__name__}: {str(e)[:160]}")
            return Snapshot(id="no-tree", app=None, window=self.target_window)

    async def _resolve_target(self, goal: str) -> None:
        """Explicit window wins; else a quoted title/app name from the goal."""
        self.target_window = self.window
        if not self.window:
            try:
                from swoopr.desktop.windowsel import find_in_text

                self.target_window = find_in_text(goal, await self.desktop.windows())
            except Exception:  # noqa: BLE001 - detection is best effort
                self.target_window = None
        if self.target_window:
            try:  # best effort: bring the target forward so synthesized keys land in it
                r = await self.desktop.activate(self.target_window)
                await self._emit("activate", window=self.target_window, ok=r.ok, detail=r.detail)
            except Exception:  # noqa: BLE001
                pass
            if not await self._target_focused():
                ok = False
                for attempt, wait in ((1, 0.45), (2, 1.0)):  # retry once, slower
                    ok, why = await self._focus_via_overview(self.target_window, wait)
                    await self._emit("activate", window=self.target_window, ok=ok,
                                     detail=f"overview #{attempt}: {why}")
                    if ok:
                        break

    async def _snapshot_is_focused(self, snap: Snapshot) -> bool:
        """Does the tree belong to the window that really has focus? Unknown -> trust it."""
        w = await self._focused()
        if w is None or not snap.window:
            return True
        title = str(w.get("title") or "")
        return not title or title == snap.window or snap.window in title or title in snap.window

    async def _apps_note(self) -> list[str]:
        """Which apps are installed (and what they are for), so a request can jump straight to
        the right one: "a 3D design app" -> the one installed. Cached for a minute."""
        now = time.monotonic()
        if self._apps_cache is None or now - self._apps_cache[0] > 60:
            try:
                from swoopr.desktop.launch import list_desktop_apps

                apps = await asyncio.to_thread(list_desktop_apps)
            except Exception:  # noqa: BLE001
                apps = []
            names: dict[str, str] = {}
            for a in apps:
                n = str(a.get("name") or "").strip()
                g = str(a.get("generic") or "").strip()
                if n and n not in names:
                    names[n] = f"{n} ({g})" if g and g.lower() != n.lower() else n
            listed = ", ".join(names[k] for k in sorted(names, key=str.lower))
            self._apps_cache = (now, [f"INSTALLED APPS (launch by name): {listed}"] if listed
                                else [])
        return self._apps_cache[1]

    async def _windows_note(self) -> list[str]:
        """What a person knows without looking: which windows are open and which is in front.
        The planner switches with {"do":"focus"} instead of guessing with alt+tab."""
        try:
            ws = await self.desktop.windows()
        except Exception:  # noqa: BLE001
            return []
        titles = [(str(w.get("title") or ""), bool(w.get("focused"))) for w in ws]
        titles = [(t, f) for t, f in titles if t and t != "Main stage"][:12]
        if not titles:
            return []
        listed = "; ".join(f"{t[:60]}{' (in front)' if f else ''}" for t, f in titles)
        return [f"OPEN WINDOWS (switch with focus): {listed}"]

    async def focus_window(self, name: str) -> tuple[bool, str]:
        """Bring an open window/app forward and make it the target for the rest of the run."""
        if not name:
            return False, "no window name"
        prev, self.target_window = self.target_window, name
        try:
            r = await self.desktop.activate(name)
            if await self._target_focused():
                return True, f"focused ({r.detail})"
            for wait in (0.45, 1.0):
                ok, why = await self._focus_via_overview(name, wait)
                if ok:
                    return True, why
            if self.vision:
                ok, why2 = await self._focus_by_mouse(name)
                if ok:
                    return True, why2
                why = f"{why}; by mouse: {why2}"
            return False, why
        finally:
            if self._unverified_focus == name:
                self._unverified_focus = None  # came forward, the app just reports no focus
                if hasattr(self.executor.desktop, "target"):
                    self.executor.desktop.target = name
                    self.executor.desktop.allow_unknown = True
            elif not await self._target_focused():
                self.target_window = prev
            elif hasattr(self.executor.desktop, "target"):
                self.executor.desktop.target = name  # the focus guard follows the switch
                self.executor.desktop.allow_unknown = False

    async def _focus_by_mouse(self, name: str) -> tuple[bool, str]:
        """Like a person: open the window overview (super), find the window's thumbnail on
        screen and click it. One small vision call; works whatever the window's app is."""
        import base64
        import json as _json

        d = self.desktop
        try:
            await d.key("super")
            await asyncio.sleep(0.6)
            img = await d.screenshot(window_only=False)
            b64 = base64.b64encode(img.data).decode("ascii")
            ask = (f"This screenshot ({img.width} x {img.height} px) shows the desktop's window "
                   f"overview. Where is the window that belongs to {name!r} (by its title, app "
                   "icon or content)? Answer only JSON: {\"x\":..,\"y\":..} = the centre of "
                   "its thumbnail in this screenshot's pixels, or {\"none\":true}.")
            out = await self.vision_llm.complete([{"role": "user", "content": [
                {"type": "text", "text": ask},
                {"type": "image_url", "image_url": {"url": f"data:{img.mime};base64,{b64}"}},
            ]}], max_tokens=40)
            m = re.search(r"\{.*\}", out or "", re.S)
            pt = _json.loads(m.group(0)) if m else {}
            if "x" not in pt or "y" not in pt:
                await d.key("Escape")
                return False, "its window is not in the overview"
            x, y = img.to_coords(float(pt["x"]), float(pt["y"]))
            await d.click((x, y))
            for _ in range(20):
                await asyncio.sleep(0.15)
                if await self._target_focused():
                    return True, f"clicked its thumbnail at ({x},{y})"
            if (await self._focused_title() or "") in ("Main stage", ""):
                await d.key("Escape")
            return False, "clicked a thumbnail but the window did not come forward"
        except Exception as e:  # noqa: BLE001
            with contextlib.suppress(Exception):
                if (await self._focused_title() or "") in ("Main stage", ""):
                    await d.key("Escape")
            return False, f"{type(e).__name__}: {e}"

    async def _focused(self) -> dict | None:
        try:
            ws = await self.desktop.windows()
        except Exception:  # noqa: BLE001
            return None
        return next((w for w in ws if w.get("focused")), None)

    async def _focused_title(self) -> str | None:
        w = await self._focused()
        return None if w is None else str(w.get("title") or "")

    async def _target_focused(self) -> bool:
        from swoopr.desktop.guard import _matches

        w = await self._focused()
        return w is not None and _matches(w.get("title"), w.get("app"), self.target_window)

    async def _focus_via_overview(self, name: str, wait: float = 0.45) -> tuple[bool, str]:
        """GNOME Wayland refuses focus requests from other programs ("X is ready" instead).
        Do what a person does: Super, type the app name, Enter. Typing only starts once the
        overview really has focus (GNOME Shell's "Main stage"), so no keys reach an app."""
        if os.environ.get("XDG_CURRENT_DESKTOP", "").lower().find("gnome") < 0:
            return False, "not GNOME"
        loop = asyncio.get_running_loop()
        try:
            await self.desktop.key("super")
            deadline = loop.time() + 3.0  # the overview animates; GNOME may be busy
            # GNOME reports its stage ("Main stage") or no focused window at all while the
            # overview is open; either way no app has focus, so typing cannot land in one.
            while (await self._focused_title() or "") not in ("Main stage", ""):
                if loop.time() > deadline:
                    with contextlib.suppress(Exception):
                        if (await self._focused_title() or "") in ("", "Main stage"):
                            await self.desktop.key("Escape")  # never leave it open
                    return False, f"overview did not open (focus {await self._focused_title()!r})"
                await asyncio.sleep(0.1)
            ov = None
            with contextlib.suppress(Exception):
                ov = await self.desktop.screenshot(window_only=False, max_width=320)
            await self.desktop.type(name.split(" - ")[0][:40])
            await asyncio.sleep(wait)  # search results appear
            await self.desktop.key("Return")
            deadline = loop.time() + 3.0
            while loop.time() < deadline:
                await asyncio.sleep(0.1)
                if await self._target_focused():
                    return True, "focused"
                # Some apps (Chrome, Electron) report no focus at all. No focused window + the
                # overview gone from the screen = the window came forward.
                if ov is not None and await self._focused() is None:
                    with contextlib.suppress(Exception):
                        cur = await self.desktop.screenshot(window_only=False, max_width=320)
                        if cur.differs(ov, tol=8.0):
                            self._unverified_focus = name
                            return True, "focused (the overview closed on it)"
            if (await self._focused_title() or "") in ("Main stage", ""):
                await self.desktop.key("Escape")
        except Exception as e:  # noqa: BLE001
            return False, f"error {type(e).__name__}"
        return False, f"after Enter the focus is {await self._focused_title()!r}"

    async def warm(self) -> dict[str, Any]:
        """Warm start: open the desktop's capture/input devices and the model connections in
        parallel so the first command does not pay for them. Never raises."""
        llms: list[LLM] = []
        for llm in (self.planner_llm, self.executor_llm, self.vision_llm):
            if all(llm is not x for x in llms):
                llms.append(llm)

        async def desk() -> dict[str, bool]:
            fn = getattr(self.desktop, "warm", None)
            if fn is None:
                return {}
            try:
                return await fn()
            except Exception:  # noqa: BLE001
                return {}

        t = time.perf_counter()
        async def ovl() -> bool:
            if self.overlay is None:
                return False
            try:
                return bool(await self.overlay.start())
            except Exception:  # noqa: BLE001
                return False

        d, ov, *nets = await asyncio.gather(
            desk(), ovl(), *(llm.warm() for llm in llms if hasattr(llm, "warm"))
        )
        out: dict[str, Any] = {**d, "models": all(nets) if nets else False}
        if self.overlay is not None:
            out["overlay"] = ov
        out["ms"] = round((time.perf_counter() - t) * 1000)
        await self._emit("warm", **out)
        return out

    # ------------------------------------------------------------------ run
    async def run(self, goal: str, *, replay: bool = True) -> RunResult:
        """``replay=False``: neither reuse nor remember a recipe, for words that only make
        sense at that moment (a correction: "no, not this one")."""
        t_start = time.perf_counter()
        self._replay_on = replay
        marks = [(lg, len(lg.records)) for lg in self._ledgers()]
        res = RunResult(ok=False)
        tm = res.timings_ms
        await self._lip("work")
        try:
            await self._resolve_target(goal)
            if self.target_window:
                await self._emit("target_window", window=self.target_window)
            if hasattr(self.desktop, "target_window"):
                self.desktop.target_window = self.target_window
            # Safety: with a target window, input is refused unless that window has focus.
            if self.target_window and self.focus_guard:
                from swoopr.desktop.guard import FocusGuard

                self.executor.desktop = FocusGuard(self.desktop, self.target_window)
            else:
                self.executor.desktop = self.desktop
            if self.target_window and self.focus_guard and not await self._target_focused() \
                    and await self._focused() is not None:
                res.error = (f"couldn't bring {self.target_window!r} to the front "
                             f"(the focused window is {await self._focused_title()!r})")
                res.say = f"I couldn't switch to {self.target_window}. Please click it once."
            else:
                await self._run_parts(goal, res, t_start)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # LLM / desktop failures end the run, never crash the caller
            res.ok, res.error = False, f"{type(e).__name__}: {e}"
        tm["total"] = (time.perf_counter() - t_start) * 1000
        for key in ("snapshot", "resolve", "act", "verify"):
            tm[key] = tm.get(key, 0.0) + sum(r.timings_ms.get(key, 0.0) for r in res.steps)
        pt = ct = 0
        cost = 0.0
        calls = 0
        for lg, n in marks:
            for u in lg.records[n:]:
                pt, ct, cost, calls = (
                    pt + u.prompt_tokens,
                    ct + u.completion_tokens,
                    cost + u.cost,
                    calls + 1,
                )
        res.usage = {
            "calls": calls,
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "cost_usd": round(cost, 6),
        }
        await self._lip("idle")
        await self._emit("finished", ok=res.ok, say=res.say, error=res.error, route=res.route)
        return res

    async def _split(self, command: str) -> AsyncIterator[str]:
        """The parts of a request with several, self-contained and in order, streamed: the
        first part can start while the rest is still being written ("open Claude and tell it
        hi" -> "Open Claude", "In Claude, type hi and send it"). One part = the request."""
        if not self.split or not _JOINER.search(command) or len(command.split()) > SPLIT_MAX_WORDS:
            # A long request is one job with many details (a form, a registration): the
            # planner's to-do list divides it with the whole request in view. Split, it lost
            # its end and each part "finished" on its own.
            yield command
            return
        apps = await self._apps_note()
        wins = await self._windows_note()
        msgs = [{"role": "system", "content": "\n".join([SPLIT_PROMPT, *apps])},
                {"role": "user", "content": "\n".join(wins) + f"\n\nREQUEST: {command}"}]
        n, buf = 0, ""

        def clean(line: str) -> str:
            line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
            # a bare place ("In Claude", "Chrome:") is a heading, not something to do
            heading = re.fullmatch(r"(?i)(?:in|on|at)\s+\S+(?:\s+\S+)?:?|[^:]{1,40}:", line)
            return "" if heading else line

        try:
            gen = self.planner_llm.stream(msgs, 400)
            try:
                async with asyncio.timeout(6.0):
                    async for chunk in gen:
                        buf += chunk
                        while "\n" in buf:
                            line, buf = buf.split("\n", 1)
                            if clean(line):  # never drop a part
                                n += 1
                                yield clean(line)
            finally:
                await gen.aclose()
        except Exception:  # noqa: BLE001 - no split: the whole request as one part
            if n == 0:
                yield command
            return
        if clean(buf):
            n += 1
            yield clean(buf)
        if n == 0:
            yield command

    async def _run_parts(self, goal: str, res: RunResult, t_start: float) -> None:
        """Run each part of the request on its own, in order: a simple part ("open Claude")
        takes the instant path, the next gets a plan of its own on the screen it left. The
        parts stream in; the first one starts at once."""
        command, _, context = goal.partition("\n")
        if not self.split or not _JOINER.search(command):
            await self._run(goal, res, t_start)
            return
        q: asyncio.Queue = asyncio.Queue()

        async def produce() -> None:
            try:
                async for part in self._split(command):
                    await q.put(part)
            finally:
                await q.put(None)

        task = asyncio.create_task(produce())
        try:
            parts: list[str] = []
            says: list[str] = []
            nxt = await q.get()
            while True:
                part, nxt = nxt, None
                if part is None:
                    break
                if not parts:  # one line back = no split: run the request exactly as said
                    nxt = await q.get()
                    if nxt is None:
                        await self._run(goal, res, t_start)
                        return
                parts.append(part)
                await self._emit("split", part=part, n=len(parts))
                sub = RunResult(ok=False)
                sub.timings_ms = res.timings_ms
                note = (f"(This is one part of the user's request {command!r}; "
                        "the parts before it are done.)")
                await self._run("\n".join(x for x in (part, note, context) if x), sub, t_start)
                res.steps += sub.steps
                res.replans += sub.replans
                res.route, res.needs_user = sub.route, sub.needs_user
                if not sub.ok:
                    res.ok, res.error, res.say = False, sub.error, sub.say
                    return
                if sub.say and sub.say != "Done.":
                    says.append(sub.say)
                if nxt is None:
                    nxt = await q.get()
            res.ok, res.say = True, says[-1] if says else "Done."
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _lip(self, state: str) -> None:
        if self.overlay is not None:
            with contextlib.suppress(Exception):  # the lip is decoration: never fail a run
                await self.overlay.lip(state)

    async def _run(self, goal: str, res: RunResult, t_start: float) -> None:
        ex, tm = self.executor, res.timings_ms
        self._todo, self._todo_done, self._stuck, self._t_run = None, set(), 0, time.perf_counter()
        self._qa = []
        self._pushbacks = 0
        ex.goal = goal
        ex.remap.clear()
        ex.frame, ex.pixel_mode = None, False
        t = time.perf_counter()
        snap0 = await self._snapshot()
        t_snap0 = time.perf_counter()
        tm["first_snapshot"] = (time.perf_counter() - t) * 1000
        ex.remember(snap0)
        app = snap0.app
        history: list[StepResult] = []
        failure: Mismatch | None = None
        replay_from: int | None = None

        # 1. replay
        t = time.perf_counter()
        recipe = self.replay.lookup(goal, app) if self._replay_on else None
        tm["replay_lookup"] = (time.perf_counter() - t) * 1000
        if recipe is not None:
            await self._emit("route", route="replay", steps=len(recipe.steps))
            healed = False
            for i, rs in enumerate(recipe.steps):
                if rs.desc and rs.step.target:
                    ex.known[rs.step.target] = rs.desc
                r = await ex.run_step(rs.step)
                res.steps.append(r)
                await self._emit("step", result=r)
                if r.ok:
                    history.append(r)
                    healed = healed or r.step.target != rs.step.target
                    continue
                if self._abort(r, res):
                    return
                self.replay.demote(goal, app)
                failure, replay_from = r.mismatch, i
                history.append(r)
                break
            else:
                res.ok, res.route, res.say = True, "replay", recipe.say
                self.replay.mark_hit(goal, app)
                if healed:
                    self.replay.patch(goal, app, 0, history, ex.known)
                return

        # 1b. vision replay: a remembered pixel run, if the screen looks like it did then
        if recipe is None and self.vision and self._replay_on:
            vrec = self.replay.lookup(goal, app or self.target_window, vision=True)
            if vrec is not None:
                handled = await self._vision_replay(goal, app or self.target_window, vrec,
                                                    history, res)
                if handled:
                    return
                if history:  # replay acted but ended elsewhere: let vision planning finish
                    snap = await self._snapshot()
                    await self._emit("route", route="vision", reason="replay mismatch")
                    await self._vision_loop(goal, snap, history, None, res, force=True)
                    return
                recipe = vrec  # screen did not match: skip the direct path, plan as usual

        # 2. direct-action fast path
        if recipe is None:
            step = parse_direct(goal.split("\n")[0])  # the user's words, not the context
            if step is not None:
                await self._emit("route", route="direct")
                r = await ex.run_step(step)
                res.steps.append(r)
                await self._emit("step", result=r)
                if r.ok:
                    res.ok, res.route, res.say = True, "direct", "Done."
                    return
                if self._abort(r, res):
                    return

        # 3. streamed plan
        res.route = "plan"
        rounds = 0
        looked = False
        while True:
            t = time.perf_counter()
            fresh = (rounds == 0 and not history and snap0.elements
                     and time.perf_counter() - t_snap0 < 1.5)
            snap = snap0 if fresh else await self._snapshot()  # nothing acted yet: reuse it
            tm["snapshot_plan"] = tm.get("snapshot_plan", 0.0) + (time.perf_counter() - t) * 1000
            ex.remember(snap)
            if self.vision and (needs_vision(snap) or self.see_first):
                await self._emit("route", route="vision",
                                 reason="sparse tree" if needs_vision(snap) else "see first")
                await self._vision_loop(goal, snap, history, failure, res)
                return
            await self._emit("route", route="plan", round=rounds, replans=res.replans)
            outcome = await self._plan_round(goal, snap, history, failure, res)
            kind = outcome[0]
            if kind == "look" or (
                kind == "mismatch" and self.vision
                and not outcome[1].reason.startswith("step already done")
            ):
                # One failed step is enough: look at the screen and use pointer + keyboard
                # like a person, instead of re-planning blind (slow in unfamiliar apps).
                if kind == "mismatch":
                    failure = outcome[1]
                await self._emit("route", route="vision", reason=kind)
                await self._vision_loop(goal, snap, history, failure, res, force=True)
                return
            acted = [r for r in history if r.ok and r.step.do not in ("say", "mark", "ask")]
            if kind == "done" and not acted and self.vision and not looked:
                # "Done" without doing anything usually means the tree was another app's (the
                # real one exposes none). Check the actual screen once before accepting it.
                looked = True
                await self._emit("route", route="vision", reason="done without acting")
                await self._vision_loop(goal, snap, history, None, res, force=True)
                return
            if kind == "done" and (early := self._finished_too_early()):
                failure = early  # its own to-do list still has open parts
                await self._emit("replan", mismatch=failure, n=res.replans)
                continue
            if kind == "done":
                res.ok, res.say = True, outcome[1]
                self._record(goal, app, history, replay_from, res)
                return
            if kind == "abort":
                return
            if kind == "mismatch":
                if self._failed_round(res, outcome[1].reason):
                    return
                failure = outcome[1]
                await self._emit("replan", mismatch=failure, n=res.replans)
            else:  # exhausted: plan was a prefix, ask for the continuation
                failure = None
                self._stuck = 0  # the steps of this round all worked
                rounds += 1
                if rounds >= self.max_rounds:
                    res.error = "plan did not finish within the round limit"
                    return
            if self._over_limits(history, res):
                return

    def _finished_too_early(self) -> Mismatch | None:
        """"Done" while the job's own to-do list has open parts: send it back (twice at most;
        then trust it, e.g. a part that turned out unnecessary)."""
        if not self._todo or self._pushbacks >= 2:
            return None
        open_parts = [f"{i}. {t}" for i, t in enumerate(self._todo, 1) if i not in self._todo_done]
        if not open_parts:
            return None
        self._pushbacks += 1
        return Mismatch(step_id=0, reason=(
            "not finished: the TO-DO still has " + "; ".join(open_parts) + " open. Do them now; "
            "if the screen shows they are already done, list them in progress first."))

    async def _needs_retyping(self, step: Step) -> bool:
        """A repeated typing step is a FIX, not a loop, when the field it types into visibly
        holds something else (the first try landed wrong or got mixed with other text)."""
        if step.do not in ("type", "set_value") or not step.text:
            return False
        try:
            snap = await self._snapshot()
        except Exception:  # noqa: BLE001
            return False
        e = snap.get(step.target) if step.target else snap.get(snap.focused or "")
        return e is not None and e.text is not None and e.text.strip() != step.text.strip()

    async def _ask_user(self, question: str) -> str | None:
        if self.ask_fn is None or not question:
            return None
        try:
            return (await self.ask_fn(question) or "").strip() or None
        except Exception:  # noqa: BLE001 - no answer: hand over as before
            return None

    def _failed_round(self, res: RunResult, reason: str) -> bool:
        """Count a failed round; True = give up (too many in a row without progress)."""
        res.replans += 1
        self._stuck += 1
        if self._stuck > self.max_replans:
            res.error = (f"gave up after {self._stuck} replans in a row with no progress: "
                         f"{reason}")
            return True
        return False

    def _over_limits(self, history: list[StepResult], res: RunResult) -> bool:
        """Safety net for runaway jobs (normally a job ends by finishing or getting stuck)."""
        if len([r for r in history if r.ok]) >= self.max_actions:
            res.error = "action limit reached"
            return True
        if time.perf_counter() - self._t_run > self.max_seconds:
            res.error = f"time limit reached ({self.max_seconds / 60:.0f} min)"
            return True
        return False

    async def _update_todo(self, planner: Planner) -> None:
        """Keep the job's to-do list across rounds; a newly finished part is progress."""
        if planner.todo and planner.todo != self._todo:
            self._todo = planner.todo
            self._todo_done = {i for i in self._todo_done if i <= len(self._todo)}
            await self._emit("todo", items=self._todo, done=sorted(self._todo_done))
        if self._todo and planner.progress:
            new = {i for i in planner.progress if 1 <= i <= len(self._todo)} - self._todo_done
            if new:
                self._todo_done |= new
                self._stuck = 0
                await self._emit("todo", items=self._todo, done=sorted(self._todo_done))

    def _abort(self, r: StepResult, res: RunResult) -> bool:
        reason = r.mismatch.reason if r.mismatch else r.detail
        if reason.startswith((REASON_DECLINED, REASON_REFUSED)):
            res.ok, res.error = False, reason
            return True
        return False

    def _remembers(self) -> bool:
        """Whether this run may become a recipe: not when replay is off for it, and not when
        the user answered a question mid-job (a replay would reuse that answer unasked)."""
        return self._replay_on and not self._qa

    def _record(
        self,
        goal: str,
        app: str | None,
        history: list[StepResult],
        replay_from: int | None,
        res: RunResult,
    ) -> None:
        if not self._remembers():
            return
        ok_steps = [r for r in history if r.ok]
        if replay_from is not None:
            rec = self.replay.patch(
                goal, app, replay_from, history[replay_from:], self.executor.known
            )
        else:
            rec = None
        if rec is None:
            rec = self.replay.record(goal, app, ok_steps, self.executor.known, res.say)
        res.recorded = rec is not None

    async def _vision_replay(
        self,
        goal: str,
        app: str | None,
        rec: Recipe,
        history: list[StepResult],
        res: RunResult,
    ) -> bool:
        """Replay a recorded vision run without any model call. Only starts when the screen
        looks like the recorded first frame (same size, small thumbnail diff); the screen is
        let settle between steps, and the final frame must look like the recorded one.
        High-risk steps still go through the executor's confirmation policy."""
        ex, tm = self.executor, res.timings_ms
        t = time.perf_counter()
        try:
            img = await self._settled_frame(res)
        except Exception:  # noqa: BLE001 - no frames: cannot replay pixels
            return False
        tm["screenshot"] = tm.get("screenshot", 0.0) + (time.perf_counter() - t) * 1000
        first = Image(b"", img.width, img.height, thumb=rec.first_thumb)
        if rec.size != (img.width, img.height) or not img.thumb or img.differs(
            first, tol=self.replay_tol
        ):
            await self._emit("vision_replay_skip", reason="screen differs")
            return False
        await self._emit("route", route="replay", steps=len(rec.steps), vision=True)
        ex.pixel_mode = True
        try:
            for i, rs in enumerate(rec.steps):
                if i:
                    img = await self._settled_frame(res, poll_ms=self.replay_poll_ms)
                ex.frame = img
                r = await ex.run_step(rs.step)
                res.steps.append(r)
                history.append(r)
                await self._emit("step", result=r)
                if not r.ok:
                    if self._abort(r, res):
                        return True
                    self.replay.demote(goal, app, vision=True)
                    return False
            img = await self._settled_frame(res, poll_ms=self.replay_poll_ms)
        finally:
            ex.pixel_mode = False
            ex.frame = None
        last = Image(b"", img.width, img.height, thumb=rec.last_thumb)
        if img.differs(last, tol=self.replay_tol):
            self.replay.demote(goal, app, vision=True)
            await self._emit("vision_replay_mismatch")
            return False
        res.ok, res.route, res.say = True, "replay", rec.say
        self.replay.mark_hit(goal, app, vision=True)
        return True

    async def _vision_loop(
        self,
        goal: str,
        snap: Snapshot,
        history: list[StepResult],
        failure: Mismatch | None,
        res: RunResult,
        force: bool = False,
    ) -> None:
        """Screenshot -> plan (<=3 pixel/keyboard steps) -> execute -> repeat until Done."""
        ex, tm = self.executor, res.timings_ms
        ex.pixel_mode = True
        start = len(history)
        recordable = start == 0 and failure is None  # the whole run is this vision loop
        first_img: Image | None = None
        self._last_frame = None
        try:
            for n in range(1, self.max_vision_rounds + 1):
                await self._emit("vision", round=n)
                tm["vision_rounds"] = float(n)
                t = time.perf_counter()
                try:
                    # first look: check stillness quickly (a page may still be loading)
                    img = await self._settled_frame(
                        res, poll_ms=80 if n == 1 and not history else None)
                except NotImplementedError:
                    res.error = (
                        "this app exposes no accessibility tree; vision mode needs the "
                        "computer-use-linux backend"
                    )
                    return
                tm["screenshot"] = tm.get("screenshot", 0.0) + (time.perf_counter() - t) * 1000
                ex.frame = img
                if first_img is None:
                    first_img = img
                self._last_frame = img  # replaced by the post-action frame if one is taken
                if n > 1:  # the tree may have changed; refresh text context (best effort)
                    with contextlib.suppress(Exception):
                        snap = await self._snapshot()
                acted_before = len(history)
                outcome = await self._plan_round(
                    goal, snap, history, failure, res, image=img, vision=True
                )
                kind = outcome[0]
                # Done planned blind together with its actions: a free local check (one
                # ~50 ms frame, no model call) that the screen really changed.
                acted = [r for r in history[acted_before:] if r.step.do not in ("mark", "say")]
                if (kind == "done" and acted
                        and not await self._screen_changed(img, res)):
                    await self._emit("vision_unchanged", round=n)
                    kind = "unchanged"
                if kind == "done" and (early := self._finished_too_early()):
                    failure = early
                    await self._emit("replan", mismatch=failure, n=res.replans)
                    continue
                if kind == "done":
                    res.ok, res.say = True, outcome[1]
                    if recordable and res.replans == 0 and first_img is not None:
                        await self._record_vision(goal, snap, history[start:], first_img, res)
                    return
                if kind == "abort":
                    return
                failure = None
                if kind == "unchanged":  # tell the model, so it tries ANOTHER way
                    failure = Mismatch(step_id=acted[-1].step.id, reason=(
                        "those steps changed nothing on screen: the goal is NOT done; do it "
                        "another way (e.g. the mouse instead of a shortcut)"))
                    if self._failed_round(res, "nothing changed on screen"):
                        return
                if kind == "mismatch":
                    if self._failed_round(res, outcome[1].reason):
                        return
                    failure = outcome[1]
                    await self._emit("replan", mismatch=failure, n=res.replans)
                if kind == "exhausted" and any(r.ok for r in history[acted_before:]):
                    self._stuck = 0  # the steps of this round all worked
                if self._over_limits(history, res):
                    return
                if self.vision_settle_ms:
                    await asyncio.sleep(self.vision_settle_ms / 1000)
            res.error = f"vision mode did not finish within {self.max_vision_rounds} rounds"
        finally:
            ex.pixel_mode = False
            ex.frame = None

    async def _settled_frame(
        self, res: RunResult, max_s: float = 1.0, poll_ms: float | None = None
    ) -> Image:
        """A frame taken once the screen stops changing (page loads, animations), checked
        locally with ~50 ms frames instead of spending model calls on "wait"."""
        poll = self.vision_settle_poll_ms if poll_ms is None else poll_ms
        if not self.vision_settle_poll_ms or not poll:
            return await self.desktop.screenshot(window_only=True)
        t0 = time.perf_counter()
        prev = await self.desktop.screenshot(window_only=True)
        while time.perf_counter() - t0 < max_s:
            await asyncio.sleep(poll / 1000)
            cur = await self.desktop.screenshot(window_only=True)
            if not cur.differs(prev):
                return cur
            prev = cur
        await self._emit("vision_unsettled", waited_ms=round((time.perf_counter() - t0) * 1000))
        return prev

    async def _screen_changed(self, before: Image, res: RunResult) -> bool:
        if self.vision_settle_ms:
            await asyncio.sleep(self.vision_settle_ms / 1000)
        t = time.perf_counter()
        try:
            after = await self.desktop.screenshot(window_only=True)
        except Exception:  # noqa: BLE001 - cannot check: trust the planner
            return True
        tm = res.timings_ms
        tm["screenshot"] = tm.get("screenshot", 0.0) + (time.perf_counter() - t) * 1000
        self._last_frame = after
        return after.differs(before, tol=0.0)

    async def _record_vision(
        self, goal: str, snap: Snapshot, steps: list[StepResult], first: Image, res: RunResult
    ) -> None:
        if not first.thumb or not steps or not self._remembers():
            return
        last = self._last_frame
        if last is None:
            try:
                last = await self.desktop.screenshot(window_only=True)
            except Exception:  # noqa: BLE001
                return
        if (last.width, last.height) != (first.width, first.height):
            return
        app = snap.app or self.target_window
        rec = self.replay.record_vision(
            goal, app, steps, first.thumb, last.thumb, (first.width, first.height), res.say
        )
        res.recorded = rec is not None

    async def _plan_round(
        self,
        goal: str,
        snap: Snapshot,
        history: list[StepResult],
        failure: Mismatch | None,
        res: RunResult,
        image: Image | None = None,
        vision: bool = False,
    ) -> tuple:
        tm = res.timings_ms
        planner = self.vision_planner if vision else self.planner
        notes = self.notes.load(snap.app)
        notes = [*notes, *(await self._windows_note())]
        stable = await self._apps_note()  # same every call: cached by the provider
        if not vision and self.overlay is not None and not bounds_are_screen(self.desktop):
            notes = [*notes, 'To show/mark something here, output {"do":"look"} first '
                     "(element positions are window-relative on this desktop)."]
        q: asyncio.Queue = asyncio.Queue()
        t_plan = time.perf_counter()
        if self._qa:  # the user's answers to questions asked during this job
            goal = goal + "".join(f"\n(You asked: {a!r} The user answered: {b!r})"
                                  for a, b in self._qa)

        async def produce() -> None:
            gen = planner.plan(goal, snap, history, failure, image=image, notes=notes,
                               stable=stable, todo=self._todo, todo_done=self._todo_done)
            try:
                async for item in gen:
                    await q.put(item)
                await q.put(None)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await q.put(e)
            finally:
                await gen.aclose()
                tm["plan_total"] = tm.get("plan_total", 0.0) + (time.perf_counter() - t_plan) * 1000
                if planner.learned:
                    self.notes.add(snap.app, planner.learned)

        task = asyncio.create_task(produce())
        first = True
        use_snap = True
        try:
            while True:
                item = await q.get()
                if first:
                    tm["plan_first_step"] = (
                        tm.get("plan_first_step", 0.0) + (time.perf_counter() - t_plan) * 1000
                    )
                    first = False
                if item is None:
                    return ("exhausted",)
                if isinstance(item, Exception):
                    res.error = f"planner error: {item}"
                    return ("abort",)
                if isinstance(item, Done):
                    await self._emit("say", text=item.say)
                    # let the stream drain briefly so its usage chunk is booked (best effort)
                    await asyncio.wait({task}, timeout=0.3)
                    return ("done", item.say)
                step: Step = item
                if _repeats(step, history) and not await self._needs_retyping(step):
                    # Cheap planners re-emit a finished step each round (typing the same text
                    # again). Never repeat it: tell the planner to finish instead.
                    return ("mismatch", Mismatch(
                        step_id=step.id,
                        reason=f"step already done ({step.do} {step.target or ''} "
                               f"{(step.text or step.keys or '')[:40]!r}); if the goal is "
                               "complete answer {\"done\":true}, else plan the NEXT step"))
                if step.do == "look":
                    return ("exhausted",) if vision else ("look",)
                if step.do == "ask" and not vision and self.vision:
                    # The tree may be from another app (apps without accessibility don't
                    # report focus). Look at the real screen before bothering the user.
                    return ("look",)
                await self._emit("plan_step", step=step)
                r = await self.executor.run_step(step, snap if use_snap else None)
                use_snap = False
                res.steps.append(r)
                history.append(r)
                await self._emit("step", result=r)
                if r.ok and _opens_a_list(r.step, snap):
                    # The options appear only now: steps planned before they were visible are
                    # guesses. Look again and pick from what is really there.
                    return ("exhausted",)
                if step.do in {"say", "ask"} and r.ok:
                    await self._emit(step.do, text=step.text)
                if step.do == "ask" and r.ok:
                    answer = await self._ask_user(step.text or "")
                    if answer:  # carry on with the answer (next round sees it)
                        self._qa.append((step.text or "", answer))
                        self._stuck = 0
                        return ("exhausted",)
                    # Needs the user (verification, password, ambiguity): stop, not ok.
                    res.needs_user = step.text or "needs you"
                    res.say = step.text
                    return ("abort",)
                if not r.ok:
                    if self._abort(r, res):
                        return ("abort",)
                    if r.detail.startswith(REASON_NEEDS_PIXELS) and not vision:
                        return ("look",)  # place the mark from a screenshot instead
                    return ("mismatch", r.mismatch or Mismatch(step_id=step.id, reason=r.detail))
                if len([x for x in history if x.ok]) >= self.max_actions:
                    res.error = "action limit reached"
                    return ("abort",)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await self._update_todo(planner)


POPUP_ROLES = {"combobox", "combo-box", "menu", "menu-button", "pop-up-button", "popup-button"}


def _opens_a_list(step: Step, snap: Snapshot) -> bool:
    """A click on a dropdown / menu button: what it opens is not on the planned screen yet."""
    if step.do not in ("click", "double_click") or not step.target:
        return False
    e = snap.get(step.target)
    return e is not None and e.role in POPUP_ROLES


_NO_REPEAT = {"type", "set_value", "open", "launch"}


def _repeats(step: Step, history: list[StepResult]) -> bool:
    """A typing/opening step identical to one that already succeeded in this run."""
    if step.do not in _NO_REPEAT:
        return False
    key = (step.do, step.target, step.text, step.uri, step.app)
    return any(r.ok and (r.step.do, r.step.target, r.step.text, r.step.uri, r.step.app) == key
               for r in history)


def from_env(
    desktop: Desktop,
    *,
    confirm: ConfirmFn | None = None,
    on_event: EventFn | None = None,
    window: str | None = None,
) -> Agent:
    """Build an Agent from SWOOPR_* settings (any OpenAI-compatible endpoint)."""
    from swoopr.config import ModelConfig, load_env

    load_env()
    pcfg = ModelConfig.from_env("planner")
    ecfg = ModelConfig.from_env("executor")
    if not pcfg.model:
        raise RuntimeError(
            "No model configured: set SWOOPR_PLANNER_MODEL (and SWOOPR_BASE_URL + an API key) "
            "in .env or ~/.config/swoopr/.env"
        )
    planner = LLM(pcfg)
    executor = LLM(ecfg) if ecfg.model and ecfg != pcfg else planner
    vcfg = ModelConfig.from_env("vision")  # needs a model that accepts image input
    vision = LLM(vcfg) if vcfg.model and vcfg != pcfg else planner
    if os.environ.get("SWOOPR_BACKUP_MODEL"):
        # Asked too when the main model is slow to start (provider latency comes in bursts).
        from swoopr.brain.llm import HedgedLLM

        bcfg = ModelConfig.from_env("backup")
        after = float(os.environ.get("SWOOPR_BACKUP_AFTER_S", "1.2"))
        backup = LLM(bcfg, ledger=planner.ledger)
        same = vision is planner
        planner = HedgedLLM(planner, backup, after)
        vision = planner if same else HedgedLLM(vision, LLM(bcfg, ledger=vision.ledger), after)
    overlay = None
    if os.environ.get("SWOOPR_OVERLAY", "1") != "0" and (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        from swoopr.ui.overlay import Overlay

        overlay = Overlay()  # started lazily (warm start or first lip/mark)
    return Agent(
        desktop, planner, executor, confirm=confirm, on_event=on_event, window=window,
        vision_llm=vision, overlay=overlay,
        split=os.environ.get("SWOOPR_SPLIT", "1") != "0",
        see_first=os.environ.get("SWOOPR_SEE_FIRST", "1") != "0",
    )
