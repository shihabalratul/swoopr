"""Record-and-replay recipes with self-healing. Only verified runs are recorded."""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from swoopr.config import DATA_DIR
from swoopr.types import Step, StepResult

_FILLER = re.compile(
    r"^(?:(?:hey|ok|okay|alright|all right|good|nice|great|cool|so|and|now|just|please|"
    r"can you|could you|would you|will you|swoopr)\s+)+"
)
MAX_FAILS = 2


def command_of(goal: str) -> str:
    """The user's own words: the goal's first line. Later lines are context added for the
    planner (session memory, a correction note, which part of a request this is) that differs
    on every run; a recipe keyed on them never matched again."""
    return goal.strip().split("\n", 1)[0].strip()


def normalize_goal(goal: str) -> str:
    g = command_of(goal).lower()
    g = re.sub(r"[^\w\s'/.:@#~-]", " ", g)
    g = re.sub(r"[.:]+(?=\s|$)", " ", g)  # sentence ends, not "wikipedia.org"
    g = re.sub(r"\s+", " ", g).strip()
    g = _FILLER.sub("", g)
    return re.sub(r"\s+(?:please|for me)$", "", g)


def make_key(goal: str, app: str | None) -> str:
    return f"{normalize_goal(goal)}|{(app or '').lower()}"


def _key(goal: str, app: str | None, vision: bool) -> str:
    return (VISION_PREFIX if vision else "") + make_key(goal, app)


@dataclass
class RecipeStep:
    step: Step
    desc: tuple[str, str | None] | None = None  # (role, name) of the target when recorded


@dataclass
class Recipe:
    key: str
    goal: str
    app: str | None
    steps: list[RecipeStep]
    say: str | None = None
    hits: int = 0
    fails: int = 0
    created: float = field(default_factory=time.time)
    # vision recipes: pixel steps are only valid on the same-looking, same-size screen
    vision: bool = False
    first_thumb: bytes | None = None
    last_thumb: bytes | None = None
    size: tuple[int, int] | None = None  # (width, height) of the frames the steps refer to

    def to_json(self) -> dict:
        return {
            "key": self.key,
            "goal": self.goal,
            "app": self.app,
            "say": self.say,
            "hits": self.hits,
            "fails": self.fails,
            "created": self.created,
            **(
                {
                    "vision": True,
                    "first_thumb": _b64(self.first_thumb),
                    "last_thumb": _b64(self.last_thumb),
                    "size": list(self.size) if self.size else None,
                }
                if self.vision
                else {}
            ),
            "steps": [
                {
                    "step": s.step.model_dump(exclude_none=True),
                    "desc": list(s.desc) if s.desc else None,
                }
                for s in self.steps
            ],
        }

    @classmethod
    def from_json(cls, d: dict) -> Recipe:
        steps = [
            RecipeStep(Step.model_validate(s["step"]), tuple(s["desc"]) if s.get("desc") else None)
            for s in d["steps"]
        ]
        r = cls(
            d["key"],
            d["goal"],
            d.get("app"),
            steps,
            d.get("say"),
            d.get("hits", 0),
            d.get("fails", 0),
            d.get("created", 0.0),
        )
        if d.get("vision"):
            r.vision = True
            r.first_thumb = _unb64(d.get("first_thumb"))
            r.last_thumb = _unb64(d.get("last_thumb"))
            r.size = tuple(d["size"]) if d.get("size") else None
        return r


def _b64(b: bytes | None) -> str | None:
    return base64.b64encode(b).decode() if b else None


def _unb64(s: str | None) -> bytes | None:
    return base64.b64decode(s) if s else None


VISION_PREFIX = "vision:"
REPLAYABLE_PIXEL = frozenset(
    {"click", "double_click", "right_click", "drag", "scroll", "type", "key", "shortcut"}
)


