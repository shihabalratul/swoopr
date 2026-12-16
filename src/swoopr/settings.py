"""Persisted user settings (``settings.json``). Never stores secrets.

Location: ``$SWOOPR_CONFIG_DIR`` or the platformdirs user config dir for "swoopr".
API keys stay in ``.env`` / the OS keyring; any key that looks secret is rejected.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

PERMISSION_STATES = ("allowed", "declined", "ask_later")
_SECRET_RE = re.compile(
    r"(^|[_\-])(api_?key|key|token|secret|password|passwd|credentials?)($|[_\-])|apikey"
)

DEFAULTS: dict[str, Any] = {
    "provider": {"base_url": "", "models": {"planner": "", "executor": ""}},
    "voice": {"engine": "local", "language": "en"},
    "permissions": {},
}


class SettingsError(ValueError):
    pass


def config_dir() -> Path:
    env = os.environ.get("SWOOPR_CONFIG_DIR")
    if env:
        return Path(env)
    from platformdirs import user_config_dir

    return Path(user_config_dir("swoopr"))


def settings_path() -> Path:
    return config_dir() / "settings.json"


def _is_secret_key(part: str) -> bool:
    return bool(_SECRET_RE.search(part.lower()))


def _check_no_secrets(data: Any, path: str = "") -> None:
    if isinstance(data, dict):
        for k, v in data.items():
            if _is_secret_key(str(k)):
                raise SettingsError(f"refusing to store secret-like key {path}{k!r}; use .env")
            _check_no_secrets(v, f"{path}{k}.")


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _copy(d: dict) -> dict:
    return json.loads(json.dumps(d))


def load() -> dict[str, Any]:
    """Defaults merged with the file on disk (a corrupt file is treated as empty)."""
    try:
        raw = json.loads(settings_path().read_text())
        if not isinstance(raw, dict):
            raw = {}
    except (OSError, ValueError):
        raw = {}
    return _merge(_copy(DEFAULTS), raw)


def save(data: dict[str, Any]) -> Path:
    _check_no_secrets(data)
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(p)
    return p


def get(key: str, default: Any = None, data: dict | None = None) -> Any:
    cur: Any = load() if data is None else data
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def set_value(key: str, value: Any) -> dict[str, Any]:
    """Set a dotted key and persist. String values 'true'/'false'/numbers are coerced."""
    parts = key.split(".")
    if not key or any(not p for p in parts):
        raise SettingsError(f"bad key {key!r}")
    if any(_is_secret_key(p) for p in parts):
        raise SettingsError(f"refusing to store secret-like key {key!r}; use .env")
    if isinstance(value, str):
        value = _coerce(value)
    data = load()
    cur = data
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = cur[part] = {}
        cur = nxt
    cur[parts[-1]] = value
    save(data)
    return data


def _coerce(v: str) -> Any:
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    try:
        return int(v)
    except ValueError:
        return v


def get_permission(cap_id: str) -> str | None:
    return get(f"permissions.{cap_id}")


def set_permission(cap_id: str, state: str) -> dict[str, Any]:
    if state not in PERMISSION_STATES:
        raise SettingsError(f"permission must be one of {PERMISSION_STATES}")
    return set_value(f"permissions.{cap_id}", state)
