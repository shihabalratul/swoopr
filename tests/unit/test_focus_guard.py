from swoopr.desktop.guard import FocusGuard
from swoopr.types import ActionResult


class _D:
    ELEMENT_ACTIONS_FOCUS_FREE = False

    def __init__(self, focused_title):
        self.focused_title, self.calls, self.snaps = focused_title, [], 0

    async def windows(self):
        return [{"title": "Other", "app_id": "x", "focused": False},
                {"title": self.focused_title, "app_id": "app", "focused": True}]

    async def snapshot(self, *a, **k):  # the guard must never call this (it clobbers caches)
        self.snaps += 1
        raise AssertionError("guard must not snapshot")

    async def type(self, text, *, into=None, **k):
        self.calls.append(("type", text, into))
        return ActionResult(ok=True)

    async def key(self, combo, **k):
        self.calls.append(("key", combo))
        return ActionResult(ok=True)


class _FreeD(_D):
    ELEMENT_ACTIONS_FOCUS_FREE = True


async def test_refuses_when_other_window_focused():
    d = _D("Mozilla Firefox")
    r = await FocusGuard(d, "Swoopr Scratch").type("hello")
    assert not r.ok and "focus guard" in r.detail and d.calls == []


async def test_allows_target_window():
    d = _D("Swoopr Scratch abc")
    r = await FocusGuard(d, "Swoopr Scratch").type("hello")
    assert r.ok and d.calls == [("type", "hello", None)]


async def test_title_with_regex_chars_matches_literally():
    d = _D("Report (draft) [1]")
    assert (await FocusGuard(d, "Report (draft) [1]").key("ctrl+s")).ok


async def test_element_targeted_allowed_unfocused_only_on_focus_free_backend():
    assert (await FocusGuard(_FreeD("Firefox"), "Scratch").type("hi", into="e1")).ok
    assert not (await FocusGuard(_D("Firefox"), "Scratch").type("hi", into="e1")).ok
    # keys always need real focus, even on a focus-free backend
    free = _FreeD("Firefox")
    r = await FocusGuard(free, "Scratch").key("ctrl+a")
    assert not r.ok and free.calls == []
    # untargeted typing needs focus too
    assert not (await FocusGuard(_FreeD("Firefox"), "Scratch").type("hi")).ok
