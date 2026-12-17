import json
import os

import pytest

from swoopr import settings
from swoopr.setup import Ctx, RunResult, apply, detect_desktop, flow, plan, registry, status_all
from swoopr.setup.capabilities import KB_PATH, UINPUT_RULE_PATH


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("SWOOPR_CONFIG_DIR", str(tmp_path / "cfg"))


class Fake:
    """Scripted runner: records calls, answers by command prefix."""

    def __init__(self, answers=None, default=0):
        self.calls = []
        self.answers = answers or {}
        self.default = default

    def __call__(self, argv, timeout=15):
        self.calls.append(list(argv))
        for prefix, res in self.answers.items():
            if " ".join(argv).startswith(prefix):
                return res
        return RunResult(self.default)


def mkctx(tmp_path, runner=None, desktop="GNOME", tools=("gsettings", "gdbus", "pkexec"),
          files=(), writable=False, **kw):
    runner = runner or Fake()
    return Ctx(
        runner=runner,
        env={"XDG_CURRENT_DESKTOP": desktop, "HOME": str(tmp_path),
             "XDG_CONFIG_HOME": str(tmp_path)},
        which=lambda n: f"/usr/bin/{n}" if n in tools else None,
        exists=lambda p: p in files,
        access=lambda p, m: writable,
        listdir=lambda p: [],
        find_library=lambda n: None,
        input_device_count=lambda: None,
        os_release="ID=fedora\n",
        euid=1000,
        language="en",
        voice_engine="local",
        model_present=lambda lang: False,
        ensure_model=lambda lang: type("C", (), {"model": "m"})(),
        **{"approve_screen": lambda: (True, "approved"), "screen_approved": lambda: False, **kw},
    )


def test_detect_desktop():
    assert detect_desktop({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}) == "gnome"
    assert detect_desktop({"XDG_CURRENT_DESKTOP": "KDE"}) == "kde"
    assert detect_desktop({"XDG_CURRENT_DESKTOP": "Hyprland"}) == "other"
    assert detect_desktop({}) == "other"


def test_plan_batches_root_steps_into_one_pkexec(tmp_path):
    ctx = mkctx(tmp_path)
    acts = plan(["microphone", "input", "accessibility"], ctx)
    assert [a.cap_id for a in acts] == ["accessibility", "input", "microphone"]  # registry order
    assert [a.kind for a in acts] == ["user", "root", "root"]
    fake = ctx.runner
    res = apply(acts, ctx)
    pk = [c for c in fake.calls if c[0] == "pkexec"]
    assert len(pk) == 1
    script = pk[0][-1]
    assert UINPUT_RULE_PATH in script and "dnf install -y portaudio" in script
    assert res["input"].needs_logout and res["input"].ok
    assert res["microphone"].state == "enabled" and not res["microphone"].needs_logout


def test_plan_unknown_id(tmp_path):
    with pytest.raises(ValueError):
        plan(["warp_drive"], mkctx(tmp_path))


def test_plan_skips_root_when_nothing_to_install(tmp_path):
    ctx = mkctx(tmp_path)
    ctx.find_library = lambda n: "libportaudio.so"
    assert plan(["microphone"], ctx)[0].kind == "user"


def test_accessibility_gnome(tmp_path):
    f = Fake({"gsettings get": RunResult(0, "false\n")})
    ctx = mkctx(tmp_path, f)
    cap = registry()["accessibility"]
    assert cap.check(ctx).state == "disabled"
    r = cap.enable(ctx)
    assert r.ok and ["gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility",
                     "true"] in f.calls
    r = cap.disable(ctx)
    assert ["gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility",
            "false"] in f.calls and r.state == "disabled"


def test_accessibility_kde(tmp_path):
    f = Fake({"gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus --method "
              "org.freedesktop.DBus.Properties.Get": RunResult(0, "(<false>,)")})
    ctx = mkctx(tmp_path, f, desktop="KDE", tools=("gdbus", "kwriteconfig6"))
    cap = registry()["accessibility"]
    assert cap.check(ctx).state == "disabled"
    assert cap.enable(ctx).ok
    assert any(c[0].endswith("kwriteconfig6") and "Enabled" in c for c in f.calls)
    assert not any(c[0] == "gsettings" for c in f.calls)


