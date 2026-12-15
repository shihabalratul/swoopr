"""Readiness checks with per-distro fix commands. Never prints secret values."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

PKGS: dict[str, dict[str, str]] = {
    "apt": {
        "gi": "sudo apt install python3-gi gir1.2-atspi-2.0 at-spi2-core",
        "atspi": "sudo apt install at-spi2-core gir1.2-atspi-2.0",
        "mic": "sudo apt install libportaudio2 pipewire-audio",
        "portal": "sudo apt install xdg-desktop-portal xdg-desktop-portal-gnome",
    },
    "dnf": {
        "gi": "sudo dnf install python3-gobject-base at-spi2-core",
        "atspi": "sudo dnf install at-spi2-core",
        "mic": "sudo dnf install portaudio pipewire",
        "portal": "sudo dnf install xdg-desktop-portal xdg-desktop-portal-gnome",
    },
    "pacman": {
        "gi": "sudo pacman -S python-gobject at-spi2-core",
        "atspi": "sudo pacman -S at-spi2-core",
        "mic": "sudo pacman -S portaudio pipewire",
        "portal": "sudo pacman -S xdg-desktop-portal xdg-desktop-portal-gnome",
    },
    "zypper": {
        "gi": "sudo zypper install python3-gobject typelib-1_0-Atspi-2_0 at-spi2-core",
        "atspi": "sudo zypper install at-spi2-core typelib-1_0-Atspi-2_0",
        "mic": "sudo zypper install portaudio pipewire",
        "portal": "sudo zypper install xdg-desktop-portal xdg-desktop-portal-gnome",
    },
}
UINPUT_FIX = (
    'echo \'KERNEL=="uinput", GROUP="input", MODE="0660", TAG+="uaccess"\' | '
    "sudo tee /etc/udev/rules.d/99-swoopr-uinput.rules && "
    "sudo udevadm control --reload && sudo udevadm trigger  # then log out and in"
)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""
    required: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


def detect_pkg_manager(os_release: str | None = None) -> str:
    """Map /etc/os-release ID / ID_LIKE to apt|dnf|pacman|zypper (default apt)."""
    if os_release is None:
        try:
            os_release = Path("/etc/os-release").read_text()
        except OSError:
            os_release = ""
    ids: list[str] = []
    for line in os_release.splitlines():
        k, _, v = line.partition("=")
        if k in ("ID", "ID_LIKE"):
            ids += v.strip().strip('"').lower().split()
    table = {
        "debian": "apt", "ubuntu": "apt", "linuxmint": "apt", "pop": "apt",
        "fedora": "dnf", "rhel": "dnf", "centos": "dnf", "rocky": "dnf", "almalinux": "dnf",
        "arch": "pacman", "manjaro": "pacman", "endeavouros": "pacman", "cachyos": "pacman",
        "opensuse": "zypper", "suse": "zypper", "opensuse-tumbleweed": "zypper",
        "opensuse-leap": "zypper", "sles": "zypper",
    }
    for i in ids:
        if i in table:
            return table[i]
    return "apt"


def _fix(pm: str, key: str) -> str:
    return PKGS[pm][key]


def check_session() -> Check:
    st = os.environ.get("XDG_SESSION_TYPE", "")
    wl, dp = os.environ.get("WAYLAND_DISPLAY"), os.environ.get("DISPLAY")
    kind = st or ("wayland" if wl else "x11" if dp else "")
    ok = bool(wl or dp)
    de = os.environ.get("XDG_CURRENT_DESKTOP", "?")
    return Check(
        "session", ok, f"type={kind or 'unknown'} desktop={de} wayland={bool(wl)} x11={bool(dp)}",
        "" if ok else "No display found. Run inside a graphical login session "
        "(set DISPLAY / WAYLAND_DISPLAY, or forward them to the MCP host).",
    )


def check_gi(pm: str) -> Check:
    from swoopr._sysgi import ensure_gi

    ensure_gi()
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # noqa: F401
    except ImportError:
        return Check("python-gi", False, "PyGObject not importable", _fix(pm, "gi"))
    except ValueError:
        return Check("python-gi", False, "Atspi-2.0 typelib missing", _fix(pm, "atspi"))
    return Check("python-gi", True, "gi + Atspi-2.0 available")


def check_atspi_bus(pm: str) -> Check:
    bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if not bus:
        return Check("atspi-bus", False, "no DBUS_SESSION_BUS_ADDRESS",
                     "Run inside your desktop session or forward DBUS_SESSION_BUS_ADDRESS.")
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        n = Atspi.get_desktop(0).get_child_count()
        return Check("atspi-bus", n > 0, f"{n} accessible apps on the bus",
                     "" if n > 0 else "Bus up but no apps: enable toolkit accessibility "
                     "(see toolkit-accessibility) and restart apps.")
    except Exception as e:  # noqa: BLE001
        return Check("atspi-bus", False, f"AT-SPI unreachable: {type(e).__name__}",
                     _fix(pm, "atspi"))


def check_toolkit_a11y() -> Check:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    cmd = shutil.which("gsettings")
    if cmd and ("gnome" in desktop or not desktop):
        try:
            out = subprocess.run(
                [cmd, "get", "org.gnome.desktop.interface", "toolkit-accessibility"],
                capture_output=True, text=True, timeout=3,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        if out == "true":
            return Check("toolkit-accessibility", True, "enabled (gsettings)", required=False)
        if out == "false":
            return Check(
                "toolkit-accessibility", False, "disabled",
                "gsettings set org.gnome.desktop.interface toolkit-accessibility true",
                required=False,
            )
    return Check("toolkit-accessibility", True, "not checkable here (non-GNOME); "
                 "if apps are invisible set GTK_A11Y=atspi QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1",
                 required=False)


def find_cul() -> str | None:
    env = os.environ.get("SWOOPR_CUL_BIN")
    if env and os.access(env, os.X_OK):
        return env
    w = shutil.which("computer-use-linux")
    if w:
        return w
    try:
        from swoopr.config import DATA_DIR

        p = DATA_DIR / "bin" / "computer-use-linux"
        if os.access(p, os.X_OK):
            return str(p)
    except Exception:  # noqa: BLE001
        pass
    return None


def check_cul() -> Check:
    p = find_cul()
    if p:
        return Check("cul-binary", True, p, required=False)
    return Check("cul-binary", False, "computer-use-linux not found (AT-SPI fallback will be used)",
                 "Set SWOOPR_CUL_BIN=/path/to/computer-use-linux or put it on PATH.",
                 required=False)


def check_input(pm: str) -> Check:
    routes = []
    if os.access("/dev/uinput", os.W_OK):
        routes.append("uinput")
    for t in ("wtype", "ydotool", "xdotool"):
        if shutil.which(t):
            routes.append(t)
    if (shutil.which("busctl") or shutil.which("gdbus")) and (
        Path("/usr/share/xdg-desktop-portal").exists() or shutil.which("xdg-desktop-portal")
    ):
        routes.append("portal")
    ok = bool(routes)
    return Check("input-route", ok, "routes: " + (", ".join(routes) or "none"),
                 "" if ok else f"{UINPUT_FIX}\n  or: {_fix(pm, 'portal')}")


def check_api_key() -> Check:
    try:
        from swoopr.config import ModelConfig, load_env

        load_env()
        cfg = ModelConfig.from_env("planner")
    except Exception as e:  # noqa: BLE001
        return Check("api-key", False, f"config error: {type(e).__name__}")
    if cfg.api_key:
        return Check("api-key", True, f"present (model={cfg.model or 'unset'})")
    return Check("api-key", False, "no API key found",
                 "export SWOOPR_API_KEY=... (or OPENROUTER_API_KEY etc.) or put it in .env",
                 required=False)


def check_mic(pm: str) -> Check:
    try:
        import sounddevice as sd  # type: ignore[import-not-found]

        devs = [d for d in sd.query_devices() if d.get("max_input_channels", 0) > 0]
        return Check("microphone", bool(devs), f"{len(devs)} input device(s)",
                     "" if devs else "Plug in or enable a microphone.", required=False)
    except Exception:  # noqa: BLE001
        pass
    if shutil.which("pactl") or shutil.which("arecord"):
        return Check("microphone", True, "audio tools present (install swoopr[voice] for capture)",
                     required=False)
    return Check("microphone", False, "no audio stack detected", _fix(pm, "mic"), required=False)


def run_checks() -> list[Check]:
    pm = detect_pkg_manager()
    return [
        check_session(), check_gi(pm), check_atspi_bus(pm), check_toolkit_a11y(),
        check_cul(), check_input(pm), check_api_key(), check_mic(pm),
    ]


def format_report(checks: list[Check]) -> str:
    lines = []
    for c in checks:
        mark = "ok  " if c.ok else ("FAIL" if c.required else "warn")
        lines.append(f"[{mark}] {c.name}: {c.detail}")
        if not c.ok and c.fix:
            lines.append(f"       fix: {c.fix}")
    return "\n".join(lines)


def exit_code(checks: list[Check]) -> int:
    return 0 if all(c.ok or not c.required for c in checks) else 1


def main() -> int:
    checks = run_checks()
    print(format_report(checks))
    return exit_code(checks)
