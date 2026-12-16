"""Focus guard: never send keystrokes/clicks to a window other than the intended target.

Keyboard input goes to whatever has focus, so when the agent targets a specific window we check
the *focused* window right before every input action and refuse on mismatch.
"""

from __future__ import annotations

import re
from typing import Any

from swoopr.types import ActionResult

_INPUT = frozenset({"click", "type", "key", "set_value", "scroll"})


class FocusGuardError(RuntimeError):
    pass


def _matches(title: str | None, app: str | None, target: str) -> bool:
    hay = f"{title or ''} {app or ''}"
    try:
        return re.search(target, hay, re.IGNORECASE) is not None
    except re.error:
        return target.lower() in hay.lower()


class FocusGuard:
    """Wraps a Desktop; input actions require the focused window to match ``target``."""

    def __init__(self, desktop: Any, target: str):
        self._d = desktop
        self.target = target

    async def _check(self) -> ActionResult | None:
        snap = await self._d.snapshot("focused_window", max_nodes=1)
        if _matches(snap.window, snap.app, self.target):
            return None
        return ActionResult(
            ok=False,
            detail=(
                f"focus guard: refused — focused window is {snap.window!r} ({snap.app}), "
                f"not the target {self.target!r}"
            ),
        )

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._d, name)
        if name not in _INPUT:
            return attr

        async def guarded(*a: Any, **k: Any) -> ActionResult:
            refused = await self._check()
            if refused is not None:
                return refused
            return await attr(*a, **k)

        return guarded
