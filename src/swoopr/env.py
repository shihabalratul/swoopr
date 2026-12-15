"""Recover the desktop session environment (display, session bus) when a host scrubbed it.

Codex and some GUI MCP hosts start children with a minimal environment. AT-SPI is reached
through the session bus, so we rebuild DISPLAY / WAYLAND_DISPLAY / DBUS_SESSION_BUS_ADDRESS
from XDG_RUNTIME_DIR (default /run/user/$UID).
"""

from __future__ import annotations

import glob
import os
import re
import stat
from collections.abc import MutableMapping
from pathlib import Path


def _is_socket(path: str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def recover_session_env(
    environ: MutableMapping[str, str] | None = None,
    *,
    runtime_root: str = "/run/user",
    x11_dir: str = "/tmp/.X11-unix",
    uid: int | None = None,
) -> dict[str, str]:
    """Fill in missing session variables in ``environ`` (default ``os.environ``).

    Returns only the variables that were added. Never overrides existing values.
    """
    env = os.environ if environ is None else environ
    added: dict[str, str] = {}

    def put(key: str, value: str) -> None:
        if not env.get(key):
            env[key] = value
            added[key] = value

    uid = os.getuid() if uid is None else uid
    rt = env.get("XDG_RUNTIME_DIR")
    if not rt:
        cand = f"{runtime_root}/{uid}"
        if Path(cand).is_dir():
            put("XDG_RUNTIME_DIR", cand)
            rt = cand
    if rt:
        if not env.get("DBUS_SESSION_BUS_ADDRESS") and _is_socket(f"{rt}/bus"):
            put("DBUS_SESSION_BUS_ADDRESS", f"unix:path={rt}/bus")
        if not env.get("WAYLAND_DISPLAY"):
            socks = sorted(
                p for p in glob.glob(f"{rt}/wayland-*") if not p.endswith(".lock") and _is_socket(p)
            )
            if socks:
                put("WAYLAND_DISPLAY", os.path.basename(socks[0]))
    if not env.get("DISPLAY"):
        xs = sorted(
            p for p in glob.glob(f"{x11_dir}/X*") if re.fullmatch(r".*/X\d+", p)
        )
        if xs:
            put("DISPLAY", ":" + os.path.basename(xs[0])[1:])
    if not env.get("XDG_SESSION_TYPE"):
        if env.get("WAYLAND_DISPLAY"):
            put("XDG_SESSION_TYPE", "wayland")
        elif env.get("DISPLAY"):
            put("XDG_SESSION_TYPE", "x11")
    return added
