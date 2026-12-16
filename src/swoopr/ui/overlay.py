"""Async client for the overlay app (Horizon lip + on-screen marks).

Everything is best effort: if the overlay cannot start (no GTK3 on the system python, no X server
/ XWayland), Swoopr keeps working without it and ``available`` turns False.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from swoopr.desktop.capture import SYSTEM_PYTHON, in_container
from swoopr.ui.scene import DEFAULT_TTL_S, KINDS, LIP

APP = Path(__file__).with_name("overlay_app.py")


def overlay_command() -> list[str]:
    py = os.environ.get("SWOOPR_OVERLAY_PYTHON") or (
        SYSTEM_PYTHON if Path(SYSTEM_PYTHON).exists() else sys.executable
    )
    cmd = [py, str(APP)]
    if in_container() and shutil.which("distrobox-host-exec"):
        cmd = ["distrobox-host-exec", "env", "GDK_BACKEND=x11", *cmd]
    return cmd


class Overlay:
    def __init__(self, command: list[str] | None = None, *, timeout: float = 5.0) -> None:
        self._command = command
        self.timeout = timeout
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._rid = 0
        self.size: tuple[int, int] = (0, 0)
        self.origin: tuple[int, int] = (0, 0)
        self.failed: str | None = None
        self.marks_until = 0.0  # loop time when the last mark is surely gone
        self.on_event: Any = None  # called with {"event": "click", ...} from the overlay
        self._waiting: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None

    @property
    def available(self) -> bool:
        return self.failed is None and os.environ.get("SWOOPR_OVERLAY", "1") != "0"

    async def start(self) -> bool:
        if not self.available:
            return False
        if self._proc is not None and self._proc.returncode is None:
            return True
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *(self._command or overlay_command()),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            line = await asyncio.wait_for(self._proc.stdout.readline(), self.timeout)
            ready = json.loads(line or b"{}")
        except (OSError, ValueError, asyncio.TimeoutError) as e:
            await self.close()
            self.failed = f"overlay did not start: {type(e).__name__}"
            return False
        if not ready.get("ready"):
            await self.close()
            self.failed = "overlay did not start"
            return False
        self._reader = asyncio.ensure_future(self._read())
        self.size = (int(ready.get("width", 0)), int(ready.get("height", 0)))
        self.origin = (int(ready.get("x", 0)), int(ready.get("y", 0)))
        return True

    async def _send(self, cmd: dict[str, Any]) -> dict[str, Any]:
        if not await self.start():
            return {"ok": False, "error": self.failed}
        assert self._proc and self._proc.stdin
        self._rid += 1
        rid = self._rid
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiting[rid] = fut
        try:
            async with self._lock:
                self._proc.stdin.write((json.dumps({**cmd, "rid": rid}) + "\n").encode())
                await self._proc.stdin.drain()
            return await asyncio.wait_for(fut, self.timeout)
        except (OSError, asyncio.TimeoutError) as e:
            await self._kill()
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            self._waiting.pop(rid, None)

    async def _read(self) -> None:
        """Replies go to their waiting call; events (e.g. a click on the lip) to ``on_event``."""
        proc = self._proc
        try:
            while proc is not None and proc.stdout is not None:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "event" in msg:
                    if self.on_event is not None:
                        with contextlib.suppress(Exception):
                            r = self.on_event(msg)
                            if asyncio.iscoroutine(r):
                                asyncio.ensure_future(r)
                    continue
                fut = self._waiting.get(msg.get("rid"))
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        finally:
            for fut in self._waiting.values():
                if not fut.done():
                    fut.set_result({"ok": False, "error": "overlay exited"})

    async def mark(self, kind: str, x: float, y: float, **kw: Any) -> dict[str, Any]:
        """Draw a mark in screen pixels. kind: circle (w = radius), box (w, h), underline (w),
        arrow (x2, y2 = the point it points at), label (text). ``text`` adds a label to any."""
        if kind not in KINDS:
            return {"ok": False, "error": f"unknown mark kind {kind!r}"}
        args = {k: v for k, v in kw.items() if v is not None}
        r = await self._send({"cmd": "mark", "kind": kind, "x": x, "y": y, **args})
        if r.get("ok"):
            ttl = float(args.get("ttl", DEFAULT_TTL_S))
            self.marks_until = max(self.marks_until, asyncio.get_running_loop().time() + ttl + 0.4)
        return r

    async def lip(self, state: str, text: str | None = None) -> dict[str, Any]:
        if state not in LIP:
            return {"ok": False, "error": f"unknown lip state {state!r}"}
        return await self._send({"cmd": "lip", "state": state, "text": text})

    async def clear(self) -> dict[str, Any]:
        self.marks_until = 0.0
        return await self._send({"cmd": "clear"})

    def marks_visible(self) -> bool:
        return self._proc is not None and asyncio.get_running_loop().time() < self.marks_until

    @contextlib.asynccontextmanager
    async def hidden(self) -> AsyncIterator[None]:
        """Hide marks while Swoopr looks at the screen (they must not reach the planner)."""
        if not self.marks_visible():
            yield
            return
        await self._send({"cmd": "hide"})
        try:
            yield
        finally:
            await self._send({"cmd": "show"})

    async def _kill(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            self._reader = None
        p, self._proc = self._proc, None
        if p is not None and p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(p.wait(), 2)

    async def close(self) -> None:
        p = self._proc
        if p is not None and p.returncode is None and p.stdin:
            with contextlib.suppress(Exception):
                p.stdin.write(b'{"cmd": "quit"}\n')
                await p.stdin.drain()
                await asyncio.wait_for(p.wait(), 1)
        await self._kill()
