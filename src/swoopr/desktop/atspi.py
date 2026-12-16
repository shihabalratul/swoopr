# ruff: noqa: E501
"""AtspiDesktop: fallback Desktop backend over system ``gi`` Atspi (works without computer-use-linux).

Reads: snapshot of the active window (pruned, node-capped), find, window list.
Actions: AT-SPI Action / EditableText interfaces only. Pointer/keyboard synthesis (X11 only via
``Atspi.generate_*_event``) is best effort and reports ``ok=False`` where the session does not allow it.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

from swoopr.desktop import windowsel
from swoopr.desktop.base import Scope
from swoopr.desktop.convert import norm_role, norm_states
from swoopr.types import ActionResult, Element, Image, Rect, Snapshot, stable_id

_Atspi: Any = None
INTERACTIVE_ATSPI_ROLES = frozenset({
    "push button", "toggle button", "check box", "radio button", "menu item", "check menu item",
    "radio menu item", "page tab", "entry", "text", "password text", "combo box", "spin button",
    "slider", "link", "list item", "tree item", "table cell", "terminal", "switch", "menu",
    "search box", "document web", "document frame",
})
LABEL_ROLES = frozenset({"label", "heading", "static", "title bar", "status bar", "paragraph", "caption"})
CLICK_ACTIONS = ("click", "press", "activate", "toggle", "jump", "select", "open")


def _atspi() -> Any:
    global _Atspi
    if _Atspi is None:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        Atspi.init()
        _Atspi = Atspi
    return _Atspi


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:  # noqa: BLE001 - AT-SPI raises GLib.Error for dead/hung objects
        return default


def _try(obj, method: str, *args, default=None):
    return _safe(lambda: getattr(obj, method)(*args), default)


def _read_text(acc, limit: int | None = None) -> str | None:
    A = _atspi()
    n = _safe(lambda: A.Text.get_character_count(acc))
    if n is None:
        return None
    return _safe(lambda: A.Text.get_text(acc, 0, n if limit is None else min(n, limit)))


def _nick(state) -> str:
    return getattr(state, "value_nick", str(state)).replace("_", "-")


def _states(acc) -> set[str]:
    ss = _safe(acc.get_state_set)
    return {_nick(s) for s in (_safe(ss.get_states, []) or [])} if ss is not None else set()


def _apps():
    A = _atspi()
    d = A.get_desktop(0)
    for i in range(_safe(d.get_child_count, 0) or 0):
        a = _safe(lambda i=i: d.get_child_at_index(i))
        if a is not None:
            yield a


def _toplevels():
    for app in _apps():
        for j in range(_safe(app.get_child_count, 0) or 0):
            w = _safe(lambda j=j, app=app: app.get_child_at_index(j))
            if w is not None:
                yield app, w


def _bounds(acc) -> Rect | None:
    A = _atspi()
    ext = _safe(lambda: acc.get_component_iface().get_extents(A.CoordType.SCREEN))
    if ext is None or (ext.width <= 0 and ext.height <= 0):
        return None
    return Rect(ext.x, ext.y, ext.width, ext.height)


def _visible_toplevels() -> list[tuple[Any, Any, set[str]]]:
    """(app, window, states) for showing toplevels, in AT-SPI registration order (oldest app first)."""
    out = []
    for app, w in _toplevels():
        names = _states(w)
        if "showing" in names or "visible" in names or "active" in names:
            out.append((app, w, names))
    return out


def _window_active(acc) -> bool:
    """True if the toplevel window containing ``acc`` has the ACTIVE state (gets real input)."""
    cur = acc
    for _ in range(64):
        parent = _safe(cur.get_parent)
        if parent is None or (_safe(parent.get_role_name) or "") == "application":
            break
        cur = parent
    return "active" in _states(cur)


def find_window(query: str | None = None):
    """(app, window) for the target window, or (None, None).

    No query: the ACTIVE real application window; desktop shells (gnome-shell "Main stage", plasmashell...)
    only if nothing else exists; otherwise the most recently registered app window.
    With a query (title substring/regex or app name): best match, real windows before shell surfaces.
    """
    tl = _visible_toplevels()
    items = [{"app_id": _safe(a.get_name) or "", "title": _safe(w.get_name) or "", "focused": "active" in st,
              "_i": i} for i, (a, w, st) in enumerate(tl)]
    pick = windowsel.pick_window(items, query)
    if pick is None:
        return None, None
    app, win, _ = tl[pick["_i"]]
    return app, win


def active_window():
    """(app, window) accessibles of the active (non-shell preferred) toplevel, or (None, None)."""
    return find_window(None)


def active_app_name() -> str | None:
    app, _ = active_window()
    return _safe(app.get_name) if app is not None else None


def list_toplevels() -> list[dict]:
    out = []
    for app, w, names in _visible_toplevels():
        b = _bounds(w)
        out.append({
            "window_id": None,
            "title": _safe(w.get_name) or "",
            "app_id": _safe(app.get_name) or "",
            "pid": _safe(app.get_process_id),
            "focused": "active" in names,
            "role": _safe(w.get_role_name),
            "bounds": {"x": b.x, "y": b.y, "width": b.w, "height": b.h} if b else None,
        })
    return out


def walk_window(root, *, max_nodes: int = 400, max_depth: int = 24, budget_s: float = 3.0):
    """Pruned DFS. Returns (elements, refs{id: accessible}, truncated).

    Keeps interactive or labelled nodes, skips non-showing subtrees, only reads extents/actions for
    nodes we keep. Ids are stable role/name paths (see swoopr.types.stable_id).
    """
    t_end = time.perf_counter() + budget_s
    elements: list[Element] = []
    refs: dict[str, Any] = {}
    counters: dict[tuple, itertools.count] = {}
    truncated = False
    stack: list[tuple[Any, list, int]] = [(root, [], 0)]
    while stack:
        acc, ppath, depth = stack.pop()
        if len(elements) >= max_nodes or time.perf_counter() > t_end:
            truncated = True
            break
        role = (_safe(acc.get_role_name) or "unknown").lower()
        name = _safe(acc.get_name) or None
        states = _states(acc)
        if depth > 0 and states and "showing" not in states and "visible" not in states:
            continue
        editable = _try(acc, "get_editable_text_iface") is not None or "editable" in states
        nrole = norm_role(role, bool(editable))
        path = [*ppath, (nrole, name)]
        nchild = _safe(acc.get_child_count, 0) or 0
        actions: tuple[str, ...] = ()
        ai = _safe(acc.get_action_iface)
        if ai is not None:
            actions = tuple(_try(ai, "get_action_name", i, default="") for i in range(_try(ai, "get_n_actions", default=0) or 0))
        keep = bool(actions) or role in INTERACTIVE_ATSPI_ROLES or (name and (role in LABEL_ROLES or depth <= 1)) or depth == 0
        if keep:
            text = None
            if (editable or role in ("text", "entry")) and role != "password text":
                text = _read_text(acc, 200)
            occ = next(counters.setdefault((tuple(ppath), nrole, name), itertools.count()))
            eid = stable_id(path, salt=str(occ) if occ else "")
            while eid in refs:
                eid = stable_id(path, salt=f"{occ}:{len(refs)}")
            st = set(norm_states(states))
            elements.append(Element(
                id=eid, role=nrole, name=name, text=text or None, states=frozenset(st), actions=actions,
                bounds=_bounds(acc) if (actions or nrole in ("entry", "text")) else None,
                depth=depth, backend_ref=eid,
            ))
            refs[eid] = acc
        if depth < max_depth:
            kids = []
            for i in range(min(nchild, 200)):
                c = _try(acc, "get_child_at_index", i)
                if c is not None:
                    kids.append((c, path, depth + 1))
            stack.extend(reversed(kids))  # preserve document order
    return elements, refs, truncated


_KEYSYMS = {
    "return": 0xFF0D, "enter": 0xFF0D, "tab": 0xFF09, "escape": 0xFF1B, "esc": 0xFF1B, "backspace": 0xFF08,
    "delete": 0xFFFF, "del": 0xFFFF, "space": 0x20, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53,
    "down": 0xFF54, "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "page_up": 0xFF55,
    "pagedown": 0xFF56, "page_down": 0xFF56, "insert": 0xFF63,
}
_MODSYMS = {
    "ctrl": 0xFFE3, "control": 0xFFE3, "shift": 0xFFE1, "alt": 0xFFE9, "super": 0xFFEB, "meta": 0xFFEB,
    "win": 0xFFEB, "cmd": 0xFFEB,
}


def parse_combo(combo: str) -> list[int]:
    """'ctrl+shift+t' -> [ctrl, shift, 't'] X11 keysyms (modifiers first, key last)."""
    parts = [p.strip() for p in combo.replace(" ", "+").split("+") if p.strip()] if combo.strip() != "+" else ["plus"]
    if not parts:
        raise ValueError("empty key combo")
    *mods, key = parts
    out = []
    for m in mods:
        sym = _MODSYMS.get(m.lower())
        if sym is None:
            raise ValueError(f"unknown modifier {m!r} in {combo!r}")
        out.append(sym)
    k = key.lower()
    if k in _KEYSYMS:
        out.append(_KEYSYMS[k])
    elif len(k) > 1 and k[0] == "f" and k[1:].isdigit() and 1 <= int(k[1:]) <= 12:
        out.append(0xFFBE + int(k[1:]) - 1)
    elif k == "plus":
        out.append(ord("+"))
    elif len(key) == 1:
        out.append(ord(key.lower() if mods else key))
    else:
        raise ValueError(f"unknown key {key!r} in {combo!r}")
    return out


PIXEL_MSG = "pixel input needs the computer-use-linux backend"


class AtspiDesktop:
    """Read-mostly fallback. One worker thread owns all AT-SPI calls."""

    # type(into=)/set_value/click(id) act on that exact accessible object (EditableText/Action);
    # the pointer fallback refuses when the element's window is not active. See desktop/guard.py.
    ELEMENT_ACTIONS_FOCUS_FREE = True

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="swoopr-atspi")
        self._refs: dict[str, Any] = {}
        self._snap: Snapshot | None = None
        self._n = 0
        self.target_window: str | None = None  # default window target for snapshot()

    async def _run(self, fn, *a):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *a)

    async def start(self) -> None:
        await self._run(_atspi)

    async def close(self) -> None:
        self._pool.shutdown(wait=False)

    # --------------------------------------------------------------- reads
    def _snapshot_sync(self, scope: Scope, max_nodes: int, window: str | None = None) -> Snapshot:
        t0 = time.perf_counter()
        window = window or self.target_window
        app, win = find_window(window)
        if scope == "desktop":
            raise NotImplementedError("AtspiDesktop does not support scope='desktop'")
        if win is None:
            return Snapshot(id=f"atspi-{self._n}", app=None, window=None, captured_ms=(time.perf_counter() - t0) * 1000)
        root = app if scope == "focused_app" else win
        elements, refs, trunc = walk_window(root, max_nodes=max_nodes)
        self._n += 1
        self._refs = refs
        focused = next((e.id for e in elements if "focused" in e.states and e.role not in ("frame", "window")), None)
        snap = Snapshot(
            id=f"atspi-{self._n}", app=_safe(app.get_name), window=_safe(win.get_name), elements=elements,
            focused=focused, truncated=trunc, captured_ms=(time.perf_counter() - t0) * 1000,
        )
        self._snap = snap
        return snap

    async def snapshot(
        self, scope: Scope = "focused_window", *, max_nodes: int = 400, window: str | None = None,
    ) -> Snapshot:
        return await self._run(self._snapshot_sync, scope, max_nodes, window)

    async def activate(self, window: str) -> ActionResult:
        """Best effort: grab focus on the window's frame (compositors may refuse; Wayland blocks focus stealing)."""
        def do():
            _, win = find_window(window)
            if win is None:
                return False, f"no window matches {window!r}", None
            ci = _safe(win.get_component_iface)
            ok = bool(ci and _safe(ci.grab_focus, False))
            if not ok:
                ok = bool(_safe(lambda: _atspi().Component.grab_focus(win), False))
            return ok, _safe(win.get_name) or "", "atspi-grab-focus"
        return await self._run(self._timed, do)

    async def find(self, query: str, *, role: str | None = None, limit: int = 10) -> list[Element]:
        snap = self._snap or await self.snapshot()
        q = query.lower()
        hits = [e for e in snap.elements if (role is None or e.role == role)
                and (q in (e.name or "").lower() or q in (e.text or "").lower() or q == e.id)]
        return hits[:limit]

    async def windows(self) -> list[dict]:
        return await self._run(list_toplevels)

    async def drag(
        self, start: tuple[int, int], end: tuple[int, int], *, relative: bool = False, observe: bool = False,
    ) -> ActionResult:
        return ActionResult(False, PIXEL_MSG, route="atspi")

    async def screenshot(self, *, window_only: bool = True, max_width: int = 1280) -> Image:
        raise NotImplementedError("AtspiDesktop cannot take screenshots; use CulDesktop")

    async def doctor(self) -> dict:
        def check() -> dict:
            try:
                A = _atspi()
                n = A.get_desktop(0).get_child_count()
                return {"backend": "atspi", "ok": True, "apps": n,
                        "readiness": {"can_build_accessibility_tree": True, "blockers": []}}
            except Exception as e:  # noqa: BLE001
                return {"backend": "atspi", "ok": False, "readiness": {"blockers": [repr(e)]}}
        return await self._run(check)

    # --------------------------------------------------------------- actions
    def _timed(self, fn) -> ActionResult:
        t0 = time.perf_counter()
        try:
            ok, detail, route = fn()
        except Exception as e:  # noqa: BLE001
            ok, detail, route = False, repr(e), None
        return ActionResult(ok, detail, route=route, latency_ms=(time.perf_counter() - t0) * 1000)

    async def _observe(self, r: ActionResult, observe: bool) -> ActionResult:
        if observe:
            await asyncio.sleep(0.15)
            r.snapshot = await self.snapshot()
        return r

    async def click(
        self, target: str | tuple[int, int], *, button: Literal["left", "right", "middle"] = "left",
        count: int = 1, observe: bool = False, relative: bool = False,
    ) -> ActionResult:
        if isinstance(target, tuple):
            return ActionResult(False, PIXEL_MSG, route="atspi")

        def do():
            A = _atspi()
            acc = self._refs.get(target)
            if acc is None:
                return False, f"unknown element id {target!r}; take a new snapshot", None
            ai = acc.get_action_iface()
            if ai is not None and button == "left":
                names = [ai.get_action_name(i).lower() for i in range(ai.get_n_actions())]
                pick = next((i for i, n in enumerate(names) if n in CLICK_ACTIONS), 0 if names else None)
                if pick is not None:
                    return bool(ai.do_action(pick)), names[pick], "atspi-action"
            b = _bounds(acc)
            if b is None:
                return False, "element has no action and no bounds", None
            if not _window_active(acc):
                return False, "pointer click refused: the element's window is not focused", None
            cx, cy = b.center
            ok = A.generate_mouse_event(cx, cy, f"{ {'left': 'b1', 'middle': 'b2', 'right': 'b3'}[button] }c")
            return bool(ok), "" if ok else "no action; pointer synthesis unsupported", "atspi-mouse"
        return await self._observe(await self._run(self._timed, do), observe)

    async def set_value(self, target: str, value: str, *, observe: bool = False) -> ActionResult:
        def do():
            acc = self._refs.get(target)
            if acc is None:
                return False, f"unknown element id {target!r}", None
            A = _atspi()
            if acc.get_editable_text_iface() is None:
                return False, "element is not editable text", None
            ok = A.EditableText.set_text_contents(acc, value)
            got = _read_text(acc)
            return bool(ok) and (got is None or got == value), f"readback={got!r}"[:200], "atspi-editable-text"
        return await self._observe(await self._run(self._timed, do), observe)

    async def type(self, text: str, *, into: str | None = None, observe: bool = False) -> ActionResult:
        def do():
            acc = self._refs.get(into) if into else None
            if acc is None:
                snap = self._snap
                fid = snap.focused if snap else None
                acc = self._refs.get(fid) if fid else None
            if acc is None:
                return False, "no target element and no focused element in last snapshot", None
            A = _atspi()
            if acc.get_editable_text_iface() is None:
                return False, "target is not editable text", None
            pos = _safe(lambda: A.Text.get_character_count(acc), 0)
            ok = A.EditableText.insert_text(acc, pos, text, len(text.encode()))
            got = _read_text(acc) or ""
            return bool(ok) and text in got, f"readback={got[-80:]!r}", "atspi-editable-text"
        return await self._observe(await self._run(self._timed, do), observe)

    async def key(self, combo: str, *, observe: bool = False) -> ActionResult:
        def do():
            try:
                seq = parse_combo(combo)
            except ValueError as e:
                return False, str(e), None
            A = _atspi()
            mods, key = seq[:-1], seq[-1]
            ok = True
            for m in mods:
                ok &= bool(A.generate_keyboard_event(m, None, A.KeySynthType.PRESS))
            ok &= bool(A.generate_keyboard_event(key, None, A.KeySynthType.PRESS | A.KeySynthType.RELEASE))
            for m in reversed(mods):
                ok &= bool(A.generate_keyboard_event(m, None, A.KeySynthType.RELEASE))
            return ok, "" if ok else "keyboard synthesis refused by the session", "atspi-keyboard"
        return await self._observe(await self._run(self._timed, do), observe)

    async def scroll(self, target: str | None, dy: int, *, observe: bool = False) -> ActionResult:
        def do():
            acc = self._refs.get(target) if target else None
            if acc is None:
                return False, "scroll needs an element target", None
            ci = acc.get_component_iface()
            if ci is None:
                return False, "no component interface", None
            A = _atspi()
            ok = ci.scroll_to(A.ScrollType.BOTTOM_EDGE if dy > 0 else A.ScrollType.TOP_EDGE)
            return bool(ok), "", "atspi-scroll"
        return await self._observe(await self._run(self._timed, do), observe)

    async def launch(self, app: str, *, wait_window: float = 10.0) -> ActionResult:
        from swoopr.desktop import launch as launcher

        return await launcher.launch_and_wait(app, self.windows, wait_window)

    async def open(self, uri: str) -> ActionResult:
        from swoopr.desktop import launch as launcher

        return await asyncio.to_thread(launcher.open_uri, uri)
