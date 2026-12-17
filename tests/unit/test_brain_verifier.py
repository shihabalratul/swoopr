from test_brain_support import FakeDesk, el

from swoopr.brain.verifier import Verifier, evaluate, find_matching
from swoopr.types import Cond, Element, Snapshot, Step


def snap(**kw):
    els = kw.pop(
        "elements",
        [
            Element("e1", "entry", "Search", text="invoice 2024", actions=("click",)),
            Element("e2", "list-item", "report.pdf"),
            Element("e3", "button", "Send"),
        ],
    )
    return Snapshot(
        id="s",
        app="a",
        window=kw.pop("window", "Files - Downloads"),
        elements=els,
        focused=kw.pop("focused", "e1"),
    )


def test_each_cond_field_pass_and_fail():
    s = snap()
    assert evaluate(Cond(window="^files"), s) == []
    assert evaluate(Cond(window="Settings"), s)
    assert evaluate(Cond(focus="e1"), s) == [] and evaluate(Cond(focus="e2"), s)
    assert evaluate(Cond(exists='item ~ "report"'), s) == []  # role suffix match
    assert evaluate(Cond(exists="e3"), s) == [] and evaluate(Cond(exists="e99"), s)
    assert evaluate(Cond(exists='button ~ "nothing"'), s)
    assert evaluate(Cond(absent='button ~ "nothing"'), s) == []
    assert evaluate(Cond(absent='button ~ "send"'), s)
    assert evaluate(Cond(value={"e1": "INVOICE"}), s) == []
    assert evaluate(Cond(value={"e1": "receipt"}), s) and evaluate(Cond(value={"e9": "x"}), s)
    assert evaluate(Cond(window="[unclosed"), snap(window="a [unclosed b")) == []  # bad regex ok


def test_changed():
    a, b = snap(), snap(window="Other")
    assert evaluate(Cond(changed=True), b, a) == []
    assert evaluate(Cond(changed=True), a, a)
    assert evaluate(Cond(changed=False), a, a) == []


def test_all_fields_must_hold():
    assert len(evaluate(Cond(window="nope", focus="e2", exists="e99"), snap())) == 3


def test_find_matching_bare_text():
    assert [e.id for e in find_matching("report", snap())] == ["e2"]


def test_check_pre():
    v = Verifier()
    assert v.check_pre(Step(id=1, do="click"), snap()) is None
    mm = v.check_pre(Step(id=2, do="click", pre=Cond(exists="e99")), snap())
    assert mm.step_id == 2 and "precondition" in mm.reason


async def test_check_expect_polls_until_true():
    desk = FakeDesk([el("e1", "button", "Go")], window="Before")
    v = Verifier(poll_ms=10)
    calls = {"n": 0}
    orig = desk.snapshot

    async def snapshot(*a, **k):
        calls["n"] += 1
        if calls["n"] == 3:
            desk.window = "After"
        return await orig(*a, **k)

    desk.snapshot = snapshot
    mm, last = await v.check_expect(
        Step(id=1, do="click", expect=Cond(window="After")), desk, wait_ms=1000, first=await orig()
    )
    assert mm is None and last.window == "After" and calls["n"] >= 3


async def test_check_expect_times_out_with_mismatch():
    desk = FakeDesk([], window="Before")
    mm, last = await Verifier(poll_ms=10).check_expect(
        Step(id=4, do="click", expect=Cond(window="After")), desk, wait_ms=80
    )
    assert mm.step_id == 4 and "expectation failed" in mm.reason and "Before" in mm.observed


async def test_check_expect_none_is_free():
    desk = FakeDesk([])
    mm, _ = await Verifier().check_expect(Step(id=1, do="click"), desk)
    assert mm is None and desk.snap_n == 0


def test_bare_role_word_and_value_on_acted_element():
    s = Snapshot(id="s", app="a", window="W", elements=[
        Element(id="e1", role="entry", text="hello swoopr"),
        Element(id="e2", role="entry", text=""),
        Element(id="e3", role="label", name="clicked"),
    ])
    assert evaluate(Cond(exists="label"), s) == []
    assert evaluate(Cond(exists="slider"), s)
    assert evaluate(Cond(value={"e2": "hello"}), s)  # wrong field, no acted info -> fails
    assert evaluate(Cond(value={"e2": "hello"}), s, acted="e1") == []
    assert evaluate(Cond(value={"e2": "bye"}), s, acted="e1")


def test_value_text_newly_appeared_in_changed_element():
    before = Snapshot(id="b", app="a", window="W", elements=[
        Element(id="e1", role="label", name="idle"), Element(id="e2", role="entry", text="")])
    after = Snapshot(id="c", app="a", window="W", elements=[
        Element(id="e1", role="label", name="clicked"), Element(id="e2", role="entry", text="")])
    assert evaluate(Cond(value={"e1": "clicked"}), after) == []  # label content = name
    assert evaluate(Cond(value={"e2": "clicked"}), after, before) == []  # appeared in e1
    assert evaluate(Cond(value={"e2": "clicked"}), after, after)  # nothing changed -> fails


def test_redrawn_ids_do_not_fail_value_checks():
    before = snap()
    after = snap(elements=[Element("e9", "button", "CPU 12% (sorted)"),
                           Element("e8", "list-item", "report.pdf")])
    # the header got a new id after re-sorting: its text is still there -> holds
    assert evaluate(Cond(value={"e3": "cpu"}), after, before) == []
    # text gone too, but the screen changed: inconclusive, not a failure
    assert evaluate(Cond(value={"e3": "zzz"}), after, before) == []
    # nothing changed and the element is gone: a real failure
    assert evaluate(Cond(value={"e7": "zzz"}), before, before)


def test_focus_check_skipped_when_app_reports_no_focus():
    assert evaluate(Cond(focus="e2"), snap(focused=None)) == []
