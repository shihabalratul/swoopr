from swoopr.brain.replay import MAX_FAILS, ReplayCache, make_key, normalize_goal
from swoopr.types import Cond, Step, StepResult


def res(id_, do="click", target=None, expect=True, ok=True):
    return StepResult(
        step=Step(id=id_, do=do, target=target, expect=Cond(window="x") if expect else None), ok=ok
    )


def test_normalize():
    assert normalize_goal("  Please, open   Firefox!! ") == "open firefox"
    assert normalize_goal("Hey can you OPEN firefox please") == "open firefox"
    assert make_key("Open X", "App") == make_key("open x", "app")


def test_record_lookup_roundtrip(tmp_path):
    p = tmp_path / "r.json"
    c = ReplayCache(p)
    known = {"e1": ("button", "Go")}
    rec = c.record("do it", "app", [res(1, target="e1"), res(2, "key")], known, say="done")
    assert rec and len(c) == 1
    c2 = ReplayCache(p)  # persisted
    r = c2.lookup("Do it!", "app")
    assert r.say == "done" and r.steps[0].desc == ("button", "Go") and r.steps[1].desc is None
    assert c2.lookup("do it", "other") is None


def test_only_verified_runs_recorded(tmp_path):
    c = ReplayCache(tmp_path / "r.json")
    assert c.record("g", "a", [res(1, ok=False)], {}) is None
    assert c.record("g", "a", [res(1, expect=False)], {}) is None  # nothing verified
    assert c.record("g", "a", [], {}) is None
    assert len(c) == 0


def test_demote_disables_after_max_fails(tmp_path):
    c = ReplayCache(tmp_path / "r.json")
    c.record("g", "a", [res(1)], {})
    for _ in range(MAX_FAILS):
        assert c.lookup("g", "a")
        c.demote("g", "a")
    assert c.lookup("g", "a") is None
    c.record("g", "a", [res(1)], {})  # re-recorded run resets
    assert c.lookup("g", "a")


def test_hit_resets_fails_and_patch_replaces_tail(tmp_path):
    c = ReplayCache(tmp_path / "r.json")
    c.record("g", "a", [res(1, target="e1"), res(2, target="e2")], {"e1": ("button", "A")})
    c.demote("g", "a")
    c.mark_hit("g", "a")
    r = c.lookup("g", "a")
    assert r.fails == 0 and r.hits == 1
    c.patch("g", "a", 1, [res(5, target="e9"), res(6, ok=False)], {"e9": ("button", "Z")})
    r = c.lookup("g", "a")
    assert [s.step.id for s in r.steps] == [1, 5] and r.steps[1].desc == ("button", "Z")


def test_corrupt_file_is_ignored(tmp_path):
    p = tmp_path / "r.json"
    p.write_text("{not json")
    assert ReplayCache(p).lookup("g", None) is None
