from __future__ import annotations

import json

import pytest

from swoopr.mcp.install import CLIENTS, install

CMD = ["/opt/bin/swoopr", "mcp"]


@pytest.mark.parametrize("client", CLIENTS)
def test_print_has_absolute_path(client, tmp_path):
    out = install(client, print_only=True, home=tmp_path, cmd=CMD)
    assert "/opt/bin/swoopr" in out
    assert list(tmp_path.iterdir()) == []  # nothing written


def test_codex_forwards_env():
    out = install("codex", print_only=True, cmd=CMD)
    for v in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR"):
        assert f'"{v}"' in out


def test_cursor_merge_with_backup(tmp_path):
    p = tmp_path / ".cursor/mcp.json"
    p.parent.mkdir()
    p.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}))
    out = install("cursor", home=tmp_path, cmd=CMD)
    doc = json.loads(p.read_text())
    assert doc["mcpServers"]["other"] == {"command": "x"}
    assert doc["mcpServers"]["swoopr"]["command"] == "/opt/bin/swoopr"
    assert "backup" in out and list(p.parent.glob("mcp.json.swoopr-bak-*"))


def test_codex_append_and_refuse_duplicate(tmp_path):
    p = tmp_path / ".codex/config.toml"
    p.parent.mkdir()
    p.write_text('model = "x"\n')
    install("codex", home=tmp_path, cmd=CMD)
    assert p.read_text().startswith('model = "x"') and "[mcp_servers.swoopr]" in p.read_text()
    before = p.read_text()
    out = install("codex", home=tmp_path, cmd=CMD)
    assert "already has" in out and p.read_text() == before


def test_jsonc_not_touched(tmp_path):
    p = tmp_path / ".gemini/settings.json"
    p.parent.mkdir()
    p.write_text('// hi\n{"a": 1}')
    out = install("gemini", home=tmp_path, cmd=CMD)
    assert "not plain JSON" in out and p.read_text() == '// hi\n{"a": 1}'


def test_opencode_prints_by_default(tmp_path):
    install("opencode", home=tmp_path, cmd=CMD)
    assert list(tmp_path.iterdir()) == []


def test_unknown_client():
    with pytest.raises(ValueError):
        install("nope", print_only=True)
