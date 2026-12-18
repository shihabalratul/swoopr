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


# ---- vision mode: pixel input -------------------------------------------------------------
import base64  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from swoopr.desktop.atspi import AtspiDesktop  # noqa: E402


class ShotScripted(Scripted):
    """Like Scripted but screenshot calls also return one image block."""

    async def _call(self, name, args=None):
        p, _, ms = await super()._call(name, args)
        imgs = [SimpleNamespace(data=base64.b64encode(b"jpg").decode(), mime_type="image/jpeg")] if name == "screenshot" else []
        return p, imgs, ms


WIN_SHOT = {"width": 1280, "height": 720, "coordinate_width": 1920, "coordinate_height": 1080,
            "cropped_to_window": True}
FULL_SHOT = {"width": 1280, "height": 720, "coordinate_width": 1920, "coordinate_height": 1080,
             "cropped_to_window": False}


async def test_screenshot_window_fills_coord_fields():
    d = ShotScripted({"focused_window": [{"focused_window": {"window_id": 9}}], "screenshot": [WIN_SHOT]})
    im = await d.screenshot()
    assert (im.width, im.height, im.coord_width, im.coord_height) == (1280, 720, 1920, 1080)
    assert im.window_relative is True and im.origin is None
    assert im.to_coords(640, 360) == (960, 540)
    assert d.calls[-1][1]["window_id"] == 9 and d.calls[-1][1]["raise_window"] is False


async def test_screenshot_full_and_monitor_origin():
    d = ShotScripted({"screenshot": [FULL_SHOT]})
    im = await d.screenshot(window_only=False)
    assert im.window_relative is False and im.origin == (0, 0)
    assert d.calls[-1][1]["full_screen"] is True
    d = ShotScripted({"screenshot": [dict(FULL_SHOT, monitor_x=1920, monitor_y=0)]})
    assert (await d.screenshot(window_only=False)).origin == (1920, 0)


async def test_relative_click_sends_window_relative_background():
    d = ShotScripted({"focused_window": [{"focused_window": {"window_id": 9}}], "screenshot": [WIN_SHOT],
                      "click": [{"ok": True}]})
    await d.screenshot()
    r = await d.click((100, 50), relative=True, button="right", count=2)
    assert r.ok
    assert d.calls[-1] == ("click", {"button": "right", "click_count": 2, "x": 100, "y": 50,
                                     "window_id": 9, "relative": True, "delivery": "background"})


async def test_background_refusal_falls_back_and_is_remembered():
    d = ShotScripted({"focused_window": [{"focused_window": {"window_id": 9}}], "screenshot": [WIN_SHOT],
                      "click": [{"ok": False, "message": "Not sent: background delivery is not available here"},
                                {"ok": True}]})
    await d.screenshot()
    r = await d.click((1, 2), relative=True)
    assert r.ok
    clicks = [a for n, a in d.calls if n == "click"]
    assert clicks[0]["delivery"] == "background" and "delivery" not in clicks[1]
    await d.click((3, 4), relative=True)  # remembered: no more background attempts
    clicks = [a for n, a in d.calls if n == "click"]
    assert len(clicks) == 3 and "delivery" not in clicks[2]


async def test_relative_click_without_screenshot_window_refused():
    d = ShotScripted({"click": [{"ok": True}]})
    r = await d.click((1, 2), relative=True)
    assert not r.ok and not d.calls


async def test_drag_screen_coords_and_relative_refusal():
    d = ShotScripted({"drag": [{"ok": True}], "screenshot": [WIN_SHOT], "focused_window": [{"focused_window": {"window_id": 9}}]})
    r = await d.drag((10, 20), (30, 40))
    assert r.ok and d.calls[-1] == ("drag", {"start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40})
    await d.screenshot()  # window crop: origin unknown
    r = await d.drag((10, 20), (30, 40), relative=True)
    assert not r.ok and "full-screen screenshot" in r.detail
    assert [n for n, _ in d.calls].count("drag") == 1


async def test_relative_drag_uses_known_origin():
    d = ShotScripted({"drag": [{"ok": True}], "screenshot": [dict(FULL_SHOT, monitor_x=100, monitor_y=50)]})
    await d.screenshot(window_only=False)
    r = await d.drag((10, 20), (30, 40), relative=True)
    assert r.ok and d.calls[-1][1] == {"start_x": 110, "start_y": 70, "end_x": 130, "end_y": 90}


async def test_scroll_at_point():
    d = ShotScripted({"scroll": [{"ok": True}]})
    await d.scroll(None, 2, at=(5, 6))
    assert d.calls[-1] == ("scroll", {"direction": "down", "pages": 2, "x": 5, "y": 6})


async def test_atspi_refuses_pixel_input():
    a = AtspiDesktop()
    for r in (await a.click((1, 2)), await a.click((1, 2), relative=True), await a.drag((1, 2), (3, 4))):
        assert not r.ok and r.detail == "pixel input needs the computer-use-linux backend"


async def test_typing_into_a_field_falls_back_to_click_and_own_keyboard():
    """CUL's text path can need a GNOME Shell extension; Swoopr then types like a person."""
    from swoopr.desktop.cul import CulDesktop
    from swoopr.types import ActionResult

    d = CulDesktop("/nonexistent")
    calls = []

    async def act(tool, args, element=None, observe=False):
        calls.append((tool, element))
        if tool == "type_text":
            return ActionResult(False, "GNOME Shell extension failed")
        return ActionResult(True, "")

    class Kb:
        def type_text(self, text):
            calls.append(("kbd", text))

    async def own_kb():
        return Kb()

    d._act, d._own_keyboard = act, own_kb
    r = await d.type("hello", into="e5")
    assert r.ok and calls == [("type_text", "e5"), ("click", "e5"), ("kbd", "hello")]


async def test_snapshot_reads_the_whole_tree_when_the_helper_spills_it_to_a_file(tmp_path, monkeypatch):
    # A big web page: the helper returns only the first nodes inline, the rest in a file.
    import json as _json

    big = TREE + [{"index": i, "parent_index": 0, "depth": 1, "role": "push button", "name": f"Field {i}",
                   "states": ["enabled"], "actions": ["click"]} for i in range(3, 300)]
    f = tmp_path / "tree.json"
    f.write_text(_json.dumps(big))
    spilled = {**state("cul-1", TREE[:2]), "accessibility_tree_truncated": True,
               "accessibility_tree_spill": {"path": str(f), "node_count": len(big), "inline_node_count": 2}}
    d = Scripted({"focused_window": [{"focused_window": {"window_id": 7}}], "get_app_state": [spilled],
                  "click": [{"ok": True}]})
    monkeypatch.delenv("SWOOPR_SCREEN_NODES", raising=False)
    snap = await d.snapshot()
    assert len(snap.elements) == 300  # not just the 2 inline nodes
    assert d.calls[1][1]["max_nodes"] == 800  # the default screen budget
    await d.click(next(e.id for e in snap.elements if e.name == "Field 250"))
    assert d.calls[-1][1]["element_index"] == 250


async def test_screen_budget_is_a_setting(monkeypatch):
    monkeypatch.setenv("SWOOPR_SCREEN_NODES", "1500")
    d = Scripted({"focused_window": [{"focused_window": {"window_id": 7}}], "get_app_state": [state("cul-1")]})
    await d.snapshot()
    assert d.calls[1][1]["max_nodes"] == 1500
