"""Shared data contracts used by every Swoopr module.

Keep this file dependency-free (stdlib + pydantic only). Every backend talks in these types.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

# --------------------------------------------------------------------------- desktop


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.x + self.w // 2, self.y + self.h // 2)


@dataclass(frozen=True)
class Element:
    """One accessible node. ``id`` is stable across snapshots (hash of role+name path)."""

    id: str  # e.g. "e7" — stable short id shown to models
    role: str  # "button", "entry", "list-item", ...
    name: str | None = None
    text: str | None = None  # current value / text content (truncated)
    # e.g. {"focused", "selected", "checked", "disabled", "expanded"}
    states: frozenset[str] = frozenset()
    actions: tuple[str, ...] = ()
    bounds: Rect | None = None
    depth: int = 0
    backend_ref: Any = None  # opaque handle for the backend (CUL element_index, AT-SPI object)


def stable_id(path: list[tuple[str, str | None]], salt: str = "") -> str:
    """Short id from the role/name path from the window root. Same path → same id."""
    h = hashlib.blake2s(repr((salt, path)).encode(), digest_size=4).hexdigest()
    return "e" + h[:6]


_SHOWN_STATES = frozenset({"selected", "checked", "disabled", "expanded", "focused", "on"})


@dataclass
class Snapshot:
    id: str  # unique per capture
    app: str | None  # app id / name
    window: str | None  # window title
    elements: list[Element] = field(default_factory=list)
    focused: str | None = None  # element id with focus
    truncated: bool = False
    captured_ms: float = 0.0  # time it took to capture

    def get(self, element_id: str) -> Element | None:
        for e in self.elements:
            if e.id == element_id:
                return e
        return None

    def to_prompt(self, max_chars: int = 60000) -> str:
        """Token-lean one-line-per-node format (docs/research/03-brain.md §3.1). The default fits
        a whole 800-element web page (~33,000 characters); the planner gets all of it."""
        head = f'app={self.app or "?"} win="{self.window or ""}"'
        if self.focused:
            head += f" focus={self.focused}"
        lines = [head]
        for e in self.elements:
            s = "  " * min(e.depth, 6) + f"{e.id} {e.role}"
            if e.name:
                s += f' "{e.name[:150]}"'
            if e.text and e.text != e.name:
                s += f' ="{e.text[:150]}"'
            flags = sorted(e.states & _SHOWN_STATES)
            if flags:
                s += " [" + "] [".join(flags) + "]"
            lines.append(s)
        out = "\n".join(lines)
        if len(out) > max_chars:
            out = out[:max_chars].rsplit("\n", 1)[0] + "\n… (truncated)"
        return out


@dataclass
class ActionResult:
    ok: bool
    detail: str = ""
    route: str | None = None  # which input backend was used
    snapshot: Snapshot | None = None  # post-action observation if requested
    latency_ms: float = 0.0


@dataclass
class Image:
    """A screenshot as sent to a vision model.

    ``width``/``height`` are the returned image's pixels (what the model sees).
    ``coord_width`` / ``coord_height`` are the backend's input-coordinate pixels for the same
    area (0 = same as image). ``window_relative``: the image is a crop of one window; coordinate
    clicks must be sent relative to it. ``origin``: screen position of the crop's top-left in
    coordinate pixels, when known (needed by drag).
    """

    data: bytes
    width: int
    height: int
    mime: str = "image/jpeg"
    coord_width: int = 0
    coord_height: int = 0
    window_relative: bool = False
    origin: tuple[int, int] | None = None
    thumb: bytes | None = None  # tiny RGB thumbnail (64x36) for cheap change detection

    def differs(self, other: Image, tol: float = 1.5) -> bool:
        """Did the screen change? Thumbnails: mean per-channel difference above ``tol`` (a
        blinking caret or a spinner pixel stays below it). Without thumbnails: bytes differ."""
        if self.thumb and other.thumb and len(self.thumb) == len(other.thumb):
            a, b = self.thumb, other.thumb
            return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a) > tol
        return self.data != other.data

    def to_coords(self, x: float, y: float) -> tuple[int, int]:
        """Map a point in image pixels to backend coordinate pixels (same frame as the image)."""
        sx = (self.coord_width / self.width) if self.coord_width and self.width else 1.0
        sy = (self.coord_height / self.height) if self.coord_height and self.height else 1.0
        return round(x * sx), round(y * sy)


# --------------------------------------------------------------------------- plans

Action = Literal[
    "launch", "open", "shortcut",  # direct actions: never need a model
    "click", "double_click", "right_click", "type", "key", "scroll", "set_value",
    "drag",  # pixel drag (vision mode): x,y -> x2,y2
    "look",  # take a screenshot and re-plan from it (vision mode)
    "wait_for", "ask", "say",
    "focus",  # bring an open window/app to the front (app = its name or title words)
    "mark",  # draw on screen to point something out to the user (target or x,y)
    # every other thing a person does with a mouse, touchpad and keyboard (see HUMAN_ACTIONS)
    "move", "hover", "mouse_down", "mouse_up", "middle_click", "triple_click", "long_press",
    "back_button", "forward_button", "hscroll", "key_down", "key_up", "hold_key", "zoom",
    "swipe",
]
HUMAN_ACTIONS = frozenset({
    "move", "hover", "mouse_down", "mouse_up", "middle_click", "triple_click", "long_press",
    "back_button", "forward_button", "hscroll", "key_down", "key_up", "hold_key", "zoom",
    "swipe",
})
DIRECT_ACTIONS = frozenset({"launch", "open", "shortcut"})


class Cond(BaseModel):
    """Locally checkable condition over a Snapshot. All given fields must hold."""

    window: str | None = None  # regex on window title
    focus: str | None = None  # element id that must have focus
    exists: str | None = None  # 'role ~ "name"' pattern or element id
    absent: str | None = None
    value: dict[str, str] | None = None  # element id -> expected text (substring)
    changed: bool | None = None  # anything changed vs before


class Step(BaseModel):
    id: int
    do: Action
    target: str | None = None  # element id
    text: str | None = None
    keys: str | None = None  # "ctrl+l", "Return"
    app: str | None = None
    uri: str | None = None
    # Vision mode: pixel coordinates in the last screenshot shown to the planner (image pixels).
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    shape: Literal["circle", "box", "arrow", "underline", "label"] | None = None  # for "mark"
    button: Literal["left", "right", "middle", "back", "forward"] | None = None
    count: int | None = None  # clicks / key taps
    duration_ms: int | None = None  # hover, long press, hold, glide
    speed: Literal["slow", "normal", "fast"] | None = None  # pointer motion, typing, scrolling
    pre: Cond | None = None
    expect: Cond | None = None
    risk: Literal["low", "medium", "high"] = "low"
    # Another way to reach the same result, tried at once (no model call) when this step fails
    # or visibly changes nothing: e.g. shortcut super+Up, alt = drag the window corner.
    alt: list[Step] | None = None

    @field_validator("alt", mode="before")
    @classmethod
    def _alt_ids(cls, v):  # alternatives need no id of their own
        if isinstance(v, dict):
            v = [v]
        if isinstance(v, list):
            return [{"id": 0, **a} if isinstance(a, dict) else a for a in v]
        return v


class Done(BaseModel):
    done: Literal[True] = True
    say: str | None = None


class Mismatch(BaseModel):
    step_id: int
    reason: str
    observed: str = ""


class StepResult(BaseModel):
    step: Step
    ok: bool
    detail: str = ""
    timings_ms: dict[str, float] = Field(default_factory=dict)
    mismatch: Mismatch | None = None