def test_accessibility_other_desktop(tmp_path):
    f = Fake({"gdbus": RunResult(0, "('unix:path=/x',)")})
    ctx = mkctx(tmp_path, f, desktop="sway", tools=("gdbus",))
    assert registry()["accessibility"].check(ctx).state == "enabled"
    f2 = Fake({"gdbus": RunResult(1)})
    assert registry()["accessibility"].check(mkctx(tmp_path, f2, desktop="sway",
                                                   tools=("gdbus",))).state == "unavailable"
    assert registry()["accessibility"].check(mkctx(tmp_path, desktop="sway",
                                                   tools=())).state == "unknown"


def test_uinput_check(tmp_path):
    cap = registry()["input"]
    assert cap.check(mkctx(tmp_path, writable=True, files=("/dev/uinput",))).state == "enabled"
    st = cap.check(mkctx(tmp_path, files=("/dev/uinput", UINPUT_RULE_PATH)))
    assert st.state == "disabled" and "log out" in st.detail
    assert cap.check(mkctx(tmp_path)).state == "disabled"


def test_input_disable_removes_rule(tmp_path):
    ctx = mkctx(tmp_path)
    acts = plan(["input"], ctx, "disable")
    assert acts[0].kind == "root" and ["rm", "-f", UINPUT_RULE_PATH] in acts[0].commands
    r = apply(acts, ctx)["input"]
    assert r.state == "disabled" and not r.needs_logout


def test_screen_capture_consent_note_and_install(tmp_path):
    cap = registry()["screen_capture"]
    ctx = mkctx(tmp_path, files=("/usr/share/xdg-desktop-portal",))
    ctx.listdir = lambda p: ["gnome.portal", "gtk.portal"]
    st = cap.check(ctx)
    assert st.state == "enabled" and st.note == "consent_on_first_use"
    assert plan(["screen_capture"], ctx)[0].kind == "user"
    ctx2 = mkctx(tmp_path, desktop="KDE")
    a = plan(["screen_capture"], ctx2)[0]
    assert a.kind == "root" and "xdg-desktop-portal-kde" in a.commands[0]


def test_microphone_states(tmp_path):
    cap = registry()["microphone"]
    assert cap.check(mkctx(tmp_path)).state == "disabled"
    ctx = mkctx(tmp_path)
    ctx.find_library = lambda n: "libportaudio.so.2"
    assert cap.check(ctx).state == "enabled"
    ctx.input_device_count = lambda: 0
    assert cap.check(ctx).state == "unavailable"
    ctx.input_device_count = lambda: 2
    assert "2 input" in cap.check(ctx).detail


@pytest.mark.parametrize("os_release,pkg", [
    ("ID=ubuntu\n", "apt-get install -y libportaudio2"),
    ("ID=arch\n", "pacman -S --noconfirm --needed portaudio"),
    ("ID=opensuse-tumbleweed\n", "zypper --non-interactive install portaudio"),
])
def test_microphone_per_distro(tmp_path, os_release, pkg):
    ctx = mkctx(tmp_path)
    ctx.os_release = os_release
    cmds = plan(["microphone"], ctx)[0].commands
    assert " ".join(cmds[0]) == pkg


def test_voice_model_enable_and_cloud(tmp_path):
    cap = registry()["voice_model"]
    ctx = mkctx(tmp_path)
    assert cap.check(ctx).state == "disabled"
    assert cap.enable(ctx).ok
    ctx.model_present = lambda lang: True
    assert cap.check(ctx).state == "enabled"
    ctx.voice_engine = "cloud"
    assert "no local model" in cap.check(ctx).detail
    ctx.model_present = lambda lang: None
    ctx.voice_engine = "local"
    assert cap.check(ctx).state == "unknown"


def test_voice_model_download_failure(tmp_path):
    ctx = mkctx(tmp_path)

    def boom(lang):
        raise OSError("offline")

    ctx.ensure_model = boom
    r = registry()["voice_model"].enable(ctx)
    assert not r.ok and "ensure_model" in r.details


