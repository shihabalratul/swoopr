"""ONE optional live test (costs a fraction of a cent). Run: pytest -m live_llm -k brain_live."""

import time

import pytest

from swoopr.brain.decision import label_options, pick_decider
from swoopr.brain.llm import LLM
from swoopr.brain.planner import Planner
from swoopr.config import ModelConfig, load_env
from swoopr.types import Done, Element, Snapshot, Step

pytestmark = pytest.mark.live_llm


async def test_brain_live_planner_and_decider(tmp_path):
    load_env()
    pm, em = ModelConfig.from_env("planner"), ModelConfig.from_env("executor")
    if not (pm.api_key and pm.model and em.model):
        pytest.skip("no live model configured")
    planner_llm, exec_llm = LLM(pm, cache_dir=tmp_path), LLM(em, cache_dir=tmp_path)
    snap = Snapshot(
        id="s", app="org.gnome.TextEditor", window="Untitled",
        elements=[Element("e1", "entry", "Search", actions=("click",)),
                  Element("e2", "button", "Save", actions=("click",))],
    )
    t0 = time.perf_counter()
    first_ms = None
    items = []
    async for it in Planner(planner_llm, max_tokens=200).plan("click the Save button", snap):
        first_ms = first_ms or (time.perf_counter() - t0) * 1000
        items.append(it)
    total_ms = (time.perf_counter() - t0) * 1000
    assert any(isinstance(i, Step) for i in items) or any(isinstance(i, Done) for i in items)

    t1 = time.perf_counter()
    dec = await pick_decider(exec_llm)
    t2 = time.perf_counter()
    ch = await dec.choose("e1 entry Search\ne2 button Save", "Which element saves the file?",
                          label_options(['entry "Search"', 'button "Save"']))
    t3 = time.perf_counter()
    assert ch.option is not None
    print(
        f"LIVE planner first_step={first_ms:.0f}ms total={total_ms:.0f}ms "
        f"usage={planner_llm.ledger.summary()} | decider={type(dec).__name__} "
        f"probe={(t2 - t1) * 1000:.0f}ms choose={(t3 - t2) * 1000:.0f}ms "
        f"conf={ch.confidence} usage={exec_llm.ledger.summary()}"
    )
    await planner_llm.aclose()
    await exec_llm.aclose()
