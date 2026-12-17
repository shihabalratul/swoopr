"""Vision mode: when to leave the accessibility tree and plan from a screenshot."""

from __future__ import annotations

import re

from swoopr.types import Snapshot

MIN_ACTIONABLE = 3

# Window decorations / title chrome: never count as app controls.
_DECOR_ROLES = {"frame", "window", "title-bar", "titlebar", "filler", "panel", "separator"}
_DECOR_NAMES = re.compile(
    r"^(close|minimi[sz]e|maximi[sz]e|restore|fullscreen|window menu|menu bar)$", re.I
)
_ACTIONABLE_ROLES = {
    "button", "toggle-button", "check-box", "checkbox", "radio-button", "menu-item", "link",
    "entry", "text", "list-item", "item", "tab", "combo-box", "push-button", "menu",
    "menu-button", "switch", "spin-button", "slider", "terminal", "tree-item", "table-cell",
}


def actionable_count(snap: Snapshot) -> int:
    n = 0
    for e in snap.elements:
        if e.role in _DECOR_ROLES or e.role.startswith("title"):
            continue
        if e.name and _DECOR_NAMES.match(e.name.strip()):
            continue
        if e.role == "label" and e.name and snap.window and e.name.startswith(snap.window):
            continue  # title label in client-side decorations
        if "disabled" in e.states:
            continue
        if e.actions or e.role in _ACTIONABLE_ROLES:
            n += 1
    return n


_CANVAS_ROLES = {"canvas", "drawing-area", "image", "unknown", "embedded", "video"}


def _has_canvas(snap: Snapshot) -> bool:
    """A big custom-drawn surface (video editor timeline, player, game) dominating the window."""
    frame = next((e.bounds for e in snap.elements if e.role in ("frame", "window") and e.bounds),
                 None)
    for e in snap.elements:
        big = bool(e.bounds and frame and frame.w * frame.h
                   and (e.bounds.w * e.bounds.h) / (frame.w * frame.h) >= 0.4)
        if e.role in _CANVAS_ROLES and big:
            return True
    return False


def needs_vision(snap: Snapshot | None) -> bool:
    """True when the tree is too thin to plan from (custom-drawn UIs, canvases, games).

    Small real dialogs (two buttons) stay in tree mode: only an empty tree, or a few controls next
    to a large custom-drawn surface, switch to vision. The planner can still ask with "look".
    """
    if snap is None or not snap.elements:
        return True
    n = actionable_count(snap)
    return n == 0 or (n < MIN_ACTIONABLE and _has_canvas(snap))


VISION_PROMPT = """SCREEN MODE: you also get a screenshot ({w} x {h} pixels, origin top-left).
Look at it the way a person would and act on what you see: point at things by pixel x,y of THIS
screenshot (click, drag, scroll, hover, mark...), or use element ids from the list when they
match. Plan every step you can already see (at most {n}); repeated clicks in one plan are fine.
If those steps finish the GOAL, end with {{"done":true,"say":"..."}} right after them. Stop
without "done" only when you must see the result first (a menu or page opens): a fresh
screenshot follows once the screen settles, so never plan "wait_for".
Sliders and handles: drag the knob to the exact point (75% = left end + 0.75 * track length).
If the GOAL is already visibly done, output only {{"done":true,"say":"..."}}. If you are
blocked (CAPTCHA, password, verification code), output only
{{"do":"ask","text":"<what the user must do>"}}."""