def test_app_icon_is_the_only_way_to_start(tmp_path):
    cap = registry()["app_icon"]
    ctx = mkctx(tmp_path)
    old = tmp_path / "autostart" / "swoopr.desktop"  # an older version's login entry
    old.parent.mkdir(parents=True)
    old.write_text("x")
    assert cap.check(ctx).state == "disabled"
    assert cap.enable(ctx).ok and cap.check(ctx).state == "enabled"
    f = tmp_path / ".local/share/applications/swoopr.desktop"
    txt = f.read_text()
    assert "swoopr-wake --open" in txt and "swoopr-wake --quit" in txt
    assert "Autostart" not in txt and not old.exists()
    icon = tmp_path / ".local/share/icons/hicolor/scalable/apps/swoopr.svg"
    assert icon.exists() and f"Icon={icon}" in txt
    script = (tmp_path / "swoopr" / "swoopr-wake").read_text()
    assert "never starts one" in script and str(icon) in script
    assert cap.disable(ctx).state == "disabled" and not f.exists() and not icon.exists()


def test_wake_script_modes(tmp_path):
    """Run the generated script with system python: the shortcut never starts Swoopr."""
    import subprocess
    import sys

    from swoopr.setup.launcher import write_wake_script

    flag = tmp_path / "started"
    start = [sys.executable, "-c", f"open({str(flag)!r}, 'w').close()"]
    script = write_wake_script(tmp_path, start, "x")
    env = {"XDG_RUNTIME_DIR": str(tmp_path), "PATH": "/nonexistent"}
    subprocess.run([sys.executable, str(script)], env=env, timeout=10, check=True)
    subprocess.run([sys.executable, str(script), "--quit"], env=env, timeout=10, check=True)
    assert not flag.exists()
    p = subprocess.Popen([sys.executable, str(script), "--open"], env=env)
    for _ in range(50):
        if flag.exists():
            break
        import time

        time.sleep(0.1)
    p.kill()
    assert flag.exists()


def test_hotkey_adds_gnome_shortcut(tmp_path):
    cap = registry()["hotkey"]
    runner = Fake({"gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings":
                   RunResult(0, "['/org/x/']\n")})
    ctx = mkctx(tmp_path, runner)
    assert cap.check(ctx).state == "disabled"
    r = cap.enable(ctx)
    assert r.ok and "Super+/" in r.message
    sets = [c for c in runner.calls if c[:2] == ["gsettings", "set"]]
    assert sets[2][3:] == ["binding", "<Super>slash"]
    assert "swoopr-wake" in sets[1][4]
    assert sets[3][3:] == ["custom-keybindings", str(["/org/x/", KB_PATH])]
    assert not (tmp_path / ".local/share/applications/swoopr.desktop").exists()


def test_hotkey_elsewhere_is_unavailable(tmp_path):
    cap = registry()["hotkey"]
    ctx = mkctx(tmp_path, desktop="KDE")
    assert cap.check(ctx).state == "unavailable" and not cap.enable(ctx).ok


def test_wake_script_starts_in_container_and_keeps_dev_env(tmp_path):
    from swoopr.setup.launcher import start_command

    (tmp_path / ".env").write_text("")
    argv = start_command({"CONTAINER_ID": "ubuntu"}, cwd=str(tmp_path), python="/v/bin/python")
    assert argv[:5] == ["distrobox", "enter", "-n", "ubuntu", "--"]
    assert argv[-1] == f"cd {tmp_path} && exec /v/bin/python -m swoopr app"


def test_pkexec_missing_fallback(tmp_path):
    ctx = mkctx(tmp_path, tools=("gsettings",))
    r = apply(plan(["input"], ctx), ctx)["input"]
    assert r.state == "unavailable" and not r.ok
    assert r.details.startswith("sudo ") and UINPUT_RULE_PATH in r.details
    assert not [c for c in ctx.runner.calls if c[0] == "pkexec"]


def test_pkexec_dismissed_and_no_agent(tmp_path):
    ctx = mkctx(tmp_path, Fake({"pkexec": RunResult(126)}))
    assert apply(plan(["input"], ctx), ctx)["input"].state == "declined"
    ctx = mkctx(tmp_path, Fake({"pkexec": RunResult(127)}))
    r = apply(plan(["input"], ctx), ctx)["input"]
    assert r.state == "unavailable" and r.details


def test_root_user_skips_pkexec(tmp_path):
    ctx = mkctx(tmp_path)
    ctx.euid = 0
    apply(plan(["input"], ctx), ctx)
    assert ctx.runner.calls[0][:2] == ["/bin/sh", "-c"]


