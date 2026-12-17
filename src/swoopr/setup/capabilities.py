"""The built-in capabilities (what Swoopr needs from the desktop), one class each."""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from swoopr.doctor import UINPUT_FIX
from swoopr.setup.core import UI, Capability, Ctx, Result, Status

UINPUT_RULE_PATH = "/etc/udev/rules.d/99-swoopr-uinput.rules"
UINPUT_RULE = 'KERNEL=="uinput", GROUP="input", MODE="0660", TAG+="uaccess"\n'
A11Y_SCHEMA = ("org.gnome.desktop.interface", "toolkit-accessibility")
PORTAL_DIR = "/usr/share/xdg-desktop-portal/portals"
_GDBUS_A11Y = ["gdbus", "call", "--session", "--dest", "org.a11y.Bus",
               "--object-path", "/org/a11y/bus"]

INSTALL = {
    "apt": ["apt-get", "install", "-y"],
    "dnf": ["dnf", "install", "-y"],
    "pacman": ["pacman", "-S", "--noconfirm", "--needed"],
    "zypper": ["zypper", "--non-interactive", "install"],
}
PORTAUDIO_PKG = {"apt": "libportaudio2", "dnf": "portaudio", "pacman": "portaudio",
                 "zypper": "portaudio"}


def _bus_answers(ctx: Ctx) -> bool | None:
    if not ctx.which("gdbus"):
        return None
    r = ctx.run(_GDBUS_A11Y + ["--method", "org.a11y.Bus.GetAddress"])
    return r.rc == 0


def _bus_flag(ctx: Ctx) -> bool | None:
    r = ctx.run(_GDBUS_A11Y + ["--method", "org.freedesktop.DBus.Properties.Get",
                               "org.a11y.Status", "IsEnabled"])
    if r.rc != 0:
        return None
    return "true" in r.stdout


def _set_bus_flag(ctx: Ctx, on: bool) -> bool:
    r = ctx.run(_GDBUS_A11Y + ["--method", "org.freedesktop.DBus.Properties.Set", "org.a11y.Status",
                               "IsEnabled", f"<{'true' if on else 'false'}>"])
    return r.rc == 0


def _kwrite(ctx: Ctx) -> str | None:
    return ctx.which("kwriteconfig6") or ctx.which("kwriteconfig5")


class Accessibility(Capability):
    id = "accessibility"
    title = "Read app windows (accessibility)"
    why = "Lets Swoopr read buttons and text in your apps, which is far faster than screenshots."
    required = True
    default_on = True

    def check(self, ctx: Ctx) -> Status:
        de = ctx.desktop
        if de == "gnome" and ctx.which("gsettings"):
            r = ctx.run(["gsettings", "get", *A11Y_SCHEMA])
            out = r.stdout.strip()
            if r.rc == 0 and out in ("true", "false"):
                return Status("enabled" if out == "true" else "disabled",
                              f"GNOME toolkit-accessibility={out}")
        if de == "kde" or de == "gnome":
            flag = _bus_flag(ctx) if ctx.which("gdbus") else None
            if flag is not None:
                return Status("enabled" if flag else "disabled", f"{de.upper()} AT-SPI IsEnabled")
        ans = _bus_answers(ctx)
        if ans is None:
            return Status("unknown", "cannot probe the AT-SPI bus (gdbus missing)")
        if ans:
            return Status("enabled", "AT-SPI bus is on")
        return Status("unavailable", "no AT-SPI bus; install at-spi2-core")

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        on = op == "enable"
        de = ctx.desktop
        done = False
        if de == "gnome" and ctx.which("gsettings"):
            done = ctx.run(["gsettings", "set", *A11Y_SCHEMA, "true" if on else "false"]).rc == 0
        elif de == "kde":
            kw = _kwrite(ctx)
            if kw:
                ctx.run([kw, "--file", "kaccessiblerc", "--group", "ScreenReader",
                         "--key", "Enabled", "true" if on else "false"])
            done = (_set_bus_flag(ctx, on) if ctx.which("gdbus") else False) or bool(kw)
        elif on:
            done = bool(_bus_answers(ctx))
            if ctx.which("gdbus"):
                _set_bus_flag(ctx, True)
        else:
            return Result(True, "enabled", "Accessibility is always on in this desktop.")
        if done:
            st = "enabled" if on else "disabled"
            return Result(True, st, f"Accessibility {'on' if on else 'off'}. "
                          "Apps started before this may need a restart.")
        manual = ("gsettings set org.gnome.desktop.interface toolkit-accessibility "
                  f"{'true' if on else 'false'}")
        return Result(False, "unavailable", "Could not change accessibility from here.",
                      details=manual)


