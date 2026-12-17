"""Swoopr's own absolute pointer on /dev/uinput (no dependencies; Linux only).

Why: pixel actions in vision mode must be fast and invisible. computer-use-linux glides the
pointer and, when it has not taken a screenshot itself, takes one (a flashing portal screenshot)
just to learn the screen size. Swoopr already knows the size from its silent screen-cast stream,
so it drives a direct (absolute) pointer itself: the pointer jumps instead of gliding.

The device declares INPUT_PROP_DIRECT + ABS_X/ABS_Y sized to the screen, like computer-use-linux,
so libinput maps axis units 1:1 to screen pixels. Single monitor (the screen-cast stream's size).
Needs write access to /dev/uinput (Swoopr setup's "input" permission).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import struct
import threading
import time

# ioctls (linux/uinput.h)
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_DEV_SETUP = 0x405C5503
UI_ABS_SETUP = 0x401C5504
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_RELBIT = 0x40045566
UI_SET_ABSBIT = 0x40045567
UI_SET_PROPBIT = 0x4004556E
# event types / codes (linux/input-event-codes.h)
EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
SYN_REPORT = 0
ABS_X, ABS_Y = 0, 1
REL_HWHEEL, REL_WHEEL = 6, 8
BTN = {"left": 0x110, "right": 0x111, "middle": 0x112, "back": 0x113, "forward": 0x114}
INPUT_PROP_DIRECT = 1
BUS_VIRTUAL = 0x06

_EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit: timeval + type, code, value


class PointerError(RuntimeError):
    pass


class UinputPointer:
    """Absolute pointer covering a ``width`` x ``height`` screen."""

    def __init__(self, width: int, height: int, *, path: str = "/dev/uinput",
                 settle_s: float = 0.35) -> None:
        if width <= 0 or height <= 0:
            raise PointerError("unknown screen size")
        self.width, self.height = width, height
        self._lock = threading.Lock()
        try:
            self.fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as e:
            raise PointerError(
                f"cannot open {path}: {e.strerror} (enable Swoopr's input permission)"
            ) from e
        try:
            for ev in (EV_KEY, EV_ABS, EV_REL, EV_SYN):
                fcntl.ioctl(self.fd, UI_SET_EVBIT, ev)
            for code in BTN.values():
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, code)
            for code in (REL_WHEEL, REL_HWHEEL):
                fcntl.ioctl(self.fd, UI_SET_RELBIT, code)
            fcntl.ioctl(self.fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT)
            for code, mx in ((ABS_X, width - 1), (ABS_Y, height - 1)):
                fcntl.ioctl(self.fd, UI_SET_ABSBIT, code)
                # struct uinput_abs_setup: __u16 code + input_absinfo{value,min,max,fuzz,flat,res}
                fcntl.ioctl(self.fd, UI_ABS_SETUP, struct.pack("Hxx6i", code, 0, 0, mx, 0, 0, 1))
            name = b"swoopr absolute pointer"
            # struct uinput_setup: input_id{bus,vendor,product,version} + name[80] + u32 ff
            fcntl.ioctl(self.fd, UI_DEV_SETUP,
                        struct.pack("4H80sI", BUS_VIRTUAL, 0x5357, 0x0001, 1, name, 0))
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError as e:
            os.close(self.fd)
            raise PointerError(f"uinput setup failed: {e}") from e
        time.sleep(settle_s)  # let udev/libinput pick the new device up (once per session)

    # ------------------------------------------------------------------ low level
    def _emit(self, *events: tuple[int, int, int]) -> None:
        buf = b"".join(_EVENT.pack(0, 0, t, c, v) for t, c, v in events)
        buf += _EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0)
        os.write(self.fd, buf)

    def _clamp(self, x: int, y: int) -> tuple[int, int]:
        return min(max(int(x), 0), self.width - 1), min(max(int(y), 0), self.height - 1)

    # ------------------------------------------------------------------ actions
    def move(self, x: int, y: int) -> tuple[int, int]:
        x, y = self._clamp(x, y)
        self._pos = (x, y)
        self._emit((EV_ABS, ABS_X, x), (EV_ABS, ABS_Y, y))
        return x, y

    def click(self, x: int, y: int, button: str = "left", count: int = 1) -> tuple[int, int]:
        code = BTN[button]
        with self._lock:
            at = self.move(x, y)
            time.sleep(0.015)
            for i in range(max(1, count)):
                self._emit((EV_KEY, code, 1))
                time.sleep(0.02)
                self._emit((EV_KEY, code, 0))
                if i + 1 < count:
                    time.sleep(0.04)
            return at

    def drag(self, start: tuple[int, int], end: tuple[int, int], *, steps: int = 10,
             step_s: float = 0.012, button: str = "left") -> None:
        code = BTN[button]
        with self._lock:
            sx, sy = self.move(*start)
            time.sleep(0.02)
            self._emit((EV_KEY, code, 1))
            time.sleep(0.03)
            ex, ey = self._clamp(*end)
            for i in range(1, steps + 1):
                self.move(sx + (ex - sx) * i // steps, sy + (ey - sy) * i // steps)
                time.sleep(step_s)
            self._emit((EV_KEY, code, 0))

    # -- primitives: every pointer action a person can do is built from these ------------
    def button(self, name: str, down: bool) -> None:
        """Press (down=True) or release one button: left/right/middle/back/forward."""
        with self._lock:
            self._emit((EV_KEY, BTN[name], 1 if down else 0))

    def glide(self, x: int, y: int, duration_s: float = 0.25, steps: int = 20) -> tuple[int, int]:
        """Move smoothly (a visible human-speed motion; hover menus follow the path)."""
        with self._lock:
            cx, cy = getattr(self, "_pos", (x, y))
            ex, ey = self._clamp(x, y)
            n = max(1, steps)
            for i in range(1, n + 1):
                self.move(cx + (ex - cx) * i // n, cy + (ey - cy) * i // n)
                time.sleep(duration_s / n)
            return ex, ey

    def hscroll(self, x: int, y: int, dx: int) -> None:
        """Positive ``dx`` scrolls right (wheel tilt notches)."""
        with self._lock:
            self.move(x, y)
            time.sleep(0.015)
            for _ in range(abs(dx)):
                self._emit((EV_REL, REL_HWHEEL, 1 if dx > 0 else -1))
                time.sleep(0.01)

    def scroll(self, x: int, y: int, dy: int) -> None:
        """Positive ``dy`` scrolls down (wheel clicks)."""
        with self._lock:
            self.move(x, y)
            time.sleep(0.015)
            for _ in range(abs(dy)):
                self._emit((EV_REL, REL_WHEEL, -1 if dy > 0 else 1))
                time.sleep(0.01)

    def close(self) -> None:
        fd, self.fd = getattr(self, "fd", -1), -1
        if fd >= 0:
            try:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
            finally:
                os.close(fd)

    def __del__(self) -> None:  # best effort
        with contextlib.suppress(Exception):
            self.close()
