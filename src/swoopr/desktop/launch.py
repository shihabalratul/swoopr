# ruff: noqa: E501
"""App launching and URI opening (Gio.DesktopAppInfo / xdg-open), independent of the input backend."""

from __future__ import annotations

import asyncio
import difflib
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from swoopr.types import ActionResult

# Env that makes toolkits publish an accessibility tree even when GNOME's toolkit-accessibility is off.
A11Y_ENV = {
    "NO_AT_BRIDGE": "0",
    "GNOME_ACCESSIBILITY": "1",
    "ACCESSIBILITY_ENABLED": "1",
    "QT_LINUX_ACCESSIBILITY_ALWAYS_ON": "1",
    "QT_ACCESSIBILITY": "1",
}


def _gio():
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio

    return Gio


def list_desktop_apps() -> list[dict]:
    """[{id, name, exec, generic}] for every launchable desktop entry."""
    Gio = _gio()
    out = []
    for ai in Gio.AppInfo.get_all():
        if not ai.should_show():
            continue
        out.append({
            "id": ai.get_id() or "",
            "name": ai.get_name() or "",
            "generic": getattr(ai, "get_generic_name", lambda: None)() or "",
            "exec": ai.get_executable() or "",
        })
    return out


def resolve_app(query: str, apps: list[dict] | None = None) -> dict | None:
    """Desktop id (with/without .desktop) first, then exact/prefix/substring name, then fuzzy."""
    apps = apps if apps is not None else list_desktop_apps()
    q = query.strip().lower()
    if not q:
        return None
    qid = q.removesuffix(".desktop")
    for a in apps:
        if a["id"].lower().removesuffix(".desktop") == qid:
            return a
    for key in ("name", "exec", "generic"):
        for a in apps:
            if a[key].lower() == q:
                return a
    for a in apps:
        if a["name"].lower().startswith(q):
            return a
    subs = [a for a in apps if q in a["name"].lower() or q in a["id"].lower()]
    if subs:
        return min(subs, key=lambda a: len(a["name"]))
    names = {a["name"].lower(): a for a in apps if a["name"]}
    m = difflib.get_close_matches(q, list(names), n=1, cutoff=0.6)
    return names[m[0]] if m else None


def _spawn(argv: list[str], extra_env: dict | None = None) -> subprocess.Popen:
    env = {**os.environ, **A11Y_ENV, **(extra_env or {})}
    return subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def launch_command(argv: list[str], extra_env: dict | None = None) -> subprocess.Popen:
    """Start an arbitrary command detached (used for scratch test apps)."""
    return _spawn(argv, extra_env)


def start_app(app: str) -> tuple[bool, str]:
    """Start ``app`` (desktop id, fuzzy name, or executable path/name). Returns (ok, detail)."""
    if app.startswith("exec:"):
        _spawn(shlex.split(app[5:]))
        return True, f"exec {app[5:]}"
    try:
        Gio = _gio()
        found = resolve_app(app)
    except Exception:  # noqa: BLE001 - gi missing
        found = None
    if found:
        ai = Gio.DesktopAppInfo.new(found["id"])
        if ai is not None:
            ctx = Gio.AppLaunchContext()
            for k, v in A11Y_ENV.items():
                ctx.setenv(k, v)
            if ai.launch([], ctx):
                return True, f"{found['name']} ({found['id']})"
    exe = app if (Path(app).is_file() and os.access(app, os.X_OK)) else shutil.which(app)
    if exe:
        _spawn([exe])
        return True, f"exec {exe}"
    return False, f"no application matching {app!r}"


def _key(w: dict) -> tuple:
    return (w.get("window_id"), w.get("app_id") or w.get("wm_class"), w.get("title"), w.get("pid"))


async def launch_and_wait(
    app: str, list_windows: Callable[[], Awaitable[list[dict]]], wait_window: float = 10.0,
) -> ActionResult:
    """Launch and wait for a *new* top-level window to appear (diff of window lists)."""
    t0 = time.perf_counter()
    try:
        before = {_key(w) for w in await list_windows()}
    except Exception:  # noqa: BLE001
        before = set()
    ok, detail = await asyncio.to_thread(start_app, app)
    if not ok:
        return ActionResult(False, detail, route="launch", latency_ms=(time.perf_counter() - t0) * 1000)
    deadline = t0 + wait_window
    while time.perf_counter() < deadline:
        await asyncio.sleep(0.15)
        try:
            now = await list_windows()
        except Exception:  # noqa: BLE001
            continue
        new = [w for w in now if _key(w) not in before]
        if new:
            w = new[0]
            return ActionResult(True, f"{detail}; window {w.get('title')!r}", route="launch",
                                latency_ms=(time.perf_counter() - t0) * 1000)
    return ActionResult(False, f"{detail}; no new window within {wait_window}s", route="launch",
                        latency_ms=(time.perf_counter() - t0) * 1000)


def open_uri(uri: str) -> ActionResult:
    """Open a URI/file with the default handler (Gio, falling back to xdg-open)."""
    t0 = time.perf_counter()
    ok, detail = False, ""
    try:
        Gio = _gio()
        ok = bool(Gio.AppInfo.launch_default_for_uri(uri, None))
        detail = "gio"
    except Exception as e:  # noqa: BLE001
        detail = f"gio failed: {e}"
    if not ok and (x := shutil.which("xdg-open")):
        try:
            _spawn([x, uri])
            ok, detail = True, "xdg-open"
        except OSError as e:
            detail = f"xdg-open failed: {e}"
    return ActionResult(ok, detail, route="open", latency_ms=(time.perf_counter() - t0) * 1000)
