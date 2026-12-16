# ruff: noqa: E501
"""Backend-neutral window selection: shell filtering, focus picking, title/app matching."""

from __future__ import annotations

import re

SHELL_APPS = frozenset({
    "gnome-shell", "plasmashell", "xfdesktop", "xfce4-panel", "budgie-panel", "cinnamon", "mutter",
    "ibus-ui-gtk3", "gjs", "nautilus-desktop", "ags", "waybar", "hyprpaper", "swaybg",
})


def is_shell(app: str | None, title: str | None) -> bool:
    """True for desktop-shell surfaces that must never be treated as the user's application window."""
    a = (app or "").strip().lower()
    t = (title or "").strip().lower()
    return a in SHELL_APPS or t == "main stage"


def matches(query: str, app: str | None, title: str | None) -> int:
    """0 = no match, 1 = app-name match, 2 = title substring/regex match, 3 = exact title."""
    q = (query or "").strip()
    if not q:
        return 0
    ql, t, a = q.lower(), (title or "").lower(), (app or "").lower()
    if t == ql:
        return 3
    if ql in t:
        return 2
    try:
        if re.search(q, title or "", re.I):
            return 2
    except re.error:
        pass
    if a and (ql == a or ql in a):
        return 1
    return 0


def pick_window(items: list[dict], query: str | None = None) -> dict | None:
    """Choose from window dicts (keys: app_id, title, focused). Later items count as more recently appeared.

    With ``query``: best match (title beats app), real windows beat shell, focused beats others, later wins.
    Without: focused real window, else the most recent real window, else a shell window, else None.
    """
    if query:
        scored = []
        for i, w in enumerate(items):
            m = matches(query, w.get("app_id"), w.get("title"))
            if m:
                scored.append((m, not is_shell(w.get("app_id"), w.get("title")), bool(w.get("focused")), i, w))
        return max(scored, key=lambda s: s[:4])[4] if scored else None
    real = [w for w in items if not is_shell(w.get("app_id"), w.get("title"))]
    for w in real:
        if w.get("focused"):
            return w
    if real:
        return real[-1]
    return next((w for w in items if w.get("focused")), items[-1] if items else None)


def find_in_text(goal: str, items: list[dict]) -> str | None:
    """Auto-detect a window target from a goal: a quoted title or an app name matching an open window."""
    real = [w for w in items if not is_shell(w.get("app_id"), w.get("title"))]
    for m in re.finditer(r'"([^"]{2,80})"|“([^”]{2,80})”|\'([^\']{3,80})\'', goal):
        q = next(g for g in m.groups() if g)
        for w in real:
            if matches(q, None, w.get("title")) >= 2:
                return w.get("title") or q
    low = goal.lower()
    for w in reversed(real):
        a = (w.get("app_id") or "").strip().lower()
        if len(a) >= 3 and re.search(rf"(?<![\w-]){re.escape(a)}(?![\w-])", low):
            return w.get("app_id")
    return None
