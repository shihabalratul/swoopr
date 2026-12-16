import struct

import pytest

from swoopr.desktop import uinput_pointer as up


def test_kernel_struct_sizes_match_ioctl_numbers():
    assert up._EVENT.size == 24  # struct input_event on 64-bit
    assert struct.calcsize("4H80sI") == (up.UI_DEV_SETUP >> 16) & 0x3FFF == 92
    assert struct.calcsize("Hxx6i") == (up.UI_ABS_SETUP >> 16) & 0x3FFF == 28


def test_missing_device_is_a_clear_error(tmp_path):
    with pytest.raises(up.PointerError, match="input permission"):
        up.UinputPointer(1920, 1080, path=str(tmp_path / "nope"))
    with pytest.raises(up.PointerError):
        up.UinputPointer(0, 0)


def test_actions_emit_absolute_events(monkeypatch):
    p = object.__new__(up.UinputPointer)
    p.width, p.height = 100, 50
    import threading

    p._lock = threading.Lock()
    sent = []
    p._emit = lambda *ev: sent.append(ev)
    monkeypatch.setattr(up.time, "sleep", lambda s: None)
    assert p.click(500, -3) == (99, 0)  # clamped to the screen
    assert sent[0] == ((up.EV_ABS, up.ABS_X, 99), (up.EV_ABS, up.ABS_Y, 0))
    assert sent[1] == ((up.EV_KEY, up.BTN["left"], 1),) and sent[2][0][2] == 0
    sent.clear()
    p.drag((0, 0), (90, 40), steps=3)
    moves = [e for e in sent if e[0][0] == up.EV_ABS]
    assert moves[-1] == ((up.EV_ABS, up.ABS_X, 90), (up.EV_ABS, up.ABS_Y, 40))
    p.fd = -1
