"""Focus guard: never send keystrokes/clicks to a window other than the intended target.

Keyboard input goes to whatever has focus, so when the agent targets a specific window we read the
*really focused* window (``desktop.windows()``, which has no side effects) right before every
focus-dependent input action and refuse on mismatch.

Element-addressed actions (``type(into=id)``, ``set_value``, ``click(id)``) may run unfocused
only when the backend declares ``ELEMENT_ACTIONS_FOCUS_FREE = True``, i.e. it acts on that exact
accessible object (AT-SPI EditableText / Action) and refuses pointer/keyboard fallbacks on its own
when the element's window is not active.
"""

from __future__ import annotations

import re
from typing import Any

from swoopr.types import ActionResult

_INPUT = frozenset({"click", "type", "key", "set_value", "scroll", "drag", "human"})


class FocusGuardError(RuntimeError):
    pass


def _matches(title: str | None, app: str | None, target: str) -> bool:
    hay = f"{title or ''} {app or ''}"
    if target.lower() in hay.lower():
        return True
    try:
        return re.search(target, hay, re.IGNORECASE) is not None
    except re.error:
        return False


def _element_target(name: str, a: tuple, k: dict) -> str | None:
    if name == "type":
        return k.get("into")
    if name in ("click", "set_value"):
        t = k.get("target") or (a[0] if a else None)
        return t if isinstance(t, str) else None  # pixel targets: never element-addressed
    if name == "scroll":
        if k.get("at") is not None:
            return None
        return k.get("target") or (a[0] if a else None)
    return None


class FocusGuard:
    """Wraps a Desktop; input actions require the focused window to match ``target``."""

    def __init__(self, desktop: Any, target: str):
        self._d = desktop
        self.target = target
        # Set by the agent right after it brought ``target`` forward itself, for apps that
        # report no focus at all (Chrome, Electron): "nothing focused" is then accepted; a
        # different window in front is still refused.
        self.allow_unknown = False

    async def _focused(self) -> dict | None:
        try:
            wins = await self._d.windows()
        except Exception:  # noqa: BLE001
            return None
        return next((w for w in wins if w.get("focused")), None)

    async def _check(self) -> ActionResult | None:
        fw = await self._focused()
        if fw is not None and _matches(fw.get("title"), fw.get("app_id"), self.target):
            return None
        if fw is None and self.allow_unknown:
            return None
        who = f"{fw.get('title')!r} ({fw.get('app_id')})" if fw else "unknown"
        return ActionResult(
            ok=False,
            detail=f"focus guard: refused — focused window is {who}, "
            f"not the target {self.target!r}",
        )

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._d, name)
        if name not in _INPUT:
            return attr
        focus_free = bool(getattr(self._d, "ELEMENT_ACTIONS_FOCUS_FREE", False))

        async def guarded(*a: Any, **k: Any) -> ActionResult:
            if not (focus_free and _element_target(name, a, k)):
                refused = await self._check()
                if refused is not None:
                    return refused
            return await attr(*a, **k)

        return guarded
