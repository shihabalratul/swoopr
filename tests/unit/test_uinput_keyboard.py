import pytest

from swoopr.desktop import uinput_keyboard as uk


def test_us_layout_mapping():
    assert uk.CHARS["a"] == (30, False) and uk.CHARS["A"] == (30, True)
    assert uk.CHARS["!"] == (2, True) and uk.CHARS[" "] == (57, False)
    assert uk.CHARS["?"] == (53, True) and uk.CHARS["\n"] == (28, False)


def test_combos():
    assert uk.combo_codes("ctrl+l") == [uk.CTRL, 38]
    assert uk.combo_codes("Return") == [28]
    assert uk.combo_codes("ctrl+shift+t") == [uk.CTRL, uk.SHIFT, 20]
    with pytest.raises(uk.KeyboardError):
        uk.combo_codes("hyper+q")


def test_type_text_events_and_unmappable(monkeypatch):
    import threading

    kb = object.__new__(uk.UinputKeyboard)
    kb._lock = threading.Lock()
    sent = []
    kb._key = lambda c, v: sent.append((c, v))
    monkeypatch.setattr(uk.time, "sleep", lambda s: None)
    kb.type_text("Hi")
    assert sent == [(uk.SHIFT, 1), (35, 1), (35, 0), (uk.SHIFT, 0), (23, 1), (23, 0)]
    with pytest.raises(uk.KeyboardError):
        kb.type_text("হাই")
    kb.fd = -1