class ReplayCache:
    def __init__(self, path: Path | None = None):
        self.path = path or (DATA_DIR / "replay" / "recipes.json")
        self._data: dict[str, dict] | None = None

    def _load(self) -> dict[str, dict]:
        if self._data is None:
            try:
                self._data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self._data = {}
            if self._rekey():
                self._save()
        return self._data

    def _rekey(self) -> bool:
        """Move recipes stored under an old context-laden key to the key of the user's words.
        Of two that land on one key, the more used (then the newer) one stays."""
        data, moved = self._data or {}, False
        for old_key, d in list(data.items()):
            try:
                goal = command_of(d["goal"])
                key = _key(goal, d.get("app"), bool(d.get("vision")))
            except (KeyError, TypeError, AttributeError):
                continue
            if key == old_key:
                continue
            moved = True
            del data[old_key]
            d["key"], d["goal"] = key, goal
            other = data.get(key)
            rank = (d.get("hits", 0), d.get("created", 0.0))
            if other is None or rank > (other.get("hits", 0), other.get("created", 0.0)):
                data[key] = d
        return moved

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._load(), indent=1))
            tmp.replace(self.path)
        except OSError:
            pass

    def lookup(self, goal: str, app: str | None, *, vision: bool = False) -> Recipe | None:
        d = self._load().get(_key(goal, app, vision))
        if not d:
            return None
        try:
            r = Recipe.from_json(d)
        except (KeyError, ValueError, TypeError):
            return None
        return None if r.fails >= MAX_FAILS else r

    def record(
        self,
        goal: str,
        app: str | None,
        results: list[StepResult],
        known: dict[str, tuple[str, str | None]],
        say: str | None = None,
    ) -> Recipe | None:
        """Store a verified run. ``results`` must all be ok; failed/empty runs are not recorded."""
        results = [r for r in results if r.step.do not in {"say", "ask"}]
        if not results or not all(r.ok for r in results):
            return None
        if not any(r.step.expect is not None for r in results):
            return None  # nothing was actually verified
        key = make_key(goal, app)
        old = self._load().get(key)
        steps = [
            RecipeStep(r.step, known.get(r.step.target) if r.step.target else None) for r in results
        ]
        rec = Recipe(key, command_of(goal), app, steps, say)
        if old:
            rec.hits = old.get("hits", 0)
        self._load()[key] = rec.to_json()
        self._save()
        return rec

    def patch(
        self,
        goal: str,
        app: str | None,
        from_index: int,
        results: list[StepResult],
        known: dict[str, tuple[str, str | None]],
    ) -> Recipe | None:
        """Self-heal: keep recipe steps before ``from_index`` and replace the rest."""
        old = self.lookup(goal, app)
        if old is None:
            return None
        head = [RecipeStep(s.step, s.desc) for s in old.steps[:from_index]]
        tail = [
            RecipeStep(r.step, known.get(r.step.target) if r.step.target else None)
            for r in results
            if r.ok
        ]
        old.steps, old.fails = head + tail, 0
        self._load()[old.key] = old.to_json()
        self._save()
        return old

    def record_vision(
        self,
        goal: str,
        app: str | None,
        results: list[StepResult],
        first_thumb: bytes | None,
        last_thumb: bytes | None,
        size: tuple[int, int],
        say: str | None = None,
    ) -> Recipe | None:
        """Store a finished vision run: its pixel/keyboard steps plus the thumbnails of the
        screen before and after, so a replay can check it starts and ends in the same place."""
        results = [r for r in results if r.step.do not in {"say", "ask", "look", "wait_for"}]
        if not results or not all(r.ok for r in results) or not first_thumb or not last_thumb:
            return None
        if any(r.step.do not in REPLAYABLE_PIXEL or r.step.target for r in results):
            return None  # only pure pixel/keyboard runs replay blind
        key = _key(goal, app, True)
        old = self._load().get(key)
        rec = Recipe(key, command_of(goal), app, [RecipeStep(r.step) for r in results], say)
        rec.vision, rec.first_thumb, rec.last_thumb, rec.size = True, first_thumb, last_thumb, size
        if old:
            rec.hits = old.get("hits", 0)
        self._load()[key] = rec.to_json()
        self._save()
        return rec

    def mark_hit(self, goal: str, app: str | None, *, vision: bool = False) -> None:
        d = self._load().get(_key(goal, app, vision))
        if d:
            d["hits"] = d.get("hits", 0) + 1
            d["fails"] = 0
            self._save()

    def demote(self, goal: str, app: str | None, *, vision: bool = False) -> None:
        d = self._load().get(_key(goal, app, vision))
        if d:
            d["fails"] = d.get("fails", 0) + 1
            self._save()

    def __len__(self) -> int:
        return len(self._load())
