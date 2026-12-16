"""What the overlay shows, as plain data + timing (no GTK/cairo: unit-testable, shared by the
overlay app and its client).

Visual language = Horizon (docs/design/README.md): Ink surfaces, Stone text, one Signal accent.
Marks draw on in 220 ms (ease-out), hold, then fade in 300 ms. Height of the lip = attention.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

# Horizon palette (r, g, b) in 0..1
INK = (0x0D / 255, 0x10 / 255, 0x14 / 255)
SLATE = (0x1D / 255, 0x23 / 255, 0x29 / 255)
STONE = (0xE7 / 255, 0xE8 / 255, 0xE3 / 255)
SIGNAL = (0xC6 / 255, 0xF3 / 255, 0x6B / 255)
MUTED = (0x9C / 255, 0xA3 / 255, 0xA9 / 255)
UI_FONT = "Space Grotesk"  # bundled later; fontconfig falls back to Sans
MONO_FONT = "JetBrains Mono"

DRAW_ON_S = 0.22
FADE_S = 0.30
DEFAULT_TTL_S = 4.0
MAX_MARKS = 4
KINDS = frozenset({"circle", "box", "arrow", "underline", "label"})

# lip states: (width, height, corner radius) in px; "height means attention"
LIP = {
    "hidden": (0, 0, 0),
    "idle": (64, 7, 6),
    "listen": (280, 54, 14),
    "work": (64, 7, 6),
    "speak": (120, 26, 12),
    "confirm": (300, 96, 14),
}
LIP_ANIM_S = 0.22
WORK_SWEEP_S = 2.4


def ease_out(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return 1 - (1 - t) ** 3


@dataclass
class Mark:
    kind: str
    x: float
    y: float
    w: float = 0.0
    h: float = 0.0
    x2: float | None = None
    y2: float | None = None
    text: str | None = None
    ttl: float = DEFAULT_TTL_S
    born: float = field(default_factory=time.monotonic)
    id: int = 0

    @classmethod
    def from_json(cls, d: dict[str, Any], now: float | None = None) -> Mark:
        kind = str(d.get("kind", "circle"))
        if kind not in KINDS:
            raise ValueError(f"unknown mark kind {kind!r}")
        ttl = float(d.get("ttl", DEFAULT_TTL_S))
        m = cls(
            kind,
            float(d["x"]),
            float(d["y"]),
            float(d.get("w", 0) or 0),
            float(d.get("h", 0) or 0),
            None if d.get("x2") is None else float(d["x2"]),
            None if d.get("y2") is None else float(d["y2"]),
            (str(d["text"])[:80] if d.get("text") else None),
            max(0.5, min(ttl, 60.0)),
        )
        if now is not None:
            m.born = now
        if kind == "circle" and not m.w:
            m.w = 48.0  # radius
        if kind == "arrow" and (m.x2 is None or m.y2 is None):
            raise ValueError("arrow needs x2,y2 (the point it points at)")
        return m

    def progress(self, now: float) -> float:
        """Draw-on progress 0..1 (eased)."""
        return ease_out((now - self.born) / DRAW_ON_S)

    def alpha(self, now: float) -> float:
        age = now - self.born
        if age < 0:
            return 0.0
        if age <= self.ttl:
            return 1.0
        return max(0.0, 1.0 - (age - self.ttl) / FADE_S)

    def dead(self, now: float) -> bool:
        return now - self.born > self.ttl + FADE_S

    def bounds(self) -> tuple[float, float, float, float]:
        """Rough (x0, y0, x1, y1) the mark paints into (for damage/placement)."""
        if self.kind == "circle":
            r = self.w
            return self.x - r, self.y - r, self.x + r, self.y + r
        if self.kind == "arrow":
            xs, ys = (self.x, self.x2 or self.x), (self.y, self.y2 or self.y)
            return min(xs), min(ys), max(xs), max(ys)
        if self.kind == "label":
            return self.x, self.y - 14, self.x + 9 * len(self.text or "") + 16, self.y + 14
        return self.x, self.y, self.x + self.w, self.y + max(self.h, 3)


class Scene:
    def __init__(self) -> None:
        self.marks: list[Mark] = []
        self.hidden = False  # marks hidden (e.g. while Swoopr grabs a frame)
        self.lip = "idle"
        self.lip_from = "idle"
        self.lip_since = 0.0
        self.lip_text: str | None = None  # confirm question, e.g. "Delete 14 files?"
        self._next = 1

    def add(self, m: Mark) -> Mark:
        m.id = self._next
        self._next += 1
        self.marks.append(m)
        del self.marks[:-MAX_MARKS]  # at most a few at a time: oldest go first
        return m

    def clear(self) -> None:
        self.marks.clear()

    def prune(self, now: float) -> None:
        self.marks = [m for m in self.marks if not m.dead(now)]

    def set_lip(self, state: str, now: float) -> None:
        if state not in LIP:
            raise ValueError(f"unknown lip state {state!r}")
        if state != self.lip:
            self.lip_from, self.lip, self.lip_since = self.lip, state, now

    def lip_geometry(self, now: float) -> tuple[float, float, float]:
        """Current (w, h, radius). Width moves first, then height (a slit opening)."""
        w0, h0, r0 = LIP[self.lip_from]
        w1, h1, r1 = LIP[self.lip]
        t = (now - self.lip_since) / LIP_ANIM_S
        tw = ease_out(t * 2)  # first half: sideways
        th = ease_out(t * 2 - 1)  # second half: taller
        if h1 < h0:  # closing: lower first, then narrow
            tw, th = th, tw
        return w0 + (w1 - w0) * tw, h0 + (h1 - h0) * th, r0 + (r1 - r0) * max(tw, th)

    def animating(self, now: float) -> bool:
        return bool(self.marks) or self.lip == "work" or now - self.lip_since < LIP_ANIM_S

    def visible_marks(self, now: float) -> list[Mark]:
        return [] if self.hidden else [m for m in self.marks if m.alpha(now) > 0]

    def apply(self, cmd: dict[str, Any], now: float) -> dict[str, Any]:
        """Apply one protocol command; returns the reply."""
        c = cmd.get("cmd")
        if c == "mark":
            m = self.add(Mark.from_json(cmd, now))
            return {"ok": True, "id": m.id}
        if c == "clear":
            self.clear()
            return {"ok": True}
        if c == "lip":
            self.set_lip(str(cmd.get("state")), now)
            self.lip_text = str(cmd["text"])[:60] if cmd.get("text") else None
            return {"ok": True}
        if c == "hide":
            self.hidden = True
            return {"ok": True}
        if c == "show":
            self.hidden = False
            return {"ok": True}
        if c == "ping":
            return {"ok": True}
        raise ValueError(f"unknown command {c!r}")
