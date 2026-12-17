"""Types, injectable context, and the plan/apply engine for setup capabilities.

Everything that touches the machine goes through ``Ctx`` (runner, filesystem probes, env) so
tests can mock it. Root steps are batched into ONE ``pkexec`` call (graphical polkit prompt).
"""

from __future__ import annotations

import ctypes.util
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

State = Literal["enabled", "disabled", "unavailable", "unknown"]
Op = Literal["enable", "disable"]


@dataclass
class RunResult:
    rc: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[[Sequence[str], float], RunResult]


def subprocess_runner(argv: Sequence[str], timeout: float = 15) -> RunResult:
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return RunResult(127, "", "not found")
    except subprocess.TimeoutExpired:
        return RunResult(124, "", "timeout")
    except OSError as e:
        return RunResult(126, "", str(e))
    return RunResult(p.returncode, p.stdout, p.stderr)


def _approve_screen() -> tuple[bool, str]:
    """Open the screen-cast stream once so the desktop asks for screen sharing now (installer
    time), not in the middle of the first task. Later starts restore silently."""
    import asyncio

    from swoopr.desktop.capture import CaptureError, ScreencastCapture

    async def go() -> tuple[bool, str]:
        cap = ScreencastCapture(idle_close_s=0)
        try:
            await cap.grab(max_width=64)
            return True, "screen sharing approved (no further prompts)"
        except CaptureError as e:
            return False, str(e)
        finally:
            await cap.close()

    return asyncio.run(go())


def _install_window_helper() -> tuple[bool, str, bool]:
    """Install + enable the computer-use helper's GNOME Shell extension (exact window list and
    focus on GNOME Wayland). Returns (ok, message, needs_logout)."""
    import asyncio
    import json

    from swoopr.desktop.cul import CulDesktop, CulError

    async def go() -> dict:
        d = CulDesktop()
        try:
            await d.start()
            payload, _, _ = await d._call("setup_window_targeting")
            return payload
        finally:
            await d.close()

    try:
        payload = asyncio.run(go())
    except (CulError, OSError) as e:
        return False, str(e)[:200], False
    text = json.dumps(payload).lower()
    failed = payload.get("ok") is False or bool(payload.get("error"))
    relog = any(w in text for w in ("log out", "logout", "reload", "re-login", "restart"))
    msg = str(payload.get("message") or payload.get("note") or payload.get("error") or "")[:200]
    return not failed, msg, relog


def _screen_approved() -> bool:
    from swoopr.desktop.capture import token_path

    p = token_path()
    return p.exists() and p.stat().st_size > 0


def _input_device_count() -> int | None:
    try:
        import sounddevice as sd  # type: ignore[import-not-found]

        return sum(1 for d in sd.query_devices() if d.get("max_input_channels", 0) > 0)
    except Exception:  # noqa: BLE001
        return None


def _ensure_model(lang: str) -> Any:
    from swoopr.voice.registry import ensure_model

    return ensure_model(lang)


def _model_present(lang: str) -> bool | None:
    """Best effort: is a local STT model for ``lang`` already cached? None = can't tell."""
    try:
        from swoopr.voice.stt.moonshine import cache_dir

        root = Path(cache_dir())
    except Exception:  # noqa: BLE001
        return None
    if not root.exists():
        return False
    return any(lang.lower() in str(p).lower() for p in root.rglob("*") if p.is_file())


@dataclass
class Ctx:
    runner: Runner = subprocess_runner
    env: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    which: Callable[[str], str | None] = shutil.which
    exists: Callable[[str], bool] = lambda p: Path(p).exists()
    access: Callable[[str, int], bool] = os.access
    listdir: Callable[[str], list[str]] = lambda p: (
        sorted(os.listdir(p)) if Path(p).is_dir() else []
    )
    find_library: Callable[[str], str | None] = ctypes.util.find_library
    input_device_count: Callable[[], int | None] = _input_device_count
    approve_screen: Callable[[], tuple[bool, str]] = _approve_screen
    install_window_helper: Callable[[], tuple[bool, str, bool]] = _install_window_helper
    screen_approved: Callable[[], bool] = _screen_approved
    os_release: str | None = None
    euid: int = field(default_factory=os.geteuid)
    ensure_model: Callable[[str], Any] = _ensure_model
    model_present: Callable[[str], bool | None] = _model_present
    language: str | None = None  # override; else settings voice.language
    voice_engine: str | None = None

    def run(self, argv: Sequence[str], timeout: float = 15) -> RunResult:
        return self.runner(argv, timeout)

    @property
    def config_home(self) -> Path:
        x = self.env.get("XDG_CONFIG_HOME")
        return Path(x) if x else Path(self.env.get("HOME") or Path.home()) / ".config"

    @property
    def desktop(self) -> str:
        return detect_desktop(self.env)

    @property
    def pkg_manager(self) -> str:
        from swoopr.doctor import detect_pkg_manager

        return detect_pkg_manager(self.os_release)


def detect_desktop(env: dict[str, str]) -> str:
    """'gnome' | 'kde' | 'other' from XDG_CURRENT_DESKTOP (colon separated list)."""
    parts = env.get("XDG_CURRENT_DESKTOP", "").lower().replace(";", ":").split(":")
    if any(p in ("gnome", "unity", "budgie", "pantheon", "ubuntu") for p in parts):
        return "gnome"
    if any(p in ("kde", "plasma") for p in parts):
        return "kde"
    return "other"


