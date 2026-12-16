from swoopr.desktop.guard import FocusGuard
from swoopr.types import ActionResult, Snapshot


class _D:
    def __init__(self, title):
        self.title, self.typed = title, []

    async def snapshot(self, scope="focused_window", *, max_nodes=400, window=None):
        return Snapshot(id="s", app="app", window=self.title)

    async def type(self, text, **k):
        self.typed.append(text)
        return ActionResult(ok=True)


async def test_refuses_when_other_window_focused():
    d = _D("Mozilla Firefox")
    r = await FocusGuard(d, "Swoopr Scratch").type("hello")
    assert not r.ok and "focus guard" in r.detail and d.typed == []


async def test_allows_target_window():
    d = _D("Swoopr Scratch abc")
    r = await FocusGuard(d, "Swoopr Scratch").type("hello")
    assert r.ok and d.typed == ["hello"]
