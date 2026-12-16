"""Record-and-replay recipes with self-healing. Only verified runs are recorded."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from swoopr.config import DATA_DIR
from swoopr.types import Step, StepResult

_FILLER = re.compile(r"^(?:(?:hey|ok|okay|please|can you|could you|would you|will you|swoopr)\s+)+")
MAX_FAILS = 2


def normalize_goal(goal: str) -> str:
    g = goal.lower().strip()
    g = re.sub(r"[^\w\s'/.:@#~-]", " ", g)
    g = re.sub(r"\s+", " ", g).strip()
    g = _FILLER.sub("", g)
    return re.sub(r"\s+(?:please|for me)$", "", g)


def make_key(goal: str, app: str | None) -> str:
    return f"{normalize_goal(goal)}|{(app or '').lower()}"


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

    def to_json(self) -> dict:
        return {
            "key": self.key,
            "goal": self.goal,
            "app": self.app,
            "say": self.say,
            "hits": self.hits,
            "fails": self.fails,
            "created": self.created,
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
        return cls(
            d["key"],
            d["goal"],
            d.get("app"),
            steps,
            d.get("say"),
            d.get("hits", 0),
            d.get("fails", 0),
            d.get("created", 0.0),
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
        return self._data

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._load(), indent=1))
            tmp.replace(self.path)
        except OSError:
            pass

    def lookup(self, goal: str, app: str | None) -> Recipe | None:
        d = self._load().get(make_key(goal, app))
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
        rec = Recipe(key, goal, app, steps, say)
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

    def mark_hit(self, goal: str, app: str | None) -> None:
        d = self._load().get(make_key(goal, app))
        if d:
            d["hits"] = d.get("hits", 0) + 1
            d["fails"] = 0
            self._save()

    def demote(self, goal: str, app: str | None) -> None:
        d = self._load().get(make_key(goal, app))
        if d:
            d["fails"] = d.get("fails", 0) + 1
            self._save()

    def __len__(self) -> int:
        return len(self._load())
