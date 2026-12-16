# ruff: noqa: E501
"""CulDesktop against a mocked MCP session (no binary, no display)."""

import pytest

from swoopr.desktop import launch
from swoopr.desktop.cul import CulDesktop, find_cul_bin

TREE = [
    {"index": 0, "depth": 0, "role": "frame", "name": "Notes", "states": ["enabled", "active"]},
    {"index": 1, "parent_index": 0, "depth": 1, "role": "push button", "name": "New",
     "states": ["enabled"], "actions": ["click"]},
    {"index": 2, "parent_index": 0, "depth": 1, "role": "text", "name": "Body",
     "states": ["enabled", "focused"], "supports_editable_text": True},
]


class Scripted(CulDesktop):
    """Replaces the MCP transport with canned replies; records tool calls."""

    def __init__(self, replies):
        super().__init__(bin_path="/nonexistent")
        self.replies = replies  # tool -> list of payloads (popped in order, last repeats)
        self.calls: list[tuple[str, dict]] = []
        self._session = object()  # pretend started

    async def _call(self, name, args=None):
        args = {k: v for k, v in (args or {}).items() if v is not None}
        self.calls.append((name, args))
        q = self.replies[name]
        payload = q.pop(0) if len(q) > 1 else q[0]
        return dict(payload), [], 1.0


def state(sid, tree=TREE):
    return {"snapshot_id": sid, "accessibility_tree": tree, "window_context": {"title": "Notes", "app_id": "notes"}}


async def test_snapshot_targets_focused_window_and_maps_ids():
    d = Scripted({"focused_window": [{"focused_window": {"window_id": 7, "pid": 42}}],
                  "get_app_state": [state("cul-1")]})
    snap = await d.snapshot()
    name, args = d.calls[1]
    assert name == "get_app_state" and args["window_id"] == 7 and args["include_screenshot"] is False
    assert snap.app == "notes" and snap.window == "Notes" and len(snap.elements) == 3
    assert snap.focused == snap.elements[2].id and snap.captured_ms >= 0


async def test_click_uses_element_index_and_snapshot_id():
    d = Scripted({"focused_window": [{"focused_window": {"window_id": 7}}],
                  "get_app_state": [state("cul-1")], "click": [{"ok": True, "route": "atspi-action"}]})
    snap = await d.snapshot()
    r = await d.click(snap.elements[1].id)
    assert r.ok and r.route == "atspi-action" and r.latency_ms > 0
    assert d.calls[-1] == ("click", {"button": "left", "click_count": 1, "element_index": 1, "snapshot_id": "cul-1"})


async def test_stale_snapshot_triggers_resnapshot_and_retry_by_stable_id():
    shifted = [dict(n, index=n["index"] + 5, **({"parent_index": n["parent_index"] + 5} if "parent_index" in n else {}))
               for n in TREE]
    d = Scripted({
        "focused_window": [{}],
        "get_app_state": [state("cul-1"), state("cul-2", shifted)],
        "click": [{"error": "snapshot_id 'cul-1' is not the cached snapshot: later replaced"}, {"ok": True}],
    })
    d.replies["focused_window"] = [{"focused_window": None}]
    snap = await d.snapshot("desktop")
    r = await d.click(snap.elements[1].id)
    assert r.ok
    clicks = [a for n, a in d.calls if n == "click"]
    assert clicks[0]["element_index"] == 1 and clicks[1]["element_index"] == 6 and clicks[1]["snapshot_id"] == "cul-2"


async def test_observe_returns_new_snapshot_and_unknown_id_fails_cleanly():
    d = Scripted({"get_app_state": [state("cul-1")], "focused_window": [{"focused_window": {"window_id": 1}}],
                  "type_text": [{"ok": True, **state("cul-2")}]})
    snap = await d.snapshot()
    r = await d.type("x", into=snap.elements[2].id, observe=True)
    assert r.ok and r.snapshot is not None and r.snapshot.id == "cul-2"
    assert d.calls[-1][1]["include_tree"] is True
    bad = await d.type("x", into="e000000")
    assert not bad.ok and "unknown element" in bad.detail


async def test_error_payload_becomes_failed_result_and_find_is_local():
    d = Scripted({"get_app_state": [state("cul-1")], "focused_window": [{"focused_window": {"window_id": 1}}],
                  "press_key": [{"error": "no focus"}]})
    await d.snapshot()
    r = await d.key("ctrl+l")
    assert not r.ok and r.detail == "no focus"
    found = await d.find("new")
    assert [e.name for e in found] == ["New"]
    assert all(c[0] != "get_tree_page" for c in d.calls)


def test_find_cul_bin_env(tmp_path, monkeypatch):
    f = tmp_path / "cul"
    f.write_text("#!/bin/sh\n")
    f.chmod(0o755)
    monkeypatch.setenv("SWOOPR_CUL_BIN", str(f))
    assert find_cul_bin() == str(f)


APPS = [
    {"id": "org.gnome.TextEditor.desktop", "name": "Text Editor", "exec": "gnome-text-editor", "generic": ""},
    {"id": "firefox.desktop", "name": "Firefox Web Browser", "exec": "firefox", "generic": "Web Browser"},
    {"id": "org.gnome.Nautilus.desktop", "name": "Files", "exec": "nautilus", "generic": "File Manager"},
]


@pytest.mark.parametrize("q,want", [
    ("org.gnome.TextEditor", "Text Editor"), ("text editor", "Text Editor"), ("firefox", "Firefox Web Browser"),
    ("files", "Files"), ("nautilus", "Files"), ("Text Edtor", "Text Editor"),
])
def test_resolve_app(q, want):
    assert launch.resolve_app(q, APPS)["name"] == want


def test_resolve_app_none():
    assert launch.resolve_app("zzzzqqq", APPS) is None
