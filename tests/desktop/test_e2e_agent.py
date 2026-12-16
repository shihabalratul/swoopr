"""End-to-end: real planner + executor models drive the scratch window (costs ~$0.001)."""

import os
import time

import pytest

from swoopr.agent import from_env
from swoopr.config import load_env
from swoopr.desktop.atspi import AtspiDesktop

from conftest import wait_for_window

pytestmark = [pytest.mark.desktop, pytest.mark.live_llm]


async def test_agent_types_and_clicks(scratch):
    load_env()
    if not os.environ.get("SWOOPR_PLANNER_MODEL"):
        pytest.skip("no model configured")
    d = AtspiDesktop()
    await d.start()
    try:
        await wait_for_window(d, scratch)
        events = []
        agent = from_env(d, on_event=events.append)
        t0 = time.perf_counter()
        res = await agent.run(
            f'In the window "{scratch}", type "hello swoopr" into the text entry, '
            'then click the "Click me" button.'
        )
        dt = (time.perf_counter() - t0) * 1000
        snap = await d.snapshot()
        texts = " | ".join(f"{e.role}:{e.name}:{e.text}" for e in snap.elements)
        print(f"\nRESULT ok={res.ok} route={res.route} replans={res.replans} {dt:.0f}ms")
        print("timings", {k: round(v) for k, v in res.timings_ms.items()})
        print("usage", res.usage)
        print("error", res.error)
        for ev in events:
            print("  ev", str(ev)[:160])
        print("final tree:", texts[:800])
        assert res.ok, res.error
        assert "hello swoopr" in texts and "clicked" in texts
    finally:
        await d.close()
