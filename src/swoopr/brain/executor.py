"""Run one Step on a Desktop: direct actions skip the model; missing targets go to the decider."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import re
import time
from collections.abc import Awaitable, Callable
from difflib import SequenceMatcher

from swoopr.brain.decision import DecisionModel, Option, label_options
from swoopr.brain.safety import SafetyPolicy
from swoopr.brain.verifier import Verifier
from swoopr.desktop.base import Desktop
from swoopr.types import (
    DIRECT_ACTIONS,
    HUMAN_ACTIONS,
    ActionResult,
    Cond,
    Element,
    Image,
    Mismatch,
    Snapshot,
    Step,
    StepResult,
)

ConfirmFn = Callable[[str], Awaitable[bool] | bool]

REASON_DECLINED = "declined by user"
REASON_REFUSED = "refused by safety policy"
REASON_MISSING = "target not found"
REASON_NEEDS_PIXELS = ("element position unknown here (window-relative bounds): click/mark it by "
                       "pixel x,y from the screenshot")


_SELF_CHECKED = {"focus", "launch", "open"}
_NATIVE = ("click", "press", "toggle", "activate", "jump", "open")


def _native_click(el: Element, do: str) -> bool:
    """A plain left click on this element runs its own accessibility action (no pointer)."""
    if do != "click" or not el.actions:
        return False
    return el.actions[0].lower().replace(" ", "") in _NATIVE

def bounds_are_screen(desktop) -> bool:
    """Are Element.bounds screen coordinates? On GNOME Wayland AT-SPI reports positions relative
    to the app's window and nothing tells where the window is (measured 2026-12-16), so marks
    must be placed from a screenshot there. Backends may declare ``BOUNDS_ARE_SCREEN``."""
    v = getattr(desktop, "BOUNDS_ARE_SCREEN", None)
    if v is not None:
        return bool(v)
    return os.environ.get("XDG_SESSION_TYPE", "").lower() != "wayland"

NEEDS_TARGET = {"click", "double_click", "right_click", "set_value"}
OPTIONAL_TARGET = {"type", "scroll"}
FOCUSING = {"click", "double_click", "shortcut", "key", "launch", "open"}
_INTERACTIVE = {
    "button",
    "toggle-button",
    "check-box",
    "checkbox",
    "radio-button",
    "menu-item",
    "link",
    "entry",
    "text",
    "list-item",
    "item",
    "tab",
    "combo-box",
    "push-button",
    "menu",
    "menu-button",
    "switch",
    "spin-button",
    "slider",
    "terminal",
}


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio() if a and b else 0.0


def rank_candidates(
    snap: Snapshot,
    role: str | None,
    name: str | None,
    hint_text: str | None = None,
    limit: int = 9,
) -> list[tuple[float, Element]]:
    """Fuzzy rank elements by name (+ role) similarity to a last-known descriptor."""
    scored: list[tuple[float, Element]] = []
    for e in snap.elements:
        if "disabled" in e.states:
            continue
        interactive = bool(e.actions) or e.role in _INTERACTIVE
        if not interactive and not (e.name and name):
            continue
        s = 0.0
        if name and e.name:
            s += 0.75 * _sim(name, e.name)
        elif hint_text and e.name:
            s += 0.5 * _sim(hint_text, e.name)
        if role and (e.role == role or e.role.endswith("-" + role) or role.endswith("-" + e.role)):
            s += 0.25
        if not name and not hint_text and interactive:
            s += 0.05
        if s > 0:
            scored.append((s, e))
    scored.sort(key=lambda t: -t[0])
    return scored[:limit]


def _describe(e: Element) -> str:
    s = f"{e.role}"
    if e.name:
        s += f' "{e.name[:50]}"'
    if e.text and e.text != e.name:
        s += f' ="{e.text[:30]}"'
    flags = sorted(e.states & {"selected", "checked", "focused", "expanded"})
    return s + (" [" + ",".join(flags) + "]" if flags else "")


async def _maybe(v):
    return await v if inspect.isawaitable(v) else v


def _confirm_title(desc: str, limit: int = 40) -> str:
    """'click button "Send now"' -> 'Click button "Send now"?' (short enough for the shelf)."""
    d = " ".join(desc.split())
    d = d[:1].upper() + d[1:]
    if len(d) > limit - 1:
        d = d[: limit - 2].rstrip() + "…"
    return d + "?"


def _nearby_text(snap: Snapshot, target, radius: int = 240, limit: int = 12) -> list:
    """Bounds of visible text near ``target`` (labels, values) that a mark's label should not
    cover."""
    tb = target.bounds
    cx, cy = tb.center
    out = []
    for e in snap.elements:
        b = e.bounds
        if e is target or b is None or not (e.name or e.text) or b.w * b.h > 250_000:
            continue
        ex, ey = b.center
        if abs(ex - cx) <= radius + b.w / 2 and abs(ey - cy) <= radius + b.h / 2:
            out.append(b)
            if len(out) >= limit:
                break
    return out


def _implicit_type_target(snap: Snapshot) -> str | None:
    """Target for an untargeted `type`: the focused field, else the only editable field."""
    if snap.focused:
        el = snap.get(snap.focused)
        if el is not None and el.role == "entry":
            return el.id
    fields = [e for e in snap.elements if e.role == "entry" and "disabled" not in e.states]
    return fields[0].id if len(fields) == 1 else None


class Executor:
    def __init__(
        self,
        desktop: Desktop,
        decider: DecisionModel | None = None,
        *,
        verifier: Verifier | None = None,
        policy: SafetyPolicy | None = None,
        confirm: ConfirmFn | None = None,
        min_conf: float = 0.4,
        confirm_conf: float = 0.6,
        expect_wait_ms: int = 800,
        snapshot_fn: Callable[[], Awaitable[Snapshot]] | None = None,
    ):
        self.desktop = desktop
        self.snapshot_fn = snapshot_fn  # agent-level snapshot helper (window targeting)
        self.decider = decider
        self.verifier = verifier or Verifier()
        self.policy = policy or SafetyPolicy()
        self.confirm = confirm
        self.min_conf = min_conf
        self.confirm_conf = confirm_conf
        self.expect_wait_ms = expect_wait_ms
        self.known: dict[str, tuple[str, str | None]] = {}  # id -> (role, name) last seen
        self.last_snapshot: Snapshot | None = None
        self.goal = ""
        self.remap: dict[str, str] = {}  # healed ids: old id -> id actually used
        # Vision mode: last screenshot shown to the planner; x/y steps are in its pixels.
        self.frame: Image | None = None
        self.overlay = None  # swoopr.ui.overlay.Overlay: on-screen marks (optional)
        self.last_ok_do: str | None = None
        self.focus_fn = None  # async (name) -> (ok, why): set by the Agent
        self.gate: asyncio.Event | None = None  # no action runs until it is set
        self.pixel_mode = False  # vision round: skip tree resolve/verify for untargeted steps

    # ------------------------------------------------------------------ helpers
    def remember(self, snap: Snapshot) -> None:
        self.last_snapshot = snap
        for e in snap.elements:
            self.known[e.id] = (e.role, e.name)

    def _apply_remap(self, step: Step, snap: Snapshot) -> Step:
        """Rewrite ids healed earlier in the run (old id no longer on screen) in this step."""
        live = {o: n for o, n in self.remap.items() if snap.get(o) is None}
        if not live:
            return step

        def cond(c: Cond | None) -> Cond | None:
            if c is None:
                return None
            upd: dict = {}
            if c.focus in live:
                upd["focus"] = live[c.focus]
            if c.exists in live:
                upd["exists"] = live[c.exists]
            if c.absent in live:
                upd["absent"] = live[c.absent]
            if c.value and any(k in live for k in c.value):
                upd["value"] = {live.get(k, k): v for k, v in c.value.items()}
            return c.model_copy(update=upd) if upd else c

        upd = {"pre": cond(step.pre), "expect": cond(step.expect)}
        if step.target in live:
            upd["target"] = live[step.target]
        return step.model_copy(update=upd)

    async def _resolve(self, step: Step, snap: Snapshot) -> tuple[Step | None, float | None, str]:
        """Return (step with a valid target | None, decider confidence, how)."""
        tid = step.target
        if tid and snap.get(tid) is not None:
            return step, 1.0, "exact"
        role, name = self.known.get(tid or "", (None, None))
        hint_text = step.text if step.do in NEEDS_TARGET else None
        if step.expect and step.expect.exists and not name:
            hint_text = hint_text or step.expect.exists.split("~")[-1].strip().strip('"')
        cands = rank_candidates(snap, role, name, hint_text)
        if not cands:
            return None, None, REASON_MISSING
        top = cands[0]
        if (
            name
            and top[1].name
            and top[1].name.lower() == name.lower()
            and (len(cands) == 1 or cands[1][0] < top[0] - 0.05)
        ):
            return step.model_copy(update={"target": top[1].id}), 1.0, "heal-local"
        if self.decider is None:
            return None, None, REASON_MISSING
        opts: list[Option] = label_options([_describe(e) for _, e in cands], [e for _, e in cands])
        what = f'{step.do} {role or "element"} "{name}"' if name else f"{step.do} the right element"
        if step.text and step.do in {"type", "set_value"}:
            what += f' (text: "{step.text[:40]}")'
        ch = await self.decider.choose(
            snap.to_prompt(2500), f"Goal: {self.goal}. Which element should the agent {what}?", opts
        )
        if ch.option is None or (ch.confidence is not None and ch.confidence < self.min_conf):
            return None, ch.confidence, REASON_MISSING
        el: Element = ch.option.payload
        return step.model_copy(update={"target": el.id}), ch.confidence, "decider"

    async def _act(self, step: Step) -> ActionResult:
        d = self.desktop
        if step.do == "launch":
            return await d.launch(step.app or step.text or "")
        if step.do == "open":
            if step.app and step.uri:  # "in Chrome": that app, not the default handler
                from swoopr.desktop.launch import open_uri_with

                return await asyncio.to_thread(open_uri_with, step.app, step.uri)
            return await d.open(step.uri or step.text or "")
        if step.do in {"shortcut", "key"}:
            return await d.key(step.keys or step.text or "", observe=True)
        if step.do in {"click", "double_click", "right_click"}:
            return await d.click(
                step.target or "",
                button="right" if step.do == "right_click" else "left",
                count=2 if step.do == "double_click" else 1,
                observe=True,
            )
        if step.do == "type":
            return await d.type(step.text or "", into=step.target, observe=True)
        if step.do == "set_value":
            return await d.set_value(step.target or "", step.text or "", observe=True)
        if step.do == "scroll":
            try:
                dy = int(step.text) if step.text else 5
            except ValueError:
                dy = 5
            if step.keys == "slow":  # "scroll slowly": notch by notch, like a person reading
                r = ActionResult(ok=True, detail="")
                for _ in range(max(1, abs(dy) // 3)):
                    r = await d.scroll(step.target, 3 if dy > 0 else -3, observe=False)
                    if not r.ok:
                        return r
                    await asyncio.sleep(0.18)
                return r
            return await d.scroll(step.target, dy, observe=True)
        return ActionResult(ok=True, detail=step.text or "")  # wait_for / ask / say

    @staticmethod
    def _fail(step: Step, reason: str, observed: str, t: dict[str, float]) -> StepResult:
        return StepResult(
            step=step,
            ok=False,
            detail=reason,
            timings_ms=t,
            mismatch=Mismatch(step_id=step.id, reason=reason, observed=observed),
        )

    # ------------------------------------------------------------------ pixel steps
    @staticmethod
    def _is_pixel(step: Step) -> bool:
        if step.target:
            return False
        if step.do == "drag":
            return True
        return step.do in {"click", "double_click", "right_click"} and step.x is not None

    async def _run_pixel(self, step: Step) -> StepResult:
        t: dict[str, float] = {}
        if step.do == "drag" and step.x is not None and step.y is not None:
            # Models often omit the unchanged axis of a straight drag (sliders, timelines).
            if step.y2 is None and step.x2 is not None:
                step = step.model_copy(update={"y2": step.y})
            elif step.x2 is None and step.y2 is not None:
                step = step.model_copy(update={"x2": step.x})
        f = self.frame
        if f is None:
            return self._fail(step, "pixel step but no screenshot was shown (no frame)", "", t)
        pts = [(step.x, step.y)] + ([(step.x2, step.y2)] if step.do == "drag" else [])
        if any(a is None or b is None for a, b in pts):
            return self._fail(step, f"{step.do}: missing x/y coordinates", "", t)
        for a, b in pts:
            if not (0 <= a <= f.width and 0 <= b <= f.height):
                return self._fail(
                    step, f"coordinates ({a},{b}) outside the {f.width}x{f.height} screenshot",
                    "", t,
                )
        tier = self.policy.tier(step, None)
        reason = self.policy.last_reason
        if tier == 3:
            return self._fail(step, f"{REASON_REFUSED}: {reason}", "", t)
        if tier == 2:
            desc = f"{step.do} at ({step.x},{step.y})" + (
                f" -> ({step.x2},{step.y2})" if step.do == "drag" else ""
            )
            ok = await self._ask_confirm(desc, reason)
            if not ok:
                return self._fail(step, REASON_DECLINED, "", t)
        c1 = f.to_coords(step.x, step.y)
        t2 = time.perf_counter()
        if step.do == "drag":
            res = await self.desktop.drag(
                c1, f.to_coords(step.x2, step.y2), relative=f.window_relative, observe=False
            )
        else:
            res = await self.desktop.click(
                c1,
                button="right" if step.do == "right_click" else "left",
                count=2 if step.do == "double_click" else 1,
                observe=False,
                relative=f.window_relative,
            )
        t["act"] = (time.perf_counter() - t2) * 1000
        if not res.ok:
            return self._fail(step, f"action failed: {res.detail}", "", t)
        self.last_ok_do = step.do
        return StepResult(step=step, ok=True, detail=res.detail, timings_ms=t)

    async def _ask_confirm(self, desc: str, reason: str) -> bool:
        """Ask before a risky step. The Horizon lip rises into the confirm shelf meanwhile."""
        if not self.confirm:
            return False
        ov = self.overlay
        shown = ov is not None and getattr(ov, "available", False)
        if shown:
            with contextlib.suppress(Exception):
                await ov.lip("confirm", _confirm_title(desc))
        try:
            return bool(await _maybe(self.confirm(f"{desc}  [{reason}]")))
        finally:
            if shown:
                with contextlib.suppress(Exception):
                    await ov.lip("work")

    async def _run_human(self, step: Step, snap: Snapshot | None) -> StepResult:
        """Hover, press/release, middle/triple/long/side-button clicks, sideways scroll, key
        down/up/hold, zoom and swipes: one generic path for any app."""
        t: dict[str, float] = {}
        x = y = x2 = y2 = None
        needs_point = step.do not in {"key_down", "key_up", "hold_key", "swipe", "zoom"} or (
            step.do == "zoom" and (step.x is not None or step.target))
        if step.x is not None and step.y is not None:
            f = self.frame
            if f is None:
                return self._fail(step, f"{step.do} at x/y but no screenshot was shown", "", t)
            x, y = f.to_coords(step.x, step.y)
            if f.window_relative and f.origin:
                x, y = x + f.origin[0], y + f.origin[1]
            if step.x2 is not None and step.y2 is not None:
                x2, y2 = f.to_coords(step.x2, step.y2)
        elif step.target and needs_point:
            if snap is None:
                snap = await (self.snapshot_fn() if self.snapshot_fn else self.desktop.snapshot())
            el = snap.get(step.target) if snap else None
            if el is None or el.bounds is None:
                return self._fail(step, f"{REASON_MISSING}: {step.target}", "", t)
            if not bounds_are_screen(self.desktop):
                return self._fail(step, REASON_NEEDS_PIXELS, "", t)
            x, y = el.bounds.center
        elif needs_point:
            return self._fail(step, f"{step.do} needs x,y (or a target)", "", t)
        if step.risk == "high":
            ok = await self._ask_confirm(f"{step.do} {step.keys or ''}".strip(), "high risk")
            if not ok:
                return self._fail(step, REASON_DECLINED, "", t)
        fn = getattr(self.desktop, "human", None)
        if fn is None:
            return self._fail(step, f"{step.do} is not supported by this desktop backend", "", t)
        t0 = time.perf_counter()
        res = await fn(step.do, x=x, y=y, x2=x2, y2=y2, button=step.button or "left",
                       count=step.count or 1, keys=step.keys, text=step.text,
                       duration_ms=step.duration_ms, speed=step.speed)
        t["act"] = (time.perf_counter() - t0) * 1000
        if not res.ok:
            return self._fail(step, f"action failed: {res.detail}", "", t)
        self.last_ok_do = step.do
        return StepResult(step=step, ok=True, detail=res.detail, timings_ms=t)

    async def _run_mark(self, step: Step, snap: Snapshot | None) -> StepResult:
        """Point something out on screen (Horizon marks). Harmless: no policy, no verify.
        Without an overlay it is a no-op that still succeeds (the voice reply carries on)."""
        t: dict[str, float] = {}
        ov = self.overlay
        if ov is None or not getattr(ov, "available", False):
            return StepResult(step=step, ok=True, detail="no overlay", timings_ms=t)
        shape = step.shape
        kw_avoid: list = []
        if step.x is not None and step.y is not None:
            f = self.frame
            if f is None:
                return self._fail(step, "mark at x/y but no screenshot was shown", "", t)
            x, y = f.to_coords(step.x, step.y)
            if f.window_relative and f.origin:
                x, y = x + f.origin[0], y + f.origin[1]
            kw: dict = {"w": 40.0}
            if step.x2 is not None and step.y2 is not None:
                x2, y2 = f.to_coords(step.x2, step.y2)
                shape = shape or "arrow"
                kw = {"x2": x2, "y2": y2}
            shape = shape or "circle"
        else:
            if snap is None and step.target:
                snap = await (self.snapshot_fn() if self.snapshot_fn else self.desktop.snapshot())
            el = snap.get(step.target) if snap and step.target else None
            if el is None or el.bounds is None:
                return self._fail(step, f"{REASON_MISSING}: {step.target}", "", t)
            if not bounds_are_screen(self.desktop):
                return self._fail(step, REASON_NEEDS_PIXELS, "", t)
            b = el.bounds
            kw_avoid = _nearby_text(snap, el)
            shape = shape or "box"
            if shape == "circle":
                x, y = b.center
                kw = {"w": max(b.w, b.h) / 2 + 10}
            elif shape == "underline":
                x, y, kw = b.x, b.y + b.h + 3, {"w": float(b.w)}
            else:
                shape = "box" if shape not in ("box", "label") else shape
                x, y, kw = b.x - 4, b.y - 4, {"w": b.w + 8.0, "h": b.h + 8.0}
        ox, oy = getattr(ov, "origin", (0, 0))
        if step.x is None and kw_avoid:  # keep the label off nearby text
            kw["avoid"] = [[r.x - ox, r.y - oy, r.w, r.h] for r in kw_avoid]
        if "x2" in kw:
            kw["x2"], kw["y2"] = kw["x2"] - ox, kw["y2"] - oy
        t0 = time.perf_counter()
        r = await ov.mark(shape, x - ox, y - oy, text=step.text, **kw)
        t["act"] = (time.perf_counter() - t0) * 1000
        if not r.get("ok"):
            return StepResult(step=step, ok=True, detail=f"mark not shown: {r.get('error')}",
                              timings_ms=t)
        return StepResult(step=step, ok=True, detail="marked", timings_ms=t)

    # ------------------------------------------------------------------ main entry
    async def run_step(self, step: Step, snap: Snapshot | None = None) -> StepResult:
        """Run a step; when it fails or changes nothing on screen, switch at once to the
        planned other ways (``alt``) of doing the same thing, like a person would."""
        if self.gate is not None:  # planned ahead while "is this for me?" was still deciding
            await self.gate.wait()
        if not step.alt or step.do in {"say", "ask", "mark", "wait_for"}:
            return await self._run_one(step, snap)
        before = await self._frame()
        r = await self._run_one(step, snap)
        # focus/launch/open check their own result (a window already in front, a page still
        # loading: an unchanged screen says nothing there); other steps get a moment to show.
        if r.ok and (step.do in _SELF_CHECKED or not await self._unchanged(before, 1.5)):
            return r
        why = r.detail if not r.ok else "nothing changed on screen"
        for alt in step.alt:
            alt = alt.model_copy(update={"id": step.id, "alt": None})
            print(f"  step {step.id}: {step.do} -> {why}; other way: {alt.do}", flush=True)
            before = await self._frame()
            r = await self._run_one(alt, None)
            if r.ok and (alt.do in _SELF_CHECKED or not await self._unchanged(before, 1.5)):
                return r
            why = r.detail if not r.ok else "nothing changed on screen"
        return r if not r.ok else self._fail(step, f"no way worked ({why})", "", {})

    async def _open_window_for(self, app: str) -> str | None:
        """Title of an open window that belongs to ``app`` (by app id or title words)."""
        if not app:
            return None
        try:
            ws = await self.desktop.windows()
        except Exception:  # noqa: BLE001
            return None
        want = re.sub(r"[^a-z0-9]", "", app.lower())
        try:
            from swoopr.desktop.launch import resolve_app

            info = await asyncio.to_thread(resolve_app, app) or {}
        except Exception:  # noqa: BLE001
            info = {}
        keys = {want, re.sub(r"[^a-z0-9]", "", str(info.get("name") or "").lower()),
                re.sub(r"(\.desktop)$|[^a-z0-9]", "", str(info.get("id") or "").lower())} - {""}
        for w in ws:
            title = str(w.get("title") or "")
            hay = re.sub(r"[^a-z0-9]", "", f"{w.get('app_id') or ''} {title}".lower())
            if title and any(k and k in hay for k in keys):
                return title
        return None

    async def _frame(self):
        try:
            return await self.desktop.screenshot(window_only=False, max_width=320)
        except Exception:  # noqa: BLE001
            return None

    async def _unchanged(self, before, settle_s: float = 0.6) -> bool:
        """True when the screen still looks the same ``settle_s`` after an action."""
        if before is None:
            return False
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < settle_s:
            await asyncio.sleep(0.12)
            now = await self._frame()
            # small changes count here (a highlighted address bar, a caret moving to a field)
            if now is not None and now.differs(before, tol=0.4):
                return False
        return True

    async def _run_one(self, step: Step, snap: Snapshot | None = None) -> StepResult:
        if step.do == "launch" and self.focus_fn is not None:
            # Already open? A person switches to it instead of starting another copy (and
            # single-instance apps would only raise their old window anyway).
            name = await self._open_window_for(step.app or step.text or "")
            if name:
                ok, why = await self.focus_fn(name)
                if ok:
                    self.last_ok_do = "focus"
                    return StepResult(step=step, ok=True, detail=f"already open: {why}")
        if step.do == "focus":
            fn = self.focus_fn
            ok, why = (await fn(step.app or step.text or "")) if fn else (False, "no focus")
            if not ok:
                return self._fail(step, f"could not bring {step.app!r} to the front: {why}", "", {})
            self.last_ok_do = "focus"
            return StepResult(step=step, ok=True, detail=why)
        if step.do == "mark":
            return await self._run_mark(step, snap)
        if step.do in HUMAN_ACTIONS or (step.do == "click" and step.keys and step.x is not None):
            return await self._run_human(step, snap)  # incl. ctrl/shift+click at a point
        if self._is_pixel(step):
            return await self._run_pixel(step)
        t: dict[str, float] = {}
        t0 = time.perf_counter()
        if self.pixel_mode and not step.target:
            # vision round: the tree is unusable, so no snapshot / tree conditions
            step = step.model_copy(update={"pre": None, "expect": None})
            snap = None
            direct = True
            if step.do in NEEDS_TARGET:
                return self._fail(step, "step has no target and no x/y", "", t)
        else:
            direct = step.do in DIRECT_ACTIONS
        if not direct and snap is None:
            snap = await (self.snapshot_fn() if self.snapshot_fn else self.desktop.snapshot())
        if snap is not None:
            self.remember(snap)
        t["snapshot"] = (time.perf_counter() - t0) * 1000

        if snap is not None and not direct:
            step = self._apply_remap(step, snap)

        # ---- precondition
        if snap is not None and not direct:
            mm = self.verifier.check_pre(step, snap)
            if mm:
                return StepResult(step=step, ok=False, detail=mm.reason, timings_ms=t, mismatch=mm)

        # ---- resolve target (no model unless the id is missing)
        conf: float | None = 1.0
        how = "n/a"
        t1 = time.perf_counter()
        wants_target = step.do in NEEDS_TARGET or (step.do in OPTIONAL_TARGET and step.target)
        if wants_target and snap is not None:
            if step.do in NEEDS_TARGET and not step.target:
                return self._fail(step, "step has no target", snap.to_prompt(800), t)
            resolved, conf, how = await self._resolve(step, snap)
            if resolved is None:
                return self._fail(step, f"{REASON_MISSING}: {step.target}", snap.to_prompt(1500), t)
            if resolved.target != step.target and step.target:
                self.remap[step.target] = resolved.target
            step = self._apply_remap(resolved, snap)
        if step.do == "type" and not step.target and snap is not None:
            fallback = _implicit_type_target(snap)
            if fallback is not None:
                step = step.model_copy(update={"target": fallback})
                how = "implicit"
            elif self.last_ok_do in FOCUSING:
                # Just clicked a field / pressed a key: the tree often does not report the new
                # focus (browser address bars, web pages). Type where the focus is, as a person
                # would; the focus guard still requires the target window.
                how = "focused"
            else:
                return self._fail(step, "type: no focused field and no single editable field",
                                  snap.to_prompt(1500), t)
        t["resolve"] = (time.perf_counter() - t1) * 1000

        # ---- safety
        tier = self.policy.tier(step, snap)
        reason = self.policy.last_reason
        if tier == 3:
            return self._fail(step, f"{REASON_REFUSED}: {reason}", "", t)
        needs_confirm = tier == 2 or (
            tier == 1 and how == "decider" and (conf is None or conf < self.confirm_conf)
        )
        if needs_confirm:
            el = snap.get(step.target) if snap and step.target else None
            desc = f"{step.do} {_describe(el) if el else (step.app or step.uri or step.keys or '')}"
            if step.text:
                desc += f' text="{step.text[:60]}"'
            ok = await self._ask_confirm(desc, reason)
            if not ok:
                return self._fail(step, REASON_DECLINED, "", t)

        # ---- act
        if (step.do in {"click", "double_click", "right_click"} and step.target and snap
                and not bounds_are_screen(self.desktop)):
            el = snap.get(step.target)
            if el is not None and not _native_click(el, step.do):
                # The backend would fall back to a pointer click at the element's bounds, which
                # here are window-relative: it would land somewhere else on the screen (another
                # window!). Click it by pixel from the screen instead, like a person.
                return self._fail(step, REASON_NEEDS_PIXELS, "", t)
        t2 = time.perf_counter()
        res = await self._act(step)
        t["act"] = (time.perf_counter() - t2) * 1000
        if not res.ok:
            return self._fail(step, f"action failed: {res.detail}", "", t)
        if step.target and snap is not None and (el := snap.get(step.target)) is not None:
            res.detail = (f"{res.detail} [{el.role} actions={list(el.actions)[:3]} "
                          f"route={res.route}]").strip()

        # ---- verify locally
        t3 = time.perf_counter()
        wait = max(self.expect_wait_ms, 2000) if step.do == "wait_for" else self.expect_wait_ms
        mm, post = await self.verifier.check_expect(
            step, self.desktop, snap, wait_ms=wait, first=res.snapshot, snapshot_fn=self.snapshot_fn
        )
        t["verify"] = (time.perf_counter() - t3) * 1000
        post = post or res.snapshot
        if post is not None:
            self.remember(post)
        if mm:
            return StepResult(step=step, ok=False, detail=f"{mm.reason} {res.detail}".strip(),
                              timings_ms=t, mismatch=mm)
        self.last_ok_do = step.do
        return StepResult(step=step, ok=True, detail=res.detail, timings_ms=t)
