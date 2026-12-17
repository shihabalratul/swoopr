# ruff: noqa: E501
"""App launching and URI opening (Gio.DesktopAppInfo / xdg-open), independent of the input backend."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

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


HOST_APP_DIRS = (
    "/run/host/usr/share/applications",
    "/run/host/usr/local/share/applications",
    "/run/host/var/lib/flatpak/exports/share/applications",
)


def in_container() -> bool:
    return Path("/run/.containerenv").exists() or bool(os.environ.get("CONTAINER_ID"))


def _read_desktop_file(path: Path) -> dict | None:
    """Minimal .desktop reader: [Desktop Entry] Name/GenericName/Exec/NoDisplay/Hidden/Type."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    entry: dict[str, str] = {}
    section = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
            continue
        if section != "[Desktop Entry]" or "=" not in line:
            continue
        k, v = line.split("=", 1)
        entry.setdefault(k.strip(), v.strip())
    if entry.get("Type", "Application") != "Application":
        return None
    if entry.get("NoDisplay", "").lower() == "true" or entry.get("Hidden", "").lower() == "true":
        return None
    exe = (entry.get("Exec") or "").split()
    return {"id": path.name, "name": entry.get("Name", ""), "generic": entry.get("GenericName", ""),
            "exec": exe[0] if exe else "", "host": True}


def host_apps(dirs: tuple[str, ...] = HOST_APP_DIRS) -> list[dict]:
    """Apps installed on the HOST when Swoopr runs in a distrobox/toolbox container: the
    container's own menu only lists its handful of apps (measured: 8, no Zen/Flatpaks)."""
    out = []
    for d in dirs:
        for f in sorted(Path(d).glob("*.desktop")) if Path(d).is_dir() else []:
            a = _read_desktop_file(f)
            if a:
                out.append(a)
    return out


def list_desktop_apps() -> list[dict]:
    """[{id, name, exec, generic, host?}] for every launchable desktop entry (host apps too when
    running in a container)."""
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
    if in_container():
        seen = {a["id"] for a in out}
        out += [a for a in host_apps() if a["id"] not in seen]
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
    # "Zen Browser", "the Files app": drop generic words and try again
    q2 = " ".join(w for w in q.split() if w not in {"the", "app", "application", "browser",
                                                     "program", "window"})
    if q2 and q2 != q:
        for a in apps:
            if a["name"].lower() == q2 or a["name"].lower().startswith(q2 + " "):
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
    if found and found.get("host"):  # installed on the host, Swoopr runs in a container
        _spawn(["distrobox-host-exec", "gtk-launch", found["id"].removesuffix(".desktop")])
        return True, f"{found['name']} ({found['id']}, host)"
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


def open_uri_with(app: str, uri: str) -> ActionResult:
    """Open ``uri`` in a named app ("open wikipedia in Chrome"), not the default handler."""
    try:
        Gio = _gio()
        found = resolve_app(app)
    except Exception:  # noqa: BLE001 - gi missing
        found = None
    if not found:
        return ActionResult(False, f"no application matching {app!r}", route="open")
    if found.get("host"):
        _spawn(["distrobox-host-exec", "gtk-launch", found["id"].removesuffix(".desktop"), uri])
        return ActionResult(True, f"{found['name']} (host) {uri}", route="open")
    ai = Gio.DesktopAppInfo.new(found["id"])
    if ai is not None and ai.launch_uris([uri], Gio.AppLaunchContext()):
        return ActionResult(True, f"{found['name']} {uri}", route="open")
    return ActionResult(False, f"could not open {uri} in {found['name']}", route="open")


def _key(w: dict) -> tuple:
    return (w.get("window_id"), w.get("app_id") or w.get("wm_class"), w.get("title"), w.get("pid"))


async def launch_and_wait(
    app: str, list_windows: Callable[[], Awaitable[list[dict]]], wait_window: float = 10.0,
    frame: Callable[[], Awaitable[Any]] | None = None,
) -> ActionResult:
    """Launch and wait for a *new* top-level window: in the window list, or (apps the window
    list cannot see) on screen: a big change in the screen frame that then holds still."""
    t0 = time.perf_counter()
    try:
        before = {_key(w) for w in await list_windows()}
    except Exception:  # noqa: BLE001
        before = set()
    first = last = None
    if frame is not None:
        with contextlib.suppress(Exception):
            first = await frame()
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
        if first is not None:
            try:
                cur = await frame()
            except Exception:  # noqa: BLE001
                continue
            if cur.differs(first, tol=8.0) and last is not None and not cur.differs(last):
                return ActionResult(True, f"{detail}; a new window is on screen", route="launch",
                                    latency_ms=(time.perf_counter() - t0) * 1000)
            last = cur
    return ActionResult(False, f"{detail}; no new window within {wait_window}s", route="launch",
                        latency_ms=(time.perf_counter() - t0) * 1000)


def open_uri(uri: str) -> ActionResult:
    """Open a URI/file with the default handler (Gio, falling back to xdg-open)."""
    t0 = time.perf_counter()
    ok, detail = False, ""
    if in_container() and shutil.which("distrobox-host-exec"):
        # The user's default browser/handler is the HOST's (the container has its own).
        try:
            _spawn(["distrobox-host-exec", "xdg-open", uri])
            return ActionResult(True, "host xdg-open", route="open",
                                latency_ms=(time.perf_counter() - t0) * 1000)
        except OSError as e:
            detail = f"host xdg-open failed: {e}"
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