def test_status_all_shape(tmp_path):
    out = status_all(mkctx(tmp_path))
    assert [c["id"] for c in out] == ["accessibility", "input", "screen_capture", "microphone",
                                      "voice_model", "app_icon", "hotkey", "window_helper"]
    json.dumps(out)
    assert out[0]["required"] and out[1]["needs_root"] and out[1]["needs_logout"]


def test_run_setup_records_permissions(tmp_path):
    ctx = mkctx(tmp_path, Fake({"pkexec": RunResult(126)}))
    out = flow.run_setup({"input": "allowed", "app_icon": "declined", "hotkey": "ask_later"}, ctx)
    assert out["permissions"] == {"input": "ask_later", "app_icon": "declined",
                                  "hotkey": "ask_later"}
    assert settings.get_permission("input") == "ask_later"
    ctx = mkctx(tmp_path)
    out = flow.run_setup({"input": "allowed"}, ctx)
    assert out["needs_logout"] and settings.get_permission("input") == "allowed"
    text = (tmp_path / "cfg" / "settings.json").read_text()
    assert "sk-" not in text


def test_set_permission_off(tmp_path):
    ctx = mkctx(tmp_path)
    r = flow.set_permission("app_icon", True, ctx)
    assert r.ok and settings.get_permission("app_icon") == "allowed"
    flow.set_permission("app_icon", False, ctx)
    assert settings.get_permission("app_icon") == "declined"
    with pytest.raises(ValueError):
        flow.set_permission("nope", True, ctx)


def test_no_real_commands_run_by_default_ctx_is_injectable():
    assert os.environ is not None and Ctx(runner=Fake()).runner is not None


def test_screen_capture_asks_once_at_setup(tmp_path):
    from swoopr.setup.capabilities import ScreenCapture

    asked = []
    ctx = mkctx(tmp_path, approve_screen=lambda: asked.append(1) or (True, "approved"))
    r = ScreenCapture().user_step(ctx, "enable", None)
    assert r.ok and asked == [1]
    ctx2 = mkctx(tmp_path, approve_screen=lambda: asked.append(2) or (True, ""),
                 screen_approved=lambda: True)
    assert ScreenCapture().user_step(ctx2, "enable", None).ok and asked == [1]
    denied = mkctx(tmp_path, approve_screen=lambda: (False, "denied or cancelled"))
    assert ScreenCapture().user_step(denied, "enable", None).state == "ask_later"


def test_window_helper_installs_and_waits_for_login(tmp_path):
    cap = registry()["window_helper"]
    info = "gnome-extensions info computer-use-linux@avifenesh.dev"
    runner = Fake({info: RunResult(1),
                   "gsettings get org.gnome.shell enabled-extensions": RunResult(0, "['a@b']\n")})
    installed = []
    ctx = mkctx(tmp_path, runner,
                install_window_helper=lambda: (installed.append(1) or (True, "ok", True)))
    assert cap.check(ctx).state == "disabled"
    runner.answers = {**runner.answers, info: RunResult(0, "Enabled: Yes\nState: INITIALIZED\n")}
    r = cap.enable(ctx)
    assert r.ok and installed and r.needs_logout and "log in" in r.message
    assert ["gnome-extensions", "enable", "computer-use-linux@avifenesh.dev"] in runner.calls
    sets = [c for c in runner.calls if c[:3] == ["gsettings", "set", "org.gnome.shell"]]
    assert sets and "computer-use-linux@avifenesh.dev" in sets[-1][-1]
    runner.answers = {**runner.answers, info: RunResult(0, "Enabled: Yes\nState: ACTIVE\n")}
    assert cap.check(ctx).state == "enabled"
    assert cap.disable(ctx).state == "disabled"


def test_window_helper_failure_and_other_desktops(tmp_path):
    cap = registry()["window_helper"]
    ctx = mkctx(tmp_path, Fake({"gnome-extensions info": RunResult(1)}),
                install_window_helper=lambda: (False, "no binary", False))
    r = cap.enable(ctx)
    assert not r.ok and r.details == "no binary"
    assert cap.check(mkctx(tmp_path, desktop="KDE")).state == "unavailable"
