# ruff: noqa: E501
"""Pure conversion helpers: raw accessibility nodes (CUL JSON / AT-SPI dicts) -> Snapshot/Element.

No I/O and no display needed, so it is fully unit-testable. A raw node is a ``dict`` shaped like
computer-use-linux's *compact* encoding::

    {"index": 3, "parent_index": 1, "depth": 2, "role": "push button", "name": "OK",
     "states": ["enabled", "focused"], "actions": ["click"], "bounds": {"x":..,"y":..,"width":..,"height":..},
     "value": {"current": 1.0, "text": "x"}, "text": {"content": "hello"}, "supports_editable_text": true}
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from typing import Any

from swoopr.types import Element, Rect, Snapshot, stable_id

ROLE_MAP: dict[str, str] = {
    "push button": "button",
    "toggle button": "toggle-button",
    "check box": "checkbox",
    "radio button": "radio",
    "page tab": "tab",
    "page tab list": "tab-list",
    "menu item": "menu-item",
    "check menu item": "menu-item",
    "radio menu item": "menu-item",
    "list item": "list-item",
    "table cell": "cell",
    "combo box": "combobox",
    "password text": "entry",
    "spin button": "spin-button",
    "scroll bar": "scrollbar",
    "tool bar": "toolbar",
    "menu bar": "menubar",
    "status bar": "statusbar",
    "text": "text",
    "redundant object": "generic",
    "section": "section",
}
_STRUCTURAL = frozenset({"filler", "panel", "generic", "section", "redundant object", "unknown", "scroll pane", "viewport"})
_STATE_MAP = {
    "focused": "focused", "selected": "selected", "checked": "checked", "expanded": "expanded",
    "pressed": "on", "editable": "editable", "busy": "busy", "modal": "modal",
}
_MAX_TEXT = 200


def norm_role(role: str | None, editable: bool = False) -> str:
    r = (role or "unknown").strip().lower()
    if r in ("text", "entry") and editable:
        return "entry"
    return ROLE_MAP.get(r, r.replace(" ", "-"))


def norm_states(states: Iterable[str] | None) -> frozenset[str]:
    raw = {s.lower().replace("_", "-") for s in (states or ())}
    out = {_STATE_MAP[s] for s in raw if s in _STATE_MAP}
    # Compact encodings keep "enabled"/"sensitive"; absence on a node that has states == disabled.
    if raw and not ({"enabled", "sensitive"} & raw):
        out.add("disabled")
    return frozenset(out)


def _rect(b: Any) -> Rect | None:
    if not isinstance(b, dict):
        return None
    try:
        return Rect(int(b["x"]), int(b["y"]), int(b.get("width", b.get("w", 0))), int(b.get("height", b.get("h", 0))))
    except (KeyError, TypeError, ValueError):
        return None


def _node_text(node: dict) -> str | None:
    t = node.get("text")
    content = None
    if isinstance(t, dict):
        content = t.get("content")
    elif isinstance(t, str):
        content = t
    if content:
        content = content.replace("￼", "").strip()
    if not content:
        v = node.get("value")
        if isinstance(v, dict):
            content = v.get("text") or (str(v["current"]) if v.get("current") is not None else None)
        elif v is not None:
            content = str(v)
    if not content:
        return None
    return content[:_MAX_TEXT]


def is_interesting(node: dict) -> bool:
    """Client-side pruning: keep nodes a model could act on or read."""
    if node.get("actions") or node.get("supports_editable_text") or node.get("value") is not None:
        return True
    return bool(node.get("name") or _node_text(node))


def nodes_to_elements(
    nodes: list[dict], *, prune: bool = False, max_nodes: int = 400
) -> tuple[list[Element], bool]:
    """Convert raw nodes (parent-before-child order) to Elements with stable role/name-path ids.

    The id hashes the role/name path of ancestors (+ the node's own role/name) and the node's
    occurrence among identical siblings, so it survives re-snapshots while the UI is unchanged.
    Returns (elements, truncated).
    """
    by_index = {n.get("index"): n for n in nodes}
    path_cache: dict[Any, list[tuple[str, str | None]]] = {}
    sibling_counter: dict[tuple, itertools.count] = {}
    used: set[str] = set()
    out: list[Element] = []
    truncated = False

    def path_of(n: dict) -> list[tuple[str, str | None]]:
        idx = n.get("index")
        if idx in path_cache:
            return path_cache[idx]
        parent = by_index.get(n.get("parent_index"))
        base = path_of(parent) if parent is not None and parent is not n else []
        p = [*base, (norm_role(n.get("role"), bool(n.get("supports_editable_text"))), n.get("name"))]
        path_cache[idx] = p
        return p

    for n in nodes:
        if prune and not is_interesting(n):
            continue
        if len(out) >= max_nodes:
            truncated = True
            break
        editable = bool(n.get("supports_editable_text"))
        role = norm_role(n.get("role"), editable)
        path = path_of(n)
        occ = next(sibling_counter.setdefault((n.get("parent_index"), tuple(path[-1])), itertools.count()))
        eid = stable_id(path, salt=str(occ) if occ else "")
        while eid in used:  # extremely rare hash collision / identical path
            eid = stable_id(path, salt=f"{occ}:{len(used)}")
        used.add(eid)
        actions = tuple(a if isinstance(a, str) else a.get("name", "") for a in (n.get("actions") or ()))
        states = set(norm_states(n.get("states")))
        if editable:
            states.add("editable")
        out.append(
            Element(
                id=eid,
                role=role,
                name=(n.get("name") or None),
                text=_node_text(n),
                states=frozenset(states),
                actions=actions,
                bounds=_rect(n.get("bounds")),
                depth=int(n.get("depth") or 0),
                backend_ref=n.get("index"),
            )
        )
    return out, truncated


def build_snapshot(
    nodes: list[dict],
    *,
    snapshot_id: str,
    app: str | None,
    window: str | None,
    captured_ms: float,
    prune: bool = False,
    max_nodes: int = 400,
    truncated: bool = False,
) -> Snapshot:
    elements, trunc = nodes_to_elements(nodes, prune=prune, max_nodes=max_nodes)
    focused = next((e.id for e in elements if "focused" in e.states and e.role not in ("frame", "window")), None)
    if window is None:
        win = next((e for e in elements if e.role in ("frame", "window", "dialog") and e.name), None)
        window = win.name if win else None
    return Snapshot(
        id=snapshot_id, app=app, window=window, elements=elements, focused=focused,
        truncated=truncated or trunc, captured_ms=captured_ms,
    )
