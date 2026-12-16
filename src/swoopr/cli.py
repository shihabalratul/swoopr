"""`swoopr` command line. Fast startup: heavy modules are imported inside the commands."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import inspect
import sys
import time
from typing import Any

COMMANDS = ("run", "listen", "mcp", "doctor", "bench", "setup", "settings", "app", "wake")


def _version() -> str:
    from swoopr import __version__

    return __version__


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="swoopr",
        description='Talk to your Linux desktop. Text: swoopr "open Files". Voice: swoopr listen.',
    )
    p.add_argument("--version", action="version", version=f"swoopr {_version()}")
    sub = p.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="run a text goal (default when no command is given)")
    r.add_argument("goal", nargs="+")
    r.add_argument("--yes", action="store_true", help="auto-approve risky steps (send/delete/pay)")
    r.add_argument("-q", "--quiet", action="store_true", help="no step timings")

    li = sub.add_parser("listen", help="voice loop (local VAD + STT)")
    li.add_argument("--lang", default=None, help="language code, e.g. en, de, fr")
    li.add_argument("--yes", action="store_true")

    m = sub.add_parser("mcp", help="run the MCP server, or `mcp install <client>`")
    m.add_argument("action", nargs="?", choices=["install"], help="install: configure a client")
    m.add_argument("client", nargs="?", help="claude|codex|opencode|cursor|gemini")
    m.add_argument("--http", action="store_true", help="streamable HTTP instead of stdio")
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=8765)
    m.add_argument("--print", dest="print_only", action="store_true",
                   help="install: only print the config, change nothing")
    m.add_argument("--write", action="store_true", help="install: force writing (opencode)")
    m.add_argument("--project", action="store_true", help="install: project-scoped config")

    sub.add_parser("doctor", help="check readiness and print per-distro fixes")

    su = sub.add_parser("setup", help="one-time setup: choose what Swoopr may do (one prompt)")
    su.add_argument("--yes", action="store_true", help="accept the defaults, no questions")
    su.add_argument("--json", action="store_true", help="machine-readable output (for the GUI)")

    se = sub.add_parser("settings", help="show or change settings and permissions")
    se.add_argument("args", nargs="*", help="set KEY VALUE | permission ID on|off")
    se.add_argument("--json", action="store_true")

    ap = sub.add_parser("app", help="the always-on app: Horizon lip, shortcut or click, then speak")
    ap.add_argument("--lang", default=None, help="language code, e.g. en, de, fr")
    sub.add_parser("wake", help="start talking to the running app (what the shortcut runs)")

    b = sub.add_parser("bench", help="time snapshot / planner / decision")
    b.add_argument("-n", type=int, default=5, help="snapshot repetitions")
    b.add_argument("--llm", action="store_true", help="also time 1-token calls to the models")
    return p


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and not argv[0].startswith("-") and argv[0] not in COMMANDS:
        argv.insert(0, "run")  # swoopr "open files"
    return build_parser().parse_args(argv)


async def _open_desktop() -> Any:
    from swoopr.desktop import get_desktop  # lazy: other module

    d = get_desktop()
    if inspect.isawaitable(d):
        d = await d
    await d.start()
    return d


def _ev_text(ev: Any) -> str:
    for attr in ("message", "detail", "say", "text"):
        v = getattr(ev, attr, None)
        if isinstance(v, str) and v:
            return v
    return str(ev)[:160]


def _make_agent(desktop: Any, on_event: Any, yes: bool) -> Any:
    from swoopr.mcp.server import _make_agent as mk

    return mk(desktop, on_event, yes, None)


async def _run_goal(goal: str, *, yes: bool, quiet: bool) -> int:
    from swoopr.config import load_env
    from swoopr.env import recover_session_env

    load_env()
    recover_session_env()
    t0 = time.perf_counter()
    d = await _open_desktop()
    t_start = time.perf_counter() - t0
    last = [time.perf_counter()]

    def on_event(ev: Any) -> None:
        now = time.perf_counter()
        if not quiet:
            print(f"  [{(now - last[0]) * 1000:6.0f} ms] {_ev_text(ev)}", flush=True)
        last[0] = now

    try:
        agent = _make_agent(d, on_event, yes)
        t1 = time.perf_counter()
        res = agent.run(goal)
        if inspect.isawaitable(res):
            res = await res
        total = time.perf_counter() - t1
    finally:
        await d.close()
    ok = getattr(res, "ok", True)
    say = getattr(res, "say", None) or (res if isinstance(res, str) else "")
    if say:
        print(say)
    if not quiet:
        status = "done" if ok else "FAILED"
        print(f"{status} in {total * 1000:.0f} ms (desktop start {t_start * 1000:.0f} ms)")
    return 0 if ok else 1


async def _listen(lang: str | None, yes: bool) -> int:
    from swoopr.config import load_env
    from swoopr.env import recover_session_env

    load_env()
    recover_session_env()
    try:
        import swoopr.voice as voice
    except ImportError as e:
        print(f"voice unavailable: {e}\nInstall with: pip install 'swoopr[voice]'", file=sys.stderr)
        return 1
    runner = next(
        (getattr(voice, n) for n in ("listen_loop", "run_listener", "listen") if hasattr(voice, n)),
        None,
    )
    if runner is None:
        print("voice loop not available in this build yet (swoopr.voice has no listen_loop)",
              file=sys.stderr)
        return 1
    d = await _open_desktop()
    # One agent for the whole session: model connections and input devices stay open.
    agent = _make_agent(d, lambda ev: print(f"  {_ev_text(ev)}", flush=True), yes)
    warm = getattr(agent, "warm", None)
    warm_task = asyncio.ensure_future(warm()) if warm else None  # mic starts meanwhile

    async def on_utterance(text: str) -> None:
        print(f"> {text}", flush=True)
        res = agent.run(text)
        if inspect.isawaitable(res):
            await res

    try:
        kwargs: dict[str, Any] = {}
        params = inspect.signature(runner).parameters
        if "lang" in params:
            kwargs["lang"] = lang
        if "language" in params:
            kwargs["language"] = lang
        ov = getattr(agent, "overlay", None)
        if "on_speech_start" in params and ov is not None:

            async def speech_start() -> None:
                await ov.lip("listen")
                if warm is not None:  # the screen stream idles out: reopen it while they talk
                    with contextlib.suppress(Exception):
                        await warm()

            async def speech_end() -> None:
                await ov.lip("idle")  # the run itself switches the lip to "work"

            kwargs["on_speech_start"] = speech_start
            kwargs["on_speech_end"] = speech_end
        first = next(iter(params), "on_utterance")
        r = runner(on_utterance, **kwargs) if first != "lang" else runner(**kwargs)
        if inspect.isawaitable(r):
            await r
    except KeyboardInterrupt:
        pass
    finally:
        if warm_task is not None:
            warm_task.cancel()
        await d.close()
    return 0


async def _bench(n: int, llm: bool) -> int:
    from swoopr.config import load_env
    from swoopr.env import recover_session_env

    load_env()
    recover_session_env()
    rows: list[tuple[str, float, str]] = []
    try:
        d = await _open_desktop()
    except Exception as e:  # noqa: BLE001
        print(f"no desktop backend: {type(e).__name__}: {e}\nRun: swoopr doctor", file=sys.stderr)
        return 1
    try:
        times = []
        nodes = 0
        for _ in range(max(n, 1)):
            t = time.perf_counter()
            snap = await d.snapshot("focused_window")
            times.append((time.perf_counter() - t) * 1000)
            nodes = len(snap.elements)
        times.sort()
        rows.append(("snapshot", times[len(times) // 2], f"median of {len(times)}, {nodes} nodes, "
                     f"min {times[0]:.0f} max {times[-1]:.0f} ms"))
    finally:
        await d.close()
    if llm:
        for role in ("planner", "executor"):
            rows.append(await _time_llm(role))
    print(f"{'stage':<10} {'ms':>8}  notes")
    for name, ms, note in rows:
        print(f"{name:<10} {ms:8.0f}  {note}")
    return 0


async def _time_llm(role: str) -> tuple[str, float, str]:
    import httpx

    from swoopr.config import ModelConfig

    cfg = ModelConfig.from_env(role)
    name = "plan" if role == "planner" else "decide"
    if not (cfg.api_key and cfg.model):
        return name, 0.0, "skipped (no model/key configured)"
    body = {"model": cfg.model, "max_tokens": 1, "temperature": 0,
            "messages": [{"role": "user", "content": "ok"}]}
    t = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{cfg.base_url}/chat/completions", json=body,
                             headers={"Authorization": f"Bearer {cfg.api_key}"})
        note = f"{cfg.model} HTTP {r.status_code} (1-token round trip)"
    except httpx.HTTPError as e:
        note = f"{cfg.model} error {type(e).__name__}"
    return name, (time.perf_counter() - t) * 1000, note


def _setup_ctx() -> Any:
    from swoopr.setup import Ctx

    return Ctx()


class _PrintUI:
    def progress(self, msg: str) -> None:
        print(f"  {msg}", flush=True)


def _ask(prompt: str, default: bool) -> str:
    try:
        ans = input(f"{prompt} [{'Y/n/later' if default else 'y/N/later'}] ").strip().lower()
    except EOFError:
        ans = ""
    if ans.startswith("l"):
        return "ask_later"
    if not ans:
        return "allowed" if default else "declined"
    return "allowed" if ans.startswith("y") else "declined"


def _cmd_setup(args: Any) -> int:
    import json as _json

    from swoopr import settings
    from swoopr.env import recover_session_env
    from swoopr.setup import default_choices, run_setup, status_all

    recover_session_env()
    ctx = _setup_ctx()
    caps = status_all(ctx)
    if args.json and not args.yes:
        print(_json.dumps({"desktop": ctx.desktop, "capabilities": caps,
                           "permissions": settings.load()["permissions"]}, indent=2))
        return 0
    choices = default_choices(ctx)
    if not args.yes:
        print("Swoopr setup. You can change any of this later with `swoopr settings`.\n")
        for c in caps:
            st = c["status"]
            print(f"[{st['state']}] {c['title']}{' (required)' if c['required'] else ''}")
            print(f"    {c['why']}")
            if st["state"] in ("enabled", "unavailable"):
                choices[c["id"]] = "allowed" if st["state"] == "enabled" else "ask_later"
                continue
            choices[c["id"]] = _ask("    Turn on?", c["default_on"])
        if any(c["needs_root"] and choices[c["id"]] == "allowed" for c in caps):
            print("\nA system password prompt may appear once.")
    out = run_setup(choices, ctx, None if args.json else _PrintUI())
    if args.json:
        print(_json.dumps(out, indent=2))
        return 0
    print()
    for cid, r in out["results"].items():
        print(f"{'ok  ' if r['ok'] else 'skip'} {cid}: {r['message']}")
    if out["needs_logout"]:
        print("\nLog out and back in once so keyboard/mouse control takes effect.")
    return 0


def _cmd_settings(args: Any) -> int:
    import json as _json

    from swoopr import settings
    from swoopr.setup import set_permission

    a = args.args
    try:
        if a[:1] == ["set"] and len(a) == 3:
            settings.set_value(a[1], a[2])
            print(f"{a[1]} = {settings.get(a[1])}")
            return 0
        if a[:1] == ["permission"] and len(a) == 3 and a[2] in ("on", "off"):
            r = set_permission(a[1], a[2] == "on", _setup_ctx(), _PrintUI())
            print(f"{a[1]}: {r.message or r.state}")
            return 0 if r.ok or a[2] == "off" else 1
        if a:
            print("usage: swoopr settings [set KEY VALUE | permission ID on|off]", file=sys.stderr)
            return 2
    except (ValueError, settings.SettingsError) as e:
        print(f"swoopr: {e}", file=sys.stderr)
        return 2
    data = settings.load()
    if args.json:
        print(_json.dumps(data, indent=2, sort_keys=True))
    else:
        print(f"# {settings.settings_path()}")
        print(_json.dumps(data, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    cmd = args.cmd
    if cmd is None:
        build_parser().print_help()
        return 0
    if cmd == "doctor":
        from swoopr.env import recover_session_env

        recover_session_env()
        from swoopr.doctor import main as doctor_main

        return doctor_main()
    if cmd == "setup":
        return _cmd_setup(args)
    if cmd == "settings":
        return _cmd_settings(args)
    if cmd == "mcp":
        if args.action == "install":
            from swoopr.mcp.install import CLIENTS, install

            if args.client not in CLIENTS:
                print(f"usage: swoopr mcp install <{'|'.join(CLIENTS)}> [--print]", file=sys.stderr)
                return 2
            print(install(args.client, print_only=args.print_only, write=args.write,
                          project=args.project))
            return 0
        from swoopr.mcp.server import run_server

        run_server("http" if args.http else "stdio", args.host, args.port)
        return 0
    try:
        if cmd == "run":
            return asyncio.run(_run_goal(" ".join(args.goal), yes=args.yes, quiet=args.quiet))
        if cmd == "listen":
            return asyncio.run(_listen(args.lang, args.yes))
        if cmd == "bench":
            return asyncio.run(_bench(args.n, args.llm))
        if cmd == "app":
            from swoopr.app import run_app

            return asyncio.run(run_app(args.lang))
        if cmd == "wake":
            from swoopr.app import wake_or_start

            return wake_or_start()
    except KeyboardInterrupt:
        return 130
    except ImportError as e:
        print(f"swoopr: component not available yet: {e}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
