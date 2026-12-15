"""`swoopr mcp install <client>`: print or write MCP client config with an ABSOLUTE binary path.

Existing config is never overwritten without a timestamped backup, and unparseable
(e.g. JSONC with comments) files are left alone (we print the snippet instead).
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

CLIENTS = ("claude", "codex", "opencode", "cursor", "gemini")
FORWARD_ENV = [
    "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XAUTHORITY", "SWOOPR_CONFIG",
]


def swoopr_command() -> list[str]:
    """Absolute command to start the server: [exe, 'mcp'] (or python -m swoopr mcp)."""
    exe = shutil.which("swoopr")
    if not exe:
        argv0 = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
        if argv0 and argv0.name == "swoopr" and argv0.exists():
            exe = str(argv0)
    if exe:
        return [os.path.abspath(exe), "mcp"]
    return [sys.executable, "-m", "swoopr", "mcp"]


def _toml_str(s: str) -> str:
    return json.dumps(s)  # JSON string escaping is valid TOML basic-string


def codex_snippet(cmd: list[str]) -> str:
    return (
        "[mcp_servers.swoopr]\n"
        f"command = {_toml_str(cmd[0])}\n"
        f"args = [{', '.join(_toml_str(a) for a in cmd[1:])}]\n"
        "# Codex scrubs the environment of MCP children: forward the desktop session.\n"
        f"env_vars = [{', '.join(_toml_str(v) for v in FORWARD_ENV)}]\n"
        "startup_timeout_sec = 20\n"
        "tool_timeout_sec = 300\n"
    )


def _stdio_entry(cmd: list[str], *, typed: bool = False, extra: dict | None = None) -> dict:
    e: dict = {"command": cmd[0], "args": cmd[1:]}
    if typed:
        e = {"type": "stdio", **e}
    if extra:
        e.update(extra)
    return e


def json_entry(client: str, cmd: list[str]) -> dict:
    """The server entry object for JSON-configured clients."""
    if client == "cursor":
        return _stdio_entry(cmd, typed=True)
    if client == "gemini":
        return _stdio_entry(cmd, extra={"timeout": 300000, "trust": False})
    if client == "opencode":
        return {
            "type": "local", "command": list(cmd),
            "timeout": {"startup": 20000, "execution": 300000},
        }
    raise ValueError(client)


def config_path(client: str, home: Path | None = None, project: bool = False) -> Path | None:
    h = home or Path.home()
    cwd = Path.cwd()
    return {
        "cursor": (cwd / ".cursor/mcp.json") if project else h / ".cursor/mcp.json",
        "gemini": (cwd / ".gemini/settings.json") if project else h / ".gemini/settings.json",
        "codex": (cwd / ".codex/config.toml") if project else h / ".codex/config.toml",
        "opencode": (cwd / "opencode.json") if project else h / ".config/opencode/opencode.json",
    }.get(client)


def render(client: str, cmd: list[str]) -> str:
    """Human-readable snippet for ``--print``."""
    if client == "claude":
        return "claude mcp add --transport stdio --scope user swoopr -- " + " ".join(
            shlex.quote(c) for c in cmd
        )
    if client == "codex":
        return codex_snippet(cmd)
    entry = json_entry(client, cmd)
    if client == "opencode":
        doc = {"$schema": "https://opencode.ai/config.json", "mcp": {"servers": {"swoopr": entry}}}
        return (
            json.dumps(doc, indent=2)
            + "\n// Older OpenCode (pre-V2) nests servers directly: "
            '{"mcp": {"swoopr": {"type": "local", "command": [...]}}}. '
            "Or run: opencode mcp add"
        )
    return json.dumps({"mcpServers": {"swoopr": entry}}, indent=2)


def backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    b = path.with_name(f"{path.name}.swoopr-bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(path, b)
    return b


def _merge_json(path: Path, client: str, cmd: list[str]) -> tuple[str, Path | None]:
    doc: dict = {}
    if path.exists() and path.read_text().strip():
        try:
            doc = json.loads(path.read_text())
        except json.JSONDecodeError:
            raise ValueError(f"{path} is not plain JSON (comments?); not touching it") from None
        if not isinstance(doc, dict):
            raise ValueError(f"{path} has unexpected structure")
    entry = json_entry(client, cmd)
    if client == "opencode":
        mcp = doc.setdefault("mcp", {})
        if mcp and "servers" not in mcp:
            # pre-V2 flat schema in use: keep the user's schema
            mcp["swoopr"] = {"type": "local", "command": list(cmd), "enabled": True}
        else:
            mcp.setdefault("servers", {})["swoopr"] = entry
        doc.setdefault("$schema", "https://opencode.ai/config.json")
    else:
        doc.setdefault("mcpServers", {})["swoopr"] = entry
    b = backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return f"wrote swoopr entry to {path}", b


def _merge_codex(path: Path, cmd: list[str]) -> tuple[str, Path | None]:
    text = path.read_text() if path.exists() else ""
    if "[mcp_servers.swoopr]" in text:
        raise ValueError(f"{path} already has [mcp_servers.swoopr]; edit it by hand")
    b = backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    sep = "" if not text or text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
    path.write_text(text + sep + codex_snippet(cmd))
    return f"appended [mcp_servers.swoopr] to {path}", b


def install(
    client: str,
    *,
    print_only: bool = False,
    write: bool = False,
    project: bool = False,
    home: Path | None = None,
    cmd: list[str] | None = None,
) -> str:
    """Returns text to show the user. ``print_only`` never touches disk or runs a CLI."""
    if client not in CLIENTS:
        raise ValueError(f"unknown client {client!r}; choose from {', '.join(CLIENTS)}")
    cmd = cmd or swoopr_command()
    snippet = render(client, cmd)
    # OpenCode's schema changed between versions: print unless explicitly asked to write.
    if print_only or (client == "opencode" and not write):
        note = (
            "\n(OpenCode schema varies by version: use --write to merge, or `opencode mcp add`)"
            if client == "opencode" and not print_only
            else ""
        )
        return snippet + note
    if client == "claude":
        if not shutil.which("claude"):
            return snippet + "\n(`claude` CLI not found on PATH; run the command above yourself)"
        argv = ["claude", "mcp", "add", "--transport", "stdio",
                "--scope", "project" if project else "user", "swoopr", "--", *cmd]
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        out = (r.stdout + r.stderr).strip()
        return out if r.returncode == 0 else f"claude mcp add failed:\n{out}\n\n{snippet}"
    path = config_path(client, home, project)
    assert path is not None
    try:
        msg, b = _merge_codex(path, cmd) if client == "codex" else _merge_json(path, client, cmd)
    except ValueError as e:
        return f"{e}\nAdd this yourself:\n{snippet}"
    return msg + (f"\nbackup: {b}" if b else "")
