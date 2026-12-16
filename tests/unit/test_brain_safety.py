import pytest

from swoopr.brain.safety import SafetyPolicy, has_destructive_word, looks_like_card, luhn_ok
from swoopr.types import Element, Snapshot, Step


def snap(*els, focused=None):
    return Snapshot(id="s", app="a", window="w", elements=list(els), focused=focused)


P = SafetyPolicy()


@pytest.mark.parametrize(
    "text,hit",
    [
        ("Send", True),
        ("Delete forever", True),
        ("Sends", True),
        ("Pay now", True),
        ("Purchase", True),
        ("Submit form", True),
        ("Format disk", True),
        ("Shut down", True),
        ("Empty trash", True),
        ("Cancel", False),
        ("Backend", False),
        ("Resend later", False),
        ("Open file", False),
        ("", False),
        (None, False),
    ],
)
def test_destructive_words(text, hit):
    assert bool(has_destructive_word(text)) is hit


def test_luhn_and_card():
    assert luhn_ok("4242424242424242")
    assert looks_like_card("pay with 4242 4242 4242 4242 ok")
    assert not looks_like_card("order number 1234567890123456")  # fails Luhn
    assert not looks_like_card("call 555 1234")


def test_tiers():
    s = snap(
        Element("e1", "button", "Send"),
        Element("e2", "button", "Cancel"),
        Element("e3", "entry", "Password"),
        Element("e4", "terminal", "Shell"),
        Element("e5", "entry", "Subject"),
        focused="e1",
    )
    t = P.tier
    assert t(Step(id=1, do="launch", app="firefox"), s) == 0
    assert t(Step(id=1, do="click", target="e2"), s) == 0
    assert t(Step(id=1, do="type", target="e5", text="hello"), s) == 1
    assert t(Step(id=1, do="click", target="e1"), s) == 2
    assert "send" in P.last_reason
    assert t(Step(id=1, do="key", keys="Return"), s) == 2  # Enter on focused Send
    assert t(Step(id=1, do="key", keys="Tab"), s) == 1
    assert t(Step(id=1, do="click", target="e2", risk="high"), s) == 2  # planner can raise
    assert t(Step(id=1, do="click", target="e2", risk="medium"), s) == 1
    assert t(Step(id=1, do="type", target="e3", text="hunter2"), s) == 3
    assert t(Step(id=1, do="type", target="e4", text="ls"), s) == 2
    assert t(Step(id=1, do="type", target="e5", text="sudo rm -rf /"), s) == 2
    assert t(Step(id=1, do="type", target="e5", text="4242424242424242"), s) == 3
    assert t(Step(id=1, do="type", target="e5", text="please send me the report"), s) == 1
    assert t(Step(id=1, do="shortcut", keys="ctrl+q"), s) == 2
    assert t(Step(id=1, do="click", target="e2"), s, risky_p=0.9) == 2
    assert t(Step(id=1, do="scroll", text="delete everything"), s) == 2  # non-type step text


def test_planner_cannot_lower():
    s = snap(Element("e1", "button", "Delete"))
    assert P.tier(Step(id=1, do="click", target="e1", risk="low"), s) == 2
