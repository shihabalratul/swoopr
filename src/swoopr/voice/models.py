"""Where voice models live (under Swoopr's data dir)."""

from __future__ import annotations

import os
from pathlib import Path


def models_dir(*sub: str) -> Path:
    from swoopr import config

    base = Path(os.environ.get("SWOOPR_DATA_DIR") or config.DATA_DIR)
    p = base.joinpath("models", *sub)
    p.mkdir(parents=True, exist_ok=True)
    return p
