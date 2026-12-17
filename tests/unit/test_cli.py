from __future__ import annotations

import pytest

from swoopr import cli, doctor
from swoopr.env import recover_session_env


def test_goal_shorthand():
    a = cli.parse(["open", "the", "files app"])
    assert a.cmd == "run" and a.goal == ["open", "the", "files app"]


def test_subcommands():
    assert cli.parse(["doctor"]).cmd == "doctor"
    a = cli.parse(["mcp", "--http", "--port", "9"])
    assert a.http and a.port == 9 and a.action is None
    a = cli.parse(["mcp", "install", "codex", "--print"])
    assert a.action == "install" and a.client == "codex" and a.print_only
    assert cli.parse(["bench", "-n", "2"]).n == 2
    assert cli.parse(["listen", "--lang", "de"]).lang == "de"


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.parse(["--version"])
    assert e.value.code == 0 and "swoopr" in capsys.readouterr().out


def test_install_print_via_main(capsys):
    assert cli.main(["mcp", "install", "cursor", "--print"]) == 0
    out = capsys.readouterr().out
    assert '"mcpServers"' in out and "swoopr" in out


def test_pkg_manager_detection():
    assert doctor.detect_pkg_manager('ID=fedora\n') == "dnf"
    assert doctor.detect_pkg_manager('ID=ubuntu\nID_LIKE=debian\n') == "apt"
    assert doctor.detect_pkg_manager('ID=cachyos\nID_LIKE="arch"\n') == "pacman"
    suse = 'ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"'
    assert doctor.detect_pkg_manager(suse) == "zypper"


def test_doctor_exit_and_no_key_leak(monkeypatch):
    monkeypatch.setenv("SWOOPR_API_KEY", "sk-SECRET-123")
    checks = doctor.run_checks()
    assert "sk-SECRET-123" not in doctor.format_report(checks)
    bad = [doctor.Check("x", False, required=True)]
    assert doctor.exit_code(bad) == 1
    assert doctor.exit_code([doctor.Check("x", False, required=False)]) == 0


def test_env_recovery(tmp_path):
    import socket

    rt = tmp_path / "1000"
    rt.mkdir()
    s1 = socket.socket(socket.AF_UNIX)
    s1.bind(str(rt / "bus"))
    s2 = socket.socket(socket.AF_UNIX)
    s2.bind(str(rt / "wayland-0"))
    env: dict[str, str] = {}
    added = recover_session_env(
        env, runtime_root=str(tmp_path), x11_dir=str(tmp_path / "nox"), uid=1000
    )
    s1.close()
    s2.close()
    assert env["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={rt}/bus"
    assert env["WAYLAND_DISPLAY"] == "wayland-0" and env["XDG_SESSION_TYPE"] == "wayland"
    assert "DISPLAY" not in added


def test_sysgi_noop_when_missing():
    from swoopr._sysgi import ensure_gi

    assert ensure_gi(["/nonexistent"]) in ("", None)


def _fake_ctx(tmp_path):
    from swoopr.setup import Ctx, RunResult

    return Ctx(
        runner=lambda argv, timeout=15: RunResult(0, "false\n"),
        env={"XDG_CURRENT_DESKTOP": "GNOME", "XDG_CONFIG_HOME": str(tmp_path),
             "HOME": str(tmp_path)},
        which=lambda n: f"/usr/bin/{n}",
        exists=lambda p: False, access=lambda p, m: False, listdir=lambda p: [],
        find_library=lambda n: "libportaudio", input_device_count=lambda: 1,
        os_release="ID=fedora\n", euid=1000, language="en", voice_engine="local",
        model_present=lambda lang: True,
    )


def test_setup_json_status(monkeypatch, tmp_path, capsys):
    import json

    monkeypatch.setenv("SWOOPR_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(cli, "_setup_ctx", lambda: _fake_ctx(tmp_path))
    assert cli.main(["setup", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["desktop"] == "gnome"
    ids = [c["id"] for c in data["capabilities"]]
    assert "input" in ids and "accessibility" in ids
    assert data["capabilities"][0]["status"]["state"] in ("enabled", "disabled")


def test_setup_yes_and_settings(monkeypatch, tmp_path, capsys):
    import json

    monkeypatch.setenv("SWOOPR_CONFIG_DIR", str(tmp_path / "cfg"))
    ctx = _fake_ctx(tmp_path)
    monkeypatch.setattr(cli, "_setup_ctx", lambda: ctx)
    assert cli.main(["setup", "--yes", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["permissions"]["input"] == "allowed" and out["needs_logout"]
    assert out["permissions"]["app_icon"] == "allowed"
    assert cli.main(["settings", "set", "voice.language", "fr"]) == 0
    assert cli.main(["settings", "permission", "app_icon", "on"]) == 0
    assert cli.main(["settings", "permission", "app_icon", "off"]) == 0
    assert cli.main(["settings", "set", "provider.api_key", "sk-x"]) == 2
    capsys.readouterr()
    assert cli.main(["settings", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["voice"]["language"] == "fr" and data["permissions"]["app_icon"] == "declined"
    assert "sk-x" not in json.dumps(data)


def test_setup_interactive(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SWOOPR_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(cli, "_setup_ctx", lambda: _fake_ctx(tmp_path))
    monkeypatch.setattr("builtins.input", lambda p="": "n")
    assert cli.main(["setup"]) == 0
    assert "Swoopr setup" in capsys.readouterr().out
    from swoopr import settings

    assert settings.get_permission("input") == "declined"
