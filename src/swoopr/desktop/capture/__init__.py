"""Silent screen capture: a long-lived ScreenCast-portal stream instead of flashing screenshots.

The user approves screen sharing ONCE; the portal's restore token (saved in the Swoopr config dir)
makes later sessions start silently (~0.2 s), and each frame grab is ~40-110 ms with no flash, no
shutter sound and the cursor hidden. The stream stays open only while Swoopr is working
(``idle_close_s``), so the desktop's screen-sharing indicator is not shown the rest of the time.

The helper (screencast_helper.py) needs the *system* python with PyGObject + GStreamer
(pipewiresrc). Inside a distrobox/toolbox container it is started on the host.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shutil
import sys
from pathlib import Path

from swoopr.types import Image

HELPER = Path(__file__).with_name("screencast_helper.py")
SYSTEM_PYTHON = "/usr/bin/python3"


class CaptureError(RuntimeError):
    pass


def in_container() -> bool:
    return Path("/run/.containerenv").exists() or Path("/.dockerenv").exists() or bool(
        os.environ.get("CONTAINER_ID")
    )


def token_path() -> Path:
    from swoopr.settings import config_dir

    return config_dir() / "screencast.token"


def helper_command(token_file: Path) -> list[str]:
    py = os.environ.get("SWOOPR_CAPTURE_PYTHON") or (
        SYSTEM_PYTHON if Path(SYSTEM_PYTHON).exists() else sys.executable
    )
    cmd = [py, str(HELPER), "--token-file", str(token_file)]
    if in_container() and shutil.which("distrobox-host-exec"):
        cmd = ["distrobox-host-exec", *cmd]
    return cmd


class ScreencastCapture:
    """Async client for the helper. ``grab()`` starts the stream on demand."""

    def __init__(self, *, token_file: Path | None = None, idle_close_s: float = 30.0,
                 command: list[str] | None = None) -> None:
        self.token_file = token_file or token_path()
        self.idle_close_s = idle_close_s
        self._command = command
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._idle: asyncio.TimerHandle | None = None
        self.size: tuple[int, int] = (0, 0)
        self.restored: bool | None = None
        self.disabled_reason: str | None = None

    @property
    def approved(self) -> bool:
        """True once the user has approved screen sharing (a restore token exists)."""
        return self.token_file.exists() and self.token_file.stat().st_size > 0

    async def _start(self) -> None:
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        cmd = self._command or helper_command(self.token_file)
        self._proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=64 * 1024 * 1024,
        )
        # First start may wait for the user to answer the desktop's share dialog.
        line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=180)
        try:
            ready = json.loads(line or b"{}")
        except ValueError:
            ready = {}
        if not ready.get("ready"):
            await self.close()
            err = ready.get("error") or "screen-cast helper did not start"
            if "denied" in err or "cancelled" in err:
                self.disabled_reason = err
            raise CaptureError(err)
        self.size = (int(ready.get("width") or 0), int(ready.get("height") or 0))
        self.restored = bool(ready.get("restored"))

    async def _ask(self, req: dict) -> dict:
        assert self._proc and self._proc.stdin and self._proc.stdout
        self._proc.stdin.write((json.dumps(req) + "\n").encode())
        await self._proc.stdin.drain()
        line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=10)
        if not line:
            raise CaptureError("screen-cast helper exited")
        return json.loads(line)

    def _arm_idle(self) -> None:
        if self._idle:
            self._idle.cancel()
        if self.idle_close_s > 0:
            loop = asyncio.get_running_loop()
            self._idle = loop.call_later(
                self.idle_close_s, lambda: loop.create_task(self.close())
            )

    async def grab(self, *, max_width: int = 1280, quality: int = 80,
                   fresh_s: float = 0.0) -> Image:
        if self.disabled_reason:
            raise CaptureError(self.disabled_reason)
        async with self._lock:
            if self._proc is None or self._proc.returncode is not None:
                await self._start()
            req = {"cmd": "grab", "max_width": max_width, "quality": quality}
            if fresh_s:
                req["fresh_s"] = fresh_s
            r = await self._ask(req)
            self._arm_idle()
        if not r.get("ok"):
            raise CaptureError(r.get("error") or "grab failed")
        w, h = int(r["width"]), int(r["height"])
        return Image(
            data=base64.b64decode(r["jpeg_b64"]), width=w, height=h, mime="image/jpeg",
            coord_width=int(r.get("src_width") or w), coord_height=int(r.get("src_height") or h),
            window_relative=False, origin=(0, 0),
            thumb=base64.b64decode(r["thumb_b64"]) if r.get("thumb_b64") else None,
        )

    async def close(self) -> None:
        if self._idle:
            self._idle.cancel()
            self._idle = None
        p, self._proc = self._proc, None
        if p is None or p.returncode is not None:
            return
        with contextlib.suppress(Exception):
            p.stdin.write(b'{"cmd":"quit"}\n')
            await p.stdin.drain()
        try:
            await asyncio.wait_for(p.wait(), timeout=3)
        except (TimeoutError, asyncio.TimeoutError):
            with contextlib.suppress(ProcessLookupError):
                p.kill()


__all__ = ["CaptureError", "ScreencastCapture", "helper_command", "in_container", "token_path"]
