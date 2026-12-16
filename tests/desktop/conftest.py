"""Live desktop fixtures. Everything runs in a scratch window Swoopr launches itself and then kills.

Never touches the user's existing windows. Run with:  .venv/bin/pytest tests/desktop -m desktop
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from swoopr.desktop import launch

HERE = Path(__file__).parent
REPO = HERE.parents[1]
TIMINGS = REPO / ".cache" / "desktop_timings.json"
SYSTEM_PYTHON = "/usr/bin/python3"  # PyGObject + Gtk3 live in the system python


def record_timing(key: str, ms: float) -> None:
    TIMINGS.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(TIMINGS.read_text()) if TIMINGS.exists() else {}
    data.setdefault(key, []).append(round(ms, 1))
    TIMINGS.write_text(json.dumps(data, indent=1))


@pytest.fixture
def scratch(tmp_path):
    """Launch the scratch GTK window; yield its title; always terminate it (no files are saved)."""
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("no display")
    if not os.path.exists(SYSTEM_PYTHON):
        pytest.skip("system python3 with PyGObject not found")
    title = f"Swoopr Scratch {uuid.uuid4().hex[:6]}"
    pidfile = tmp_path / "pid"
    proc = launch.launch_command(
        [SYSTEM_PYTHON, str(HERE / "scratch_app.py")],
        {"SWOOPR_SCRATCH_TITLE": title, "SWOOPR_SCRATCH_PIDFILE": str(pidfile)},
    )
    try:
        yield title
    finally:
        pids = [proc.pid]
        if pidfile.exists():
            pids.append(int(pidfile.read_text()))
        for pid in pids:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired, Exception):
            proc.wait(timeout=3)


async def wait_for_window(desktop, title: str, timeout: float = 10.0) -> dict:
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        for w in await desktop.windows():
            if w.get("title") == title:
                return w
        await asyncio.sleep(0.15)
    pytest.fail(f"scratch window {title!r} did not appear")


__all__ = ["record_timing", "scratch", "wait_for_window", "sys"]
