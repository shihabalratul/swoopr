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
