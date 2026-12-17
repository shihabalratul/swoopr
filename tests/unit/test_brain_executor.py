import math

from test_brain_support import FakeDesk, FakeServer, el

from swoopr.brain.decision import LogprobDecider
from swoopr.brain.executor import REASON_DECLINED, REASON_REFUSED, Executor, rank_candidates
from swoopr.types import Cond, Step


def desk():
    d = FakeDesk(
        [
            el("e1", "button", "Save"),
            el("e2", "button", "Send"),
            el("e3", "entry", "Search", text="", actions=("click", "set_text")),
            el("e4", "entry", "Password"),
        ]
    )
    return d


async def test_direct_actions_use_no_snapshot_and_no_model():
    d = desk()
    ex = Executor(d, decider=None)
    for s in (
        Step(id=1, do="launch", app="firefox"),
        Step(id=2, do="open", uri="https://x.org"),
        Step(id=3, do="shortcut", keys="ctrl+l"),
    ):
        r = await ex.run_step(s)
        assert r.ok
    assert d.snap_n == 0
    assert [c[0] for c in d.calls] == ["launch", "open", "key"]


async def test_exact_target_acts_and_verifies():
    d = desk()
    d.on_click["e1"] = lambda dd: setattr(dd, "window", "Saved")
    ex = Executor(d, None, expect_wait_ms=200)
    r = await ex.run_step(Step(id=1, do="click", target="e1", expect=Cond(window="Saved")))
    assert r.ok and d.calls == [("click", "e1", "left", 1)]
    assert {"resolve", "act", "verify"} <= set(r.timings_ms)


async def test_expect_failure_returns_mismatch():
    d = desk()
    ex = Executor(d, None, expect_wait_ms=100)
    r = await ex.run_step(Step(id=7, do="click", target="e1", expect=Cond(window="Never")))
    assert not r.ok and r.mismatch.step_id == 7 and "expectation" in r.mismatch.reason


async def test_pre_failure_blocks_action():
    d = desk()
    r = await Executor(d, None).run_step(
        Step(id=1, do="click", target="e1", pre=Cond(window="Other"))
    )
    assert not r.ok and d.calls == [] and "precondition" in r.mismatch.reason


async def test_heal_locally_by_name_no_model_call():
    d = desk()
    ex = Executor(d, None)
    ex.known["eOLD"] = ("button", "Save")  # id changed since last seen, same role+name
    r = await ex.run_step(Step(id=1, do="click", target="eOLD"))
    assert r.ok and r.step.target == "e1" and d.calls[0][1] == "e1"


async def test_missing_target_uses_decider_over_ranked_candidates(tmp_path):
    srv = FakeServer()
    srv.logprob_fn = lambda b: {"A": math.log(0.9), "B": math.log(0.05)}
    d = desk()
    ex = Executor(d, LogprobDecider(srv.llm(tmp_path)))
    ex.known["eOLD"] = ("button", "Sav")  # fuzzy: "Sav" ~ "Save" (not exact)
    r = await ex.run_step(Step(id=1, do="click", target="eOLD"))
    assert r.ok and r.step.target == "e1"  # top-ranked candidate is option A
    prompt = srv.requests[-1]["messages"][-2]["content"]
    assert 'A) button "Save"' in prompt


async def test_missing_target_decider_abstains_gives_mismatch(tmp_path):
    srv = FakeServer()
    srv.logprob_fn = lambda b: {"0": math.log(0.9), "A": math.log(0.05)}
    d = desk()
    ex = Executor(d, LogprobDecider(srv.llm(tmp_path)))
    ex.known["eOLD"] = ("button", "Save")
    d.elements = [e for e in d.elements if e.id != "e1"]
    r = await ex.run_step(Step(id=3, do="click", target="eOLD"))
    assert not r.ok and r.mismatch.step_id == 3 and "not found" in r.mismatch.reason
    assert d.calls == []


async def test_missing_target_no_candidates_no_decider():
    d = FakeDesk([])
    r = await Executor(d, None).run_step(Step(id=1, do="click", target="eX"))
    assert not r.ok and "not found" in r.detail


async def test_high_risk_requires_confirm_and_decline_blocks():
    d = desk()
    asked = []

    async def deny(msg):
        asked.append(msg)
        return False

    r = await Executor(d, None, confirm=deny).run_step(Step(id=1, do="click", target="e2"))
    assert not r.ok and r.detail.startswith(REASON_DECLINED) and d.calls == []
    assert "Send" in asked[0]


async def test_confirm_accepts_sync_callback_and_proceeds():
    d = desk()
    r = await Executor(d, None, confirm=lambda m: True).run_step(
        Step(id=1, do="click", target="e2")
    )
    assert r.ok and d.calls


async def test_no_confirm_callback_means_deny():
    d = desk()
    r = await Executor(d, None).run_step(Step(id=1, do="click", target="e2"))
    assert not r.ok and d.calls == []


async def test_password_typing_refused_even_with_confirm():
    d = desk()
    r = await Executor(d, None, confirm=lambda m: True).run_step(
        Step(id=1, do="type", target="e4", text="hunter2")
    )
    assert not r.ok and r.detail.startswith(REASON_REFUSED) and d.calls == []


