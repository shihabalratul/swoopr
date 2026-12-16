# ruff: noqa: E501
"""FakeDesktop: scripted, in-memory Desktop for other modules' unit tests (no display needed).

    fake = FakeDesktop([snap_before, snap_after])      # snapshot() returns them in order (last one repeats)
    await fake.click("e1")                              # recorded in fake.actions: [("click", "e1", {...})]
    fake.advance_on = {"click", "type"}                 # actions that move to the next scripted snapshot

Use :func:`make_snapshot` to build snapshots tersely.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from typing import Literal

from swoopr.desktop import windowsel
from swoopr.desktop.base import Scope
from swoopr.types import ActionResult, Element, Image, Rect, Snapshot, stable_id


def make_snapshot(
    items: Sequence[tuple | dict | Element], *, app: str = "fake-app", window: str = "Fake Window",
    focused: str | None = None, snap_id: str | None = None,
) -> Snapshot:
    """items: (role, name[, text]) tuples, dicts of Element kwargs, or Elements. Ids from stable_id."""
    els: list[Element] = []
    seen: dict[tuple, int] = {}
    for it in items:
        if isinstance(it, Element):
            els.append(it)
            continue
        d = dict(it) if isinstance(it, dict) else dict(zip(("role", "name", "text"), it, strict=False))
        key = (d["role"], d.get("name"))
        n = seen.get(key, 0)
        seen[key] = n + 1
        eid = d.pop("id", None) or stable_id([("window", window), key], salt=str(n) if n else "")
        d.setdefault("bounds", Rect(10, 10 + 30 * len(els), 100, 24))
        if "states" in d:
            d["states"] = frozenset(d["states"])
        els.append(Element(id=eid, **d))
    if focused is None:
        focused = next((e.id for e in els if "focused" in e.states), None)
    return Snapshot(id=snap_id or f"fake-{next(_ids)}", app=app, window=window, elements=els, focused=focused)


_ids = itertools.count(1)


class FakeDesktop:
    def __init__(
        self,
        snapshots: Snapshot | Sequence[Snapshot] | Callable[[], Snapshot] | None = None,
        *,
        windows: list[dict] | None = None,
        advance_on: set[str] | None = None,
        fail: set[str] | None = None,
    ) -> None:
        if snapshots is None:
            snapshots = make_snapshot([])
        if isinstance(snapshots, Snapshot):
            snapshots = [snapshots]
        self._script = snapshots
        self._i = 0
        self.advance_on: set[str] = set(advance_on or {"click", "drag", "type", "key", "set_value", "scroll", "launch", "open"})
        self.fail: set[str] = set(fail or ())  # action names that return ok=False
        self._windows = windows if windows is not None else [
            {"window_id": 1, "title": "Fake Window", "app_id": "fake-app", "focused": True}]
        self.actions: list[tuple[str, object, dict]] = []
        self.target_window: str | None = None
        self.started = False
        self.closed = False
        self.screenshot_image = Image(b"\xff\xd8\xff\xd9", 1, 1, coord_width=1, coord_height=1)  # settable: coord fields, window_relative, origin

    # ---- helpers
    @property
    def current(self) -> Snapshot:
        if callable(self._script):
            return self._script()
        return self._script[min(self._i, len(self._script) - 1)]

    def _record(self, name: str, target: object, observe: bool, **kw) -> ActionResult:
        self.actions.append((name, target, kw))
        ok = name not in self.fail
        if ok and name in self.advance_on and not callable(self._script):
            self._i = min(self._i + 1, len(self._script) - 1)
        return ActionResult(ok, "" if ok else f"fake failure for {name}", route="fake",
                            snapshot=self.current if observe else None, latency_ms=0.1)

    def names(self) -> list[str]:
        return [a[0] for a in self.actions]

    # ---- Desktop protocol
    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def snapshot(
        self, scope: Scope = "focused_window", *, max_nodes: int = 400, window: str | None = None,
    ) -> Snapshot:
        window = window or self.target_window
        self.actions.append(("snapshot", scope, {"max_nodes": max_nodes, "window": window}))
        s = self.current
        if window and windowsel.pick_window(self._windows, window) is None and not callable(self._script):
            raise LookupError(f"no window matches {window!r}")
        if len(s.elements) > max_nodes:
            return Snapshot(s.id, s.app, s.window, s.elements[:max_nodes], s.focused, True, s.captured_ms)
        return s

    async def activate(self, window: str) -> ActionResult:
        w = windowsel.pick_window(self._windows, window)
        self.actions.append(("activate", window, {}))
        if w is None:
            return ActionResult(False, f"no window matches {window!r}", route="fake")
        for x in self._windows:
            x["focused"] = x is w
        return ActionResult(True, w.get("title") or "", route="fake")

    async def find(self, query: str, *, role: str | None = None, limit: int = 10) -> list[Element]:
        self.actions.append(("find", query, {"role": role}))
        q = query.lower()
        return [e for e in self.current.elements
                if (role is None or e.role == role)
                and (q in (e.name or "").lower() or q in (e.text or "").lower() or q == e.id)][:limit]

    async def click(
        self, target: str | tuple[int, int], *, button: Literal["left", "right", "middle"] = "left",
        count: int = 1, observe: bool = False, relative: bool = False,
    ) -> ActionResult:
        kw: dict = {"button": button, "count": count}
        if relative:
            kw["relative"] = True
        return self._record("click", target, observe, **kw)

    async def drag(
        self, start: tuple[int, int], end: tuple[int, int], *, relative: bool = False, observe: bool = False,
    ) -> ActionResult:
        return self._record("drag", (start, end), observe, relative=relative)

    async def type(self, text: str, *, into: str | None = None, observe: bool = False) -> ActionResult:
        return self._record("type", text, observe, into=into)

    async def set_value(self, target: str, value: str, *, observe: bool = False) -> ActionResult:
        return self._record("set_value", target, observe, value=value)

    async def key(self, combo: str, *, observe: bool = False) -> ActionResult:
        return self._record("key", combo, observe)

    async def scroll(self, target: str | None, dy: int, *, observe: bool = False) -> ActionResult:
        return self._record("scroll", target, observe, dy=dy)

    async def launch(self, app: str, *, wait_window: float = 10.0) -> ActionResult:
        return self._record("launch", app, False)

    async def open(self, uri: str) -> ActionResult:
        return self._record("open", uri, False)

    async def windows(self) -> list[dict]:
        return list(self._windows)

    async def screenshot(self, *, window_only: bool = True, max_width: int = 1280) -> Image:
        self.actions.append(("screenshot", window_only, {}))
        return self.screenshot_image

    async def doctor(self) -> dict:
        return {"backend": "fake", "readiness": {"can_build_accessibility_tree": True, "blockers": []}}
