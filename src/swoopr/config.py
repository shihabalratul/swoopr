"""Settings: env vars > ./.env > ~/.config/swoopr/.env. Any OpenAI-compatible endpoint works."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir

APP = "swoopr"
DATA_DIR = Path(os.environ.get("SWOOPR_DATA_DIR") or user_data_dir(APP))
CONFIG_DIR = Path(os.environ.get("SWOOPR_CONFIG_DIR") or user_config_dir(APP))


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if v and k not in os.environ:
            os.environ[k] = v


def load_env() -> None:
    _load_dotenv(Path.cwd() / ".env")
    _load_dotenv(CONFIG_DIR / ".env")


# Well-known key env vars, tried in order when SWOOPR_API_KEY is unset.
_KEY_FOR_HOST = {
    "openrouter.ai": "OPENROUTER_API_KEY",
    "api.groq.com": "GROQ_API_KEY",
    "api.openai.com": "OPENAI_API_KEY",
    "api.cerebras.ai": "CEREBRAS_API_KEY",
    "api.together.xyz": "TOGETHER_API_KEY",
    "api.deepseek.com": "DEEPSEEK_API_KEY",
    "generativelanguage.googleapis.com": "GEMINI_API_KEY",
}


@dataclass
class ModelConfig:
    base_url: str
    model: str
    api_key: str | None = field(default=None, repr=False)  # never printed
    # off | low | medium | high | default  (SWOOPR_REASONING; "default" = provider default)
    reasoning: str = "off"

    @classmethod
    def from_env(cls, role: str) -> ModelConfig:
        """role: 'planner' or 'executor'.

        SWOOPR_<ROLE>_BASE_URL/MODEL/API_KEY override the shared SWOOPR_* ones.
        """
        r = role.upper()
        base = os.environ.get(f"SWOOPR_{r}_BASE_URL") or os.environ.get(
            "SWOOPR_BASE_URL", "https://openrouter.ai/api/v1"
        )
        model = os.environ.get(f"SWOOPR_{r}_MODEL") or os.environ.get("SWOOPR_MODEL", "")
        key = os.environ.get(f"SWOOPR_{r}_API_KEY") or os.environ.get("SWOOPR_API_KEY")
        if not key:
            for host, env in _KEY_FOR_HOST.items():
                if host in base:
                    key = os.environ.get(env)
                    break
        reasoning = (
            os.environ.get(f"SWOOPR_{r}_REASONING") or os.environ.get("SWOOPR_REASONING") or "off"
        )
        return cls(
            base_url=base.rstrip("/"), model=model, api_key=key, reasoning=reasoning.strip().lower()
        )