async def test_low_confidence_decider_on_edit_asks_confirm(tmp_path):
    srv = FakeServer()
    srv.logprob_fn = lambda b: {"A": math.log(0.5), "B": math.log(0.5)}
    d = desk()
    asked = []
    ex = Executor(d, LogprobDecider(srv.llm(tmp_path)), confirm=lambda m: asked.append(m) or True)
    ex.known["eOLD"] = ("entry", "Searc")
    r = await ex.run_step(Step(id=1, do="type", target="eOLD", text="abc"))
    assert r.ok and asked  # tier 1 + confidence 0.5 < 0.6 -> confirm


async def test_type_set_value_scroll_and_passthrough():
    d = desk()
    ex = Executor(d, None)
    assert (await ex.run_step(Step(id=1, do="type", text="hi", target="e3"))).ok
    assert (await ex.run_step(Step(id=2, do="set_value", target="e3", text="v"))).ok
    assert (await ex.run_step(Step(id=3, do="scroll", text="-3"))).ok
    assert (await ex.run_step(Step(id=4, do="say", text="hello"))).ok
    assert [c[0] for c in d.calls] == ["type", "set_value", "scroll"]
    assert d.calls[2] == ("scroll", None, -3)


async def test_click_without_target_is_mismatch():
    r = await Executor(desk(), None).run_step(Step(id=1, do="click"))
    assert not r.ok


async def test_action_failure_reported():
    d = desk()
    d.elements.append(el("eX", "button", "Ghost"))
    orig = d.click

    async def bad(*a, **k):
        res = await orig(*a, **k)
        res.ok = False
        res.detail = "x11 error"
        return res

    d.click = bad
    r = await Executor(d, None).run_step(Step(id=1, do="click", target="eX"))
    assert not r.ok and "x11 error" in r.detail


def test_rank_candidates_fuzzy():
    s = FakeDesk(
        [el("a", "button", "Save As"), el("b", "button", "Cancel"), el("c", "entry", "Save")]
    ).elements
    from swoopr.types import Snapshot

    snap = Snapshot(id="s", app="a", window="w", elements=s)
    top = rank_candidates(snap, "button", "Save")
    assert top[0][1].id in {"a", "c"} and top[0][0] > top[-1][0]
    assert [e.id for _, e in top][-1] == "b"


async def test_untargeted_type_uses_focused_or_single_field():
    d = FakeDesk([el("b", "button", "Go"), el("f", "entry", "Name", text="")])
    r = await Executor(d, None, expect_wait_ms=50).run_step(Step(id=1, do="type", text="hi"))
    assert r.ok and d.calls[-1][0] == "type" and "f" in d.calls[-1]


async def test_untargeted_type_refuses_when_ambiguous():
    d = desk()  # two entries, none focused
    r = await Executor(d, None, expect_wait_ms=50).run_step(Step(id=1, do="type", text="hi"))
    assert not r.ok and not any(c[0] == "type" for c in d.calls)


async def test_type_after_a_click_goes_to_the_focused_widget_even_if_the_tree_hides_it():
    """Browser address bars often don't report focus: after a click, type where the focus is."""
    from test_brain_support import FakeDesk, el

    from swoopr.brain.executor import Executor
    from swoopr.types import Step

    d = FakeDesk([el("e1", "entry", "Search"), el("e2", "entry", "Address"),
                  el("e3", "button", "Go")])
    ex = Executor(d, None)
    r = await ex.run_step(Step(id=1, do="type", text="github.com"))
    assert not r.ok  # nothing clicked yet and two fields: ambiguous, refuse
    assert (await ex.run_step(Step(id=2, do="click", target="e2"))).ok
    r = await ex.run_step(Step(id=3, do="type", text="github.com"))
    assert r.ok and any(c[0] == "type" and c[1] == "github.com" for c in d.calls)


async def test_tree_click_without_native_action_needs_pixels_on_wayland():
    """A heading/text click would fall back to the pointer at window-relative bounds and land
    in another window: refuse it so the agent clicks by pixel from the screen."""
    from swoopr.brain.executor import REASON_NEEDS_PIXELS
    from swoopr.types import Element, Rect

    heading = Element(id="h1", role="heading", name="Mathematical Analysis 1",
                      bounds=Rect(10, 10, 100, 20))
    button = Element(id="b1", role="button", name="Open", actions=("click",),
                     bounds=Rect(10, 40, 50, 20))
    d = FakeDesk([heading, button])
    d.BOUNDS_ARE_SCREEN = False
    ex = Executor(d, None)
    r = await ex.run_step(Step(id=1, do="click", target="h1"))
    assert not r.ok and r.detail.startswith(REASON_NEEDS_PIXELS)
    assert d.calls == [] or all(c[0] != "click" for c in d.calls)
    r = await ex.run_step(Step(id=2, do="click", target="b1"))
    assert r.ok  # a native action is safe


async def test_launch_of_an_open_app_switches_to_its_window():
    focused = []

    class D(FakeDesk):
        async def windows(self):
            return [{"title": "StudyWise", "app_id": "studywise"}]

        async def launch(self, app, **kw):
            raise AssertionError("must not start a second copy")

    ex = Executor(D([]), None)

    async def focus(name):
        focused.append(name)
        return True, "focused"

    ex.focus_fn = focus
    r = await ex.run_step(Step(id=1, do="launch", app="StudyWise"))
    assert r.ok and focused == ["StudyWise"]
