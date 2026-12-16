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
        if "disabled" in e.states:
            continue
        if e.actions or e.role in _ACTIONABLE_ROLES:
            n += 1
    return n


def needs_vision(snap: Snapshot | None) -> bool:
    """True when the tree is too thin to plan from (custom-drawn UIs, canvases, games)."""
    if snap is None or not snap.elements:
        return True
    return actionable_count(snap) < MIN_ACTIONABLE


VISION_PROMPT = """VISION MODE: the tree above is empty or too sparse, so you are given a screenshot
({w} x {h} pixels, origin top-left). Target by pixel instead of element id:
  {{"id":N,"do":"click","x":..,"y":..}} (also double_click / right_click)
  {{"id":N,"do":"drag","x":..,"y":..,"x2":..,"y2":..}}
Keyboard works as usual: key / shortcut / type (type with no target goes to the focused widget).
Coordinates are pixels of THIS screenshot. Plan at most {n} steps then stop (no "done"): a fresh
screenshot follows. Prefer keyboard shortcuts the app is likely to have. Use "risk":"high" for
anything irreversible. Emit {{"do":"look"}} alone to just re-capture the screen. When the GOAL is
visibly complete, output only {{"done":true,"say":"..."}}."""
