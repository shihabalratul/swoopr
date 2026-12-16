"""The built-in capabilities (what Swoopr needs from the desktop), one class each."""

from __future__ import annotations

import os
import shlex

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


class Autostart(Capability):
    id = "autostart"
    title = "Start with my desktop"
    why = "Has Swoopr ready in the background when you log in."

    def _file(self, ctx: Ctx):
        return ctx.config_home / "autostart" / "swoopr.desktop"

    def check(self, ctx: Ctx) -> Status:
        on = self._file(ctx).exists()
        return Status("enabled" if on else "disabled", str(self._file(ctx)))

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        f = self._file(ctx)
        if op == "disable":
            f.unlink(missing_ok=True)
            return Result(True, "disabled", "Swoopr will not start automatically.")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(
            "[Desktop Entry]\nType=Application\nName=Swoopr\n"
            "Comment=Voice-first desktop agent\nExec=swoopr listen\n"
            "X-GNOME-Autostart-enabled=true\nTerminal=false\n"
        )
        return Result(True, "enabled", "Swoopr will start when you log in.")


class Hotkey(Capability):
    id = "hotkey"
    title = "Global push-to-talk shortcut"
    why = "Lets you start talking to Swoopr from any app with one key."

    def check(self, ctx: Ctx) -> Status:
        return Status("unavailable", "global shortcuts arrive with the Swoopr app")

    def user_step(self, ctx: Ctx, op: str, ui: UI) -> Result:
        return Result(False, "unavailable",
                      "Global shortcuts come with the Swoopr app; not available yet.")


CAPABILITIES: list[Capability] = [
    Accessibility(), Input(), ScreenCapture(), Microphone(), VoiceModel(), Autostart(), Hotkey(),
]