class Input(Capability):
    id = "input"
    title = "Type and click for you"
    why = "Lets Swoopr press keys and click on Wayland, where apps cannot do it directly."
    required = True
    default_on = True
    needs_root = True
    needs_logout = True

    def check(self, ctx: Ctx) -> Status:
        rw = os.R_OK | os.W_OK
        if ctx.access("/dev/uinput", rw):
            return Status("enabled", "/dev/uinput is writable")
        rule = ctx.exists(UINPUT_RULE_PATH)
        if rule:
            return Status("disabled", "rule installed; log out and back in to apply")
        if not ctx.exists("/dev/uinput"):
            return Status("disabled", "uinput not loaded and no permission rule yet")
        return Status("disabled", "no permission to use /dev/uinput")

    def root_commands(self, ctx: Ctx, op: str) -> list[list[str]]:
        if op == "enable":
            write = f"printf %s {shlex.quote(UINPUT_RULE)} > {UINPUT_RULE_PATH}"
            return [["/bin/sh", "-c", write], ["modprobe", "uinput"],
                    ["udevadm", "control", "--reload"], ["udevadm", "trigger"]]
        return [["rm", "-f", UINPUT_RULE_PATH], ["udevadm", "control", "--reload"]]

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:  # pragma: no cover - always root
        return Result(False, "unavailable", UINPUT_FIX)


class ScreenCapture(Capability):
    id = "screen_capture"
    title = "See your screen"
    why = "Lets Swoopr look at a window when text alone is not enough. Your desktop asks first."
    required = True
    default_on = True
    needs_root = True  # only when the portal packages are missing

    def _backend_suffix(self, ctx: Ctx) -> str:
        de = ctx.desktop
        if de in ("gnome", "kde"):
            return "gnome" if de == "gnome" else "kde"
        cur = ctx.env.get("XDG_CURRENT_DESKTOP", "").lower()
        if "hyprland" in cur:
            return "hyprland"
        if "sway" in cur or "wlroots" in cur or "river" in cur:
            return "wlr"
        return "gtk"

    def check(self, ctx: Ctx) -> Status:
        base = ctx.exists("/usr/share/xdg-desktop-portal") or bool(ctx.which("xdg-desktop-portal"))
        if not base:
            return Status("disabled", "xdg-desktop-portal is not installed")
        suffix = self._backend_suffix(ctx)
        portals = ctx.listdir(PORTAL_DIR)
        have = [p for p in portals if p.endswith(".portal")]
        wanted = {suffix, "gtk", "wlr", "hyprland", "kde", "gnome"} if suffix in (
            "gtk", "wlr", "hyprland") else {suffix}
        if not any(p[:-7] in wanted for p in have):
            return Status("disabled", f"portal backend for {suffix} is not installed")
        if ctx.screen_approved():
            return Status("enabled", f"portal + {suffix} backend; screen sharing approved")
        return Status("enabled", f"portal + {suffix} backend installed",
                      note="consent_on_first_use")

    def root_commands(self, ctx: Ctx, op: str) -> list[list[str]]:
        if op != "enable" or self.check(ctx).state == "enabled":
            return []
        pm = ctx.pkg_manager
        backend = f"xdg-desktop-portal-{self._backend_suffix(ctx)}"
        return [INSTALL[pm] + ["xdg-desktop-portal", backend]]

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        if op == "disable":
            return Result(True, "disabled", "Swoopr will not request screen access.")
        if ctx.screen_approved():
            return Result(True, "enabled", "Screen sharing already approved.")
        ok, msg = ctx.approve_screen()  # the desktop's own share dialog, once
        if ok:
            return Result(True, "enabled", msg)
        return Result(False, "ask_later", f"Screen sharing not approved yet: {msg}")


