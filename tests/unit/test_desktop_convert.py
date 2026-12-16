# ruff: noqa: E501
from swoopr.desktop.convert import build_snapshot, nodes_to_elements, norm_role, norm_states


def _tree():
    return [
        {"index": 0, "depth": 0, "role": "frame", "name": "Editor", "states": ["enabled", "active"]},
        {"index": 1, "parent_index": 0, "depth": 1, "role": "push button", "name": "Save",
         "states": ["enabled", "focusable"], "actions": ["click"],
         "bounds": {"x": 1, "y": 2, "width": 30, "height": 10}},
        {"index": 2, "parent_index": 0, "depth": 1, "role": "text", "name": "Body",
         "states": ["enabled", "focused"], "supports_editable_text": True,
         "text": {"content": "hello￼", "character_count": 6}},
        {"index": 3, "parent_index": 0, "depth": 1, "role": "push button", "name": "Save",
         "states": ["focusable"], "actions": [{"name": "press"}]},
        {"index": 4, "parent_index": 0, "depth": 1, "role": "panel", "states": ["enabled"]},
    ]


def test_role_and_state_mapping():
    assert norm_role("push button") == "button"
    assert norm_role("text", editable=True) == "entry"
    assert norm_role("text") == "text"
    assert norm_role("Some New Role") == "some-new-role"
    assert norm_states(["enabled", "checked", "pressed"]) == {"checked", "on"}
    assert "disabled" in norm_states(["focusable"])
    assert norm_states([]) == frozenset()


def test_conversion_fields():
    els, trunc = nodes_to_elements(_tree())
    assert not trunc and len(els) == 5
    save = els[1]
    assert (save.role, save.name, save.actions) == ("button", "Save", ("click",))
    assert save.bounds.center == (16, 7) and save.backend_ref == 1
    body = els[2]
    assert body.role == "entry" and body.text == "hello" and {"focused", "editable"} <= body.states
    assert "disabled" in els[3].states and els[3].actions == ("press",)


def test_ids_unique_and_stable_across_runs():
    a, _ = nodes_to_elements(_tree())
    b, _ = nodes_to_elements(_tree())
    assert [e.id for e in a] == [e.id for e in b]
    assert len({e.id for e in a}) == len(a)  # two "Save" buttons get distinct ids
    assert all(e.id.startswith("e") for e in a)


def test_ids_survive_index_renumbering_and_extra_siblings_after():
    base, _ = nodes_to_elements(_tree())
    shifted = [dict(n, index=n["index"] + 10, **({"parent_index": n["parent_index"] + 10} if "parent_index" in n else {}))
               for n in _tree()]
    again, _ = nodes_to_elements(shifted)
    assert [e.id for e in base] == [e.id for e in again]
    assert [e.backend_ref for e in again] == [10, 11, 12, 13, 14]  # CUL index kept for actions


def test_id_changes_with_path():
    t = _tree()
    t[0]["name"] = "Other"
    a, _ = nodes_to_elements(_tree())
    b, _ = nodes_to_elements(t)
    assert a[1].id != b[1].id


def test_prune_and_cap():
    els, _ = nodes_to_elements(_tree(), prune=True)
    assert [e.name for e in els] == ["Editor", "Save", "Body", "Save"]  # unnamed panel dropped
    els, trunc = nodes_to_elements(_tree(), max_nodes=2)
    assert len(els) == 2 and trunc


def test_build_snapshot():
    s = build_snapshot(_tree(), snapshot_id="s1", app="editor", window=None, captured_ms=12.0)
    assert s.window == "Editor" and s.app == "editor" and s.captured_ms == 12.0
    assert s.focused == s.elements[2].id
    assert s.get(s.focused).name == "Body"
    prompt = s.to_prompt()
    assert 'button "Save"' in prompt and "[focused]" in prompt
