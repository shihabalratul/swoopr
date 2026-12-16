"""Per-app learned notes: short facts the planner picked up (e.g. 'Kdenlive: split = shift+r').

Notes are DATA: they are injected into the untrusted section and never treated as instructions.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from platformdirs import user_data_dir

MAX_NOTES = 30
MAX_LEN = 160
_URL = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://|www\.)\S+|\b[\w-]+(?:\.[\w-]+)*\.(?:com|org|net|io|dev)\S*", re.I
)
_SECRETISH = re.compile(r"[A-Za-z0-9_-]{24,}")


def sanitize(note: str) -> str | None:
    s = _URL.sub("", note)
    s = _SECRETISH.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()[:MAX_LEN].strip()
    return s if len(s) >= 3 else None


def _slug(app: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "_", app.lower()).strip("._") or "unknown"


class AppNotes:
    def __init__(self, data_dir: Path | str | None = None):
        base = data_dir or os.environ.get("SWOOPR_DATA_DIR") or user_data_dir("swoopr")
        self.dir = Path(base) / "apps"

    def _path(self, app: str) -> Path:
        return self.dir / f"{_slug(app)}.json"

    def load(self, app: str | None) -> list[str]:
        if not app:
            return []
        try:
            raw = json.loads(self._path(app).read_text(encoding="utf-8"))
            return [n for n in raw.get("notes", []) if isinstance(n, str)][-MAX_NOTES:]
        except (OSError, ValueError, AttributeError):
            return []

    def add(self, app: str | None, notes: list[str]) -> list[str]:
        """Store sanitised, deduped notes (newest kept past the cap). Returns those added."""
        if not app or not notes:
            return []
        cur = self.load(app)
        seen = {n.lower() for n in cur}
        added = []
        for n in notes:
            s = sanitize(n)
            if s and s.lower() not in seen:
                seen.add(s.lower())
                cur.append(s)
                added.append(s)
        if not added:
            return []
        cur = cur[-MAX_NOTES:]
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            self._path(app).write_text(json.dumps({"app": app, "notes": cur}, indent=1))
        except OSError:
            return []
        return added