class Microphone(Capability):
    id = "microphone"
    title = "Listen to your voice"
    why = "Needed for talking to Swoopr. Skip it if you only type."
    default_on = True
    needs_root = True  # only when PortAudio is missing

    def check(self, ctx: Ctx) -> Status:
        if not ctx.find_library("portaudio"):
            return Status("disabled", "PortAudio library is not installed")
        n = ctx.input_device_count()
        if n is None:
            return Status("enabled", "PortAudio present (audio devices not probed)")
        if n == 0:
            return Status("unavailable", "PortAudio present but no microphone found")
        return Status("enabled", f"PortAudio present, {n} input device(s)")

    def root_commands(self, ctx: Ctx, op: str) -> list[list[str]]:
        if op != "enable" or ctx.find_library("portaudio"):
            return []
        pm = ctx.pkg_manager
        return [INSTALL[pm] + [PORTAUDIO_PKG[pm]]]

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        if op == "disable":
            return Result(False, "unavailable", "Installed audio libraries are left in place.")
        st = self.check(ctx)
        return Result(st.state == "enabled", st.state, st.detail)


class VoiceModel(Capability):
    id = "voice_model"
    title = "Offline speech recognition"
    why = "Downloads a small speech model so voice works instantly and privately on your laptop."
    default_on = True

    def _lang(self, ctx: Ctx) -> str:
        if ctx.language:
            return ctx.language
        from swoopr import settings

        return str(settings.get("voice.language", "en"))

    def _engine(self, ctx: Ctx) -> str:
        if ctx.voice_engine:
            return ctx.voice_engine
        from swoopr import settings

        return str(settings.get("voice.engine", "local"))

    def check(self, ctx: Ctx) -> Status:
        lang = self._lang(ctx)
        if self._engine(ctx) == "cloud":
            return Status("enabled", "cloud speech recognition; no local model needed")
        present = ctx.model_present(lang)
        if present is None:
            return Status("unknown", f"cannot tell if the '{lang}' model is downloaded")
        return Status("enabled" if present else "disabled",
                      f"'{lang}' model {'ready' if present else 'not downloaded yet'}")

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        if op == "disable":
            return Result(False, "unavailable", "Downloaded models are kept (small).")
        lang = self._lang(ctx)
        ui.progress(f"Downloading the '{lang}' speech model...")
        try:
            c = ctx.ensure_model(lang)
        except Exception as e:  # noqa: BLE001
            return Result(False, "unavailable", f"Download failed: {type(e).__name__}",
                          details=f"python -c \"from swoopr.voice.registry import ensure_model; "
                          f"ensure_model('{lang}')\"")
        name = getattr(c, "model", "") or lang
        return Result(True, "enabled", f"Speech model ready ({name}).")


def _swoopr_dir(ctx: Ctx) -> Path:
    d = ctx.env.get("SWOOPR_CONFIG_DIR")
    return Path(d) if d else ctx.config_home / "swoopr"


def _data_home(ctx: Ctx) -> Path:
    x = ctx.env.get("XDG_DATA_HOME")
    return Path(x) if x else Path(ctx.env.get("HOME") or Path.home()) / ".local" / "share"


def _icon_path(ctx: Ctx) -> Path:
    return _data_home(ctx) / "icons" / "hicolor" / "scalable" / "apps" / "swoopr.svg"


def _wake_script(ctx: Ctx) -> Path:
    from swoopr.setup.launcher import start_command, write_wake_script

    return write_wake_script(_swoopr_dir(ctx), start_command(ctx.env), str(_icon_path(ctx)))


