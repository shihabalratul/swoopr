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


VISION_PROMPT = """VISION MODE: the tree above is empty or too sparse, so you are given a screenshot
({w} x {h} pixels, origin top-left). Target by pixel instead of element id:
  {{"id":N,"do":"click","x":..,"y":..}} (also double_click / right_click)
  {{"id":N,"do":"drag","x":..,"y":..,"x2":..,"y2":..}}
  {{"id":N,"do":"mark","x":..,"y":..,"shape":"circle","text":"2-4 words"}} shows the user a spot
MORE INPUT (any app; x,y like click, or target): move / hover (duration_ms) / mouse_down /
  mouse_up (button) / middle_click / triple_click / long_press (duration_ms) / back_button /
  forward_button / hscroll (text = signed lines, + = right) / zoom (text = +/- steps) /
  swipe (text = up|down|left|right|back|forward) / key_down / key_up / hold_key (keys,
  duration_ms). click with keys = modifier click ("keys":"ctrl"). speed: slow|normal|fast.
Keyboard works as usual: key / shortcut / type (type with no target goes to the focused widget).
- Give a risky step another way to do it in "alt" (tried at once if the first way changes
  nothing): {{"do":"shortcut","keys":"super+Up","alt":[{{"do":"double_click","x":..,"y":..}}]}}.
  Prefer the alternative that uses the mouse like a person (click, drag a corner, scroll).
Never click unless the goal needs that click. To scroll (no click first):
{{"id":N,"do":"scroll","x":..,"y":..,"text":"6"}} (text = lines, 3 per wheel notch, a little = 6).
Switch to an open window: {{"id":N,"do":"focus","app":"Claude"}} (never alt+tab).
Websites: {{"id":N,"do":"open","uri":"https://..."}} opens the user's default browser; never launch
a different browser than the one the user named.
Sliders: DRAG the handle (its current knob position) to the exact target point on the track
(e.g. 75% = left end + 0.75 * track length); clicking the track only nudges it a step.
Coordinates are pixels of THIS screenshot. Plan ALL steps you can already see (at most {n}).
If those steps finish the GOAL, end with {{"done":true,"say":"..."}} right after them: do NOT stop
just to check (repeated clicks on the same spot are fine in one plan). Stop without "done" only
when you need to see the screen change first (a menu or dialog will open); a fresh screenshot
follows (taken after the screen stops changing, so never plan "wait_for"). If you are blocked
(CAPTCHA, "verify you are human", password, 2-step code, wrong account and no safe way on), output
only {{"do":"ask","text":"<what the user must do>"}}. Prefer keyboard shortcuts the app has.
Use "risk":"high" for anything irreversible. If the GOAL is already visibly complete, output
only {{"done":true,"say":"..."}}."""
