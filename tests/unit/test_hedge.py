import asyncio

import pytest

from swoopr.brain.llm import HedgedLLM, Ledger


class Fake:
    def __init__(self, delay, text="ab", fail=False):
        self.delay, self.text, self.fail = delay, text, fail
        self.ledger, self.model, self.calls = Ledger(), "fake", 0

    async def stream(self, messages, max_tokens=10, **kw):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("down")
        for c in self.text:
            yield c

    async def complete(self, messages, max_tokens=10, **kw):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("down")
        return self.text


async def collect(h):
    return "".join([p async for p in h.stream([], 5)])


@pytest.mark.asyncio
async def test_fast_primary_never_asks_backup():
    p, b = Fake(0.01, "pp"), Fake(0.01, "bb")
    h = HedgedLLM(p, b, after_s=0.2)
    assert await collect(h) == "pp" and b.calls == 0 and h.won == "primary"


@pytest.mark.asyncio
async def test_slow_primary_backup_wins():
    p, b = Fake(1.0, "pp"), Fake(0.01, "bb")
    h = HedgedLLM(p, b, after_s=0.05)
    assert await collect(h) == "bb" and h.won == "backup"


@pytest.mark.asyncio
async def test_failed_primary_falls_back():
    p, b = Fake(0.01, fail=True), Fake(0.01, "bb")
    h = HedgedLLM(p, b, after_s=0.05)
    assert await collect(h) == "bb"
    assert await HedgedLLM(Fake(0.01, fail=True), Fake(0.01, "cc"), 0.05).complete([]) == "cc"


@pytest.mark.asyncio
async def test_complete_slow_primary():
    h = HedgedLLM(Fake(1.0, "pp"), Fake(0.01, "bb"), after_s=0.05)
    assert await h.complete([]) == "bb"
    assert h.ledger is not None  # attributes of the primary pass through


@pytest.mark.asyncio
async def test_guard_accepts_unknown_focus_only_when_allowed():
    from swoopr.desktop.guard import FocusGuard

    class D:
        focused = None

        async def windows(self):
            return [{"title": "Other", "focused": self.focused == "Other"}]

        async def type(self, text):
            from swoopr.types import ActionResult
            return ActionResult(True, "typed")

    d = D()
    g = FocusGuard(d, "Chrome")
    assert not (await g.type("x")).ok  # nothing focused, not allowed
    g.allow_unknown = True
    assert (await g.type("x")).ok
    d.focused = "Other"  # another window in front: always refused
    assert not (await g.type("x")).ok