@dataclass
class Status:
    state: State
    detail: str = ""
    note: str = ""  # e.g. "consent_on_first_use"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Result:
    ok: bool
    state: str  # enabled | disabled | unavailable | declined
    message: str = ""
    details: str = ""  # hidden manual command, shown only on request
    needs_logout: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Action:
    cap_id: str
    op: str
    kind: Literal["user", "root"]
    commands: list[list[str]] = field(default_factory=list)  # root only

    def to_dict(self) -> dict:
        return asdict(self)


class UI(Protocol):
    def progress(self, msg: str) -> None: ...


class NullUI:
    def progress(self, msg: str) -> None:
        pass


class Capability:
    id = ""
    title = ""
    why = ""
    required = False
    default_on = False
    needs_root = False
    needs_logout = False

    def check(self, ctx: Ctx) -> Status:
        raise NotImplementedError

    def root_commands(self, ctx: Ctx, op: str) -> list[list[str]]:
        """Commands needing root for ``op`` (empty if none are needed right now)."""
        return []

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        """User-level work for ``op`` (also the 'nothing to do' result for root caps)."""
        return Result(False, "unavailable", f"{op} is not supported for {self.id}")

    def enable(self, ctx: Ctx | None = None, ui: UI | None = None) -> Result:
        return apply(plan([self.id], ctx, "enable"), ctx, ui)[self.id]

    def disable(self, ctx: Ctx | None = None, ui: UI | None = None) -> Result:
        return apply(plan([self.id], ctx, "disable"), ctx, ui)[self.id]

    def info(self) -> dict:
        return {
            "id": self.id, "title": self.title, "why": self.why, "required": self.required,
            "default_on": self.default_on, "needs_root": self.needs_root,
            "needs_logout": self.needs_logout,
        }


def registry() -> dict[str, Capability]:
    from swoopr.setup.capabilities import CAPABILITIES

    return {c.id: c for c in CAPABILITIES}


def status_all(ctx: Ctx | None = None) -> list[dict]:
    ctx = ctx or Ctx()
    out = []
    for c in registry().values():
        try:
            st = c.check(ctx)
        except Exception as e:  # noqa: BLE001
            st = Status("unknown", f"check failed: {type(e).__name__}")
        out.append({**c.info(), "status": st.to_dict()})
    return out


def plan(selected_ids: Sequence[str], ctx: Ctx | None = None, op: str = "enable") -> list[Action]:
    """Pure: ordered actions for the selected capabilities (registry order, deduplicated)."""
    ctx = ctx or Ctx()
    reg = registry()
    unknown = [i for i in selected_ids if i not in reg]
    if unknown:
        raise ValueError(f"unknown capability: {', '.join(unknown)}")
    chosen = set(selected_ids)
    actions: list[Action] = []
    for cid, cap in reg.items():
        if cid not in chosen:
            continue
        cmds = cap.root_commands(ctx, op) if cap.needs_root else []
        actions.append(Action(cid, op, "root", cmds) if cmds else Action(cid, op, "user"))
    return actions


def root_script(actions: Sequence[Action]) -> str:
    lines = ["set -e"]
    for a in actions:
        if a.kind == "root":
            lines += [shlex.join(c) for c in a.commands]
    return "\n".join(lines)


def manual_command(actions: Sequence[Action]) -> str:
    cmds = [f"sudo {shlex.join(c)}" for a in actions if a.kind == "root" for c in a.commands]
    return " && ".join(cmds)


def apply(
    actions: Sequence[Action], ctx: Ctx | None = None, ui: UI | None = None
) -> dict[str, Result]:
    """Run user steps, then ALL root steps through a single pkexec prompt."""
    ctx = ctx or Ctx()
    ui = ui or NullUI()
    reg = registry()
    results: dict[str, Result] = {}
    for a in actions:
        if a.kind == "user":
            ui.progress(f"{reg[a.cap_id].title}...")
            try:
                results[a.cap_id] = reg[a.cap_id].user_step(ctx, a.op, ui)
            except Exception as e:  # noqa: BLE001
                results[a.cap_id] = Result(False, "unavailable", f"failed: {type(e).__name__}: {e}")
    root = [a for a in actions if a.kind == "root"]
    if root:
        res = _run_root(root, ctx, ui)
        for a in root:
            cap = reg[a.cap_id]
            r = Result(**res.to_dict())
            if res.ok:
                r.state = "enabled" if a.op == "enable" else "disabled"
                r.needs_logout = cap.needs_logout and a.op == "enable"
                r.message = f"{cap.title}: {'on' if a.op == 'enable' else 'off'}" + (
                    " (log out and back in once to finish)" if r.needs_logout else ""
                )
            results[a.cap_id] = r
    return results


def _run_root(root: list[Action], ctx: Ctx, ui: UI) -> Result:
    script = root_script(root)
    manual = manual_command(root)
    if ctx.euid == 0:
        argv = ["/bin/sh", "-c", script]
    elif ctx.which("pkexec"):
        argv = ["pkexec", "/bin/sh", "-c", script]
        ui.progress("Waiting for your system password prompt (asked once)...")
    else:
        return Result(False, "unavailable", "No graphical password prompt (pkexec) available.",
                      details=manual)
    r = ctx.run(argv, 300)
    if r.rc == 0:
        return Result(True, "enabled")
    if r.rc == 126 and argv[0] == "pkexec":
        return Result(False, "declined", "Password prompt dismissed; nothing was changed.",
                      details=manual)
    if r.rc == 127 and argv[0] == "pkexec":
        return Result(False, "unavailable", "No polkit agent is running to ask for a password.",
                      details=manual)
    return Result(False, "unavailable", f"Privileged step failed (exit {r.rc}).", details=manual)