class AppIcon(Capability):
    """Swoopr in the app list. Opening it is the only way Swoopr starts: it never starts at
    login or from the shortcut, and its "Quit Swoopr" action stops it."""

    id = "app_icon"
    title = "Swoopr in my app list"
    why = "Open Swoopr from its icon when you want it. Right-click the icon to quit it."
    default_on = True

    def _file(self, ctx: Ctx) -> Path:
        return _data_home(ctx) / "applications" / "swoopr.desktop"

    def check(self, ctx: Ctx) -> Status:
        on = self._file(ctx).exists()
        return Status("enabled" if on else "disabled", str(self._file(ctx)))

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        from swoopr.setup.launcher import menu_entry, write_icon

        f = self._file(ctx)
        # Older versions could start Swoopr at login; it now runs only when opened.
        (ctx.config_home / "autostart" / "swoopr.desktop").unlink(missing_ok=True)
        if op == "disable":
            f.unlink(missing_ok=True)
            _icon_path(ctx).unlink(missing_ok=True)
            return Result(True, "disabled", "Swoopr removed from your app list.")
        icon = write_icon(_data_home(ctx))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(menu_entry(_wake_script(ctx), str(icon)))
        return Result(True, "enabled", "Open Swoopr from your app list to start it.")


MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
KB_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/swoopr/"


class Hotkey(Capability):
    id = "hotkey"
    title = "Talk shortcut (Super+/)"
    why = "Once Swoopr is open, press it from any app, then say what you want."

    def _binding(self, ctx: Ctx) -> str:
        from swoopr.setup.launcher import DEFAULT_HOTKEY

        return ctx.env.get("SWOOPR_HOTKEY") or DEFAULT_HOTKEY

    def _list(self, ctx: Ctx) -> list[str] | None:
        from swoopr.setup.launcher import host

        r = ctx.run(host(["gsettings", "get", MEDIA_KEYS, "custom-keybindings"], ctx.env))
        if r.rc != 0:
            return None
        txt = r.stdout.strip().removeprefix("@as").strip()
        return [x.strip().strip("'\"") for x in txt.strip("[]").split(",") if x.strip()]

    def check(self, ctx: Ctx) -> Status:
        if ctx.desktop != "gnome":
            return Status("unavailable", "automatic shortcut setup is GNOME-only for now")
        cur = self._list(ctx)
        if cur is None:
            return Status("unavailable", "cannot read GNOME shortcuts")
        return Status("enabled" if KB_PATH in cur else "disabled", self._binding(ctx))

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        from swoopr.setup.launcher import host, wake_command

        if ctx.desktop != "gnome":
            return Result(False, "unavailable",
                          "Automatic shortcut setup is GNOME-only for now. Click the lip instead.")
        cur = self._list(ctx)
        if cur is None:
            return Result(False, "failed", "Could not read GNOME shortcuts.")
        rel = f"{MEDIA_KEYS}.custom-keybinding:{KB_PATH}"
        if op == "disable":
            new = [x for x in cur if x != KB_PATH]
            ctx.run(host(["gsettings", "set", MEDIA_KEYS, "custom-keybindings", str(new)], ctx.env))
            return Result(True, "disabled", "Shortcut removed.")
        script = _wake_script(ctx)
        steps = [
            ["gsettings", "set", rel, "name", "Swoopr: talk"],
            ["gsettings", "set", rel, "command", wake_command(script)],
            ["gsettings", "set", rel, "binding", self._binding(ctx)],
        ]
        if KB_PATH not in cur:
            steps.append(["gsettings", "set", MEDIA_KEYS, "custom-keybindings",
                          str([*cur, KB_PATH])])
        for argv in steps:
            r = ctx.run(host(argv, ctx.env))
            if r.rc != 0:
                return Result(False, "failed",
                              f"Could not set the shortcut: {r.stderr.strip()[:120]}")
        key = self._binding(ctx).replace("<Super>", "Super+").replace("slash", "/")
        return Result(True, "enabled", f"Press {key} anywhere, then speak.")


