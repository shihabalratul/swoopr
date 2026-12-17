"""Swoopr's own virtual keyboard on /dev/uinput (no dependencies; works on any desktop/compositor).

computer-use-linux types on GNOME Wayland only through its GNOME Shell extension; without it typing
fails. A uinput keyboard is a real input device to the compositor, so text and shortcuts land in
the focused window everywhere. Keys are *positions*, so text is mapped with a US layout: only use
it when the active layout is US (``layout_ok``); other characters/layouts fall back to the caller.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import struct
import threading
import time

from swoopr.desktop.uinput_pointer import (
    _EVENT,
    BUS_VIRTUAL,
    EV_KEY,
    EV_SYN,
    SYN_REPORT,
    UI_DEV_CREATE,
    UI_DEV_DESTROY,
    UI_DEV_SETUP,
    UI_SET_EVBIT,
    UI_SET_KEYBIT,
)

SHIFT, CTRL, ALT, META = 42, 29, 56, 125
_ROWS = {
    "1234567890-=": 2, "qwertyuiop[]": 16, "asdfghjkl;'`": 30, "zxcvbnm,./": 44,
}
_SHIFTED = {"!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
            "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", ":": ";", '"': "'",
            "~": "`", "|": "\\", "<": ",", ">": ".", "?": "/"}
CHARS: dict[str, tuple[int, bool]] = {}
for row, start in _ROWS.items():
    for i, ch in enumerate(row):
        CHARS[ch] = (start + i, False)
        if ch.isalpha():
            CHARS[ch.upper()] = (start + i, True)
CHARS["\\"] = (43, False)
CHARS[" "] = (57, False)
CHARS["\n"] = (28, False)
CHARS["\t"] = (15, False)
for s, base in _SHIFTED.items():
    CHARS[s] = (CHARS[base][0], True)

NAMED = {
    "return": 28, "enter": 28, "esc": 1, "escape": 1, "tab": 15, "space": 57,
    "backspace": 14, "delete": 111, "del": 111, "insert": 110, "home": 102, "end": 107,
    "pageup": 104, "page_up": 104, "pagedown": 109, "page_down": 109,
    "up": 103, "down": 108, "left": 105, "right": 106,
    "ctrl": CTRL, "control": CTRL, "shift": SHIFT, "alt": ALT, "super": META, "meta": META,
    "win": META, "cmd": META,
    **{f"f{i}": 58 + i for i in range(1, 11)}, "f11": 87, "f12": 88,
}
ALL_KEYS = sorted({c for c, _ in CHARS.values()} | set(NAMED.values()))


class KeyboardError(RuntimeError):
    pass


def layout_ok() -> bool:
    """True when the active GNOME/xkb layout is US (or cannot be read: assume US)."""
    import shutil
    import subprocess

    cmd = ["gsettings", "get", "org.gnome.desktop.input-sources", "mru-sources"]
    if not shutil.which("gsettings") and shutil.which("distrobox-host-exec"):
        cmd = ["distrobox-host-exec", *cmd]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:  # noqa: BLE001
        return True
    if not out or out in ("@a(ss) []", "[]"):
        return True
    return out.startswith("[('xkb', 'us')")


def combo_codes(combo: str) -> list[int]:
    """'ctrl+shift+t' / 'Return' / 'a' -> keycodes (modifiers first)."""
    codes = []
    for part in combo.replace(" ", "").split("+"):
        p = part.lower()
        if p in NAMED:
            codes.append(NAMED[p])
        elif len(part) == 1 and part.lower() in CHARS:
            codes.append(CHARS[part.lower()][0])
        else:
            raise KeyboardError(f"unknown key {part!r}")
    return codes


class UinputKeyboard:
    def __init__(self, *, path: str = "/dev/uinput", settle_s: float = 0.35) -> None:
        self._lock = threading.Lock()
        try:
            self.fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as e:
            raise KeyboardError(f"cannot open {path}: {e.strerror}") from e
        try:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_SYN)
            for code in ALL_KEYS:
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
            fcntl.ioctl(self.fd, UI_DEV_SETUP,
                        struct.pack("4H80sI", BUS_VIRTUAL, 0x5357, 0x0002, 1,
                                    b"swoopr keyboard", 0))
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError as e:
            os.close(self.fd)
            raise KeyboardError(f"uinput setup failed: {e}") from e
        time.sleep(settle_s)

    def _key(self, code: int, value: int) -> None:
        os.write(self.fd, _EVENT.pack(0, 0, EV_KEY, code, value)
                 + _EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0))

    def type_text(self, text: str, *, gap_s: float = 0.004) -> None:
        """``gap_s`` between characters: 0.004 = fast, ~0.08 = a person typing."""
        missing = sorted({c for c in text if c not in CHARS})
        if missing:
            raise KeyboardError(f"cannot type {''.join(missing)!r} with the US layout")
        with self._lock:
            for ch in text:
                code, shift = CHARS[ch]
                if shift:
                    self._key(SHIFT, 1)
                self._key(code, 1)
                self._key(code, 0)
                if shift:
                    self._key(SHIFT, 0)
                time.sleep(gap_s)

    def key_down(self, combo: str) -> None:
        with self._lock:
            for c in combo_codes(combo):
                self._key(c, 1)
                time.sleep(0.008)

    def key_up(self, combo: str) -> None:
        with self._lock:
            for c in reversed(combo_codes(combo)):
                self._key(c, 0)

    def hold(self, combo: str, seconds: float) -> None:
        """Hold keys down (the desktop's own key repeat kicks in, e.g. Backspace, arrows)."""
        self.key_down(combo)
        try:
            time.sleep(max(0.0, min(seconds, 10.0)))
        finally:
            self.key_up(combo)

    def press(self, combo: str) -> None:
        codes = combo_codes(combo)
        with self._lock:
            for c in codes:
                self._key(c, 1)
                time.sleep(0.008)
            for c in reversed(codes):
                self._key(c, 0)

    def close(self) -> None:
        fd, self.fd = getattr(self, "fd", -1), -1
        if fd >= 0:
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
            finally:
                os.close(fd)

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()