WINDOW_EXT = "computer-use-linux@avifenesh.dev"


class WindowHelper(Capability):
    """GNOME only: a small GNOME Shell extension that tells Swoopr exactly which windows are open
    and which one is in front, and brings a window forward on request. GNOME on Wayland gives
    other programs neither. Installed into the user's own extensions folder (no password)."""

    id = "window_helper"
    title = "Switch between windows exactly"
    why = ("Lets Swoopr see every open window and bring the right one forward at once "
           "(GNOME needs a small helper for this).")
    default_on = True
    needs_logout = True

    def _info(self, ctx: Ctx) -> str | None:
        from swoopr.setup.launcher import host

        r = ctx.run(host(["gnome-extensions", "info", WINDOW_EXT], ctx.env))
        return r.stdout if r.rc == 0 else None

    def _enabled_list(self, ctx: Ctx) -> list[str] | None:
        from swoopr.setup.launcher import host

        r = ctx.run(host(["gsettings", "get", "org.gnome.shell", "enabled-extensions"], ctx.env))
        if r.rc != 0:
            return None
        txt = r.stdout.strip().removeprefix("@as").strip()
        return [x.strip().strip("'\"") for x in txt.strip("[]").split(",") if x.strip()]

    def _set_enabled(self, ctx: Ctx, on: bool) -> bool:
        """GNOME's own on-list: works before the shell has loaded the extension (a new one is
        only picked up at the next login on Wayland), where `gnome-extensions enable` cannot."""
        from swoopr.setup.launcher import host

        cur = self._enabled_list(ctx)
        if cur is None:
            return False
        new = ([*cur, WINDOW_EXT] if WINDOW_EXT not in cur else cur) if on else \
            [x for x in cur if x != WINDOW_EXT]
        if new == cur:
            return True
        return ctx.run(host(["gsettings", "set", "org.gnome.shell", "enabled-extensions",
                             str(new)], ctx.env)).rc == 0

    def check(self, ctx: Ctx) -> Status:
        if ctx.desktop != "gnome":
            return Status("unavailable", "only needed on GNOME; other desktops share this already")
        info = self._info(ctx)
        if info is None:
            if WINDOW_EXT in (self._enabled_list(ctx) or []):
                return Status("disabled", "installed; starts after you log out and back in")
            return Status("disabled", "not installed")
        fields = {k.strip().lower(): v.strip().lower() for k, _, v in
                  (ln.partition(":") for ln in info.splitlines()) if v}
        if fields.get("state") == "active":
            return Status("enabled", "running")
        if fields.get("enabled") == "yes":
            return Status("disabled", "installed; starts after you log out and back in")
        return Status("disabled", "installed but turned off")

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        from swoopr.setup.launcher import host

        if ctx.desktop != "gnome":
            return Result(True, "unavailable", "Not needed on this desktop.")
        if op == "disable":
            ctx.run(host(["gnome-extensions", "disable", WINDOW_EXT], ctx.env))
            self._set_enabled(ctx, False)
            return Result(True, "disabled", "Window helper turned off.")
        ui.progress("Installing the window helper")
        ok, msg, _relog = ctx.install_window_helper()
        if not ok:
            return Result(False, "failed", "Could not install the window helper.", details=msg)
        ctx.run(host(["gnome-extensions", "enable", WINDOW_EXT], ctx.env))
        if not self._set_enabled(ctx, True):
            return Result(False, "failed", "Installed the window helper but could not turn it on.")
        st = self.check(ctx)
        if st.state == "enabled":
            return Result(True, "enabled", "Window helper is on.")
        return Result(True, "enabled", "Window helper installed. It starts the next time you "
                      "log in.", needs_logout=True)


CAPABILITIES: list[Capability] = [
    Accessibility(), Input(), ScreenCapture(), Microphone(), VoiceModel(), AppIcon(), Hotkey(),
    WindowHelper(),
]
