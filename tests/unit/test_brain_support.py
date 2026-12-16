"""Shared test doubles for the brain tests: a scripted OpenAI-compatible server + a fake desktop."""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from swoopr.brain.llm import LLM
from swoopr.config import ModelConfig
from swoopr.types import ActionResult, Element, Image, Snapshot

SECRET = "sk-test-SECRET-123"


def sse_bytes(chunks: list[str], usage: dict | None = None) -> bytes:
    lines = []
    for c in chunks:
        lines.append("data: " + json.dumps({"choices": [{"delta": {"content": c}}]}))
        lines.append("")
    if usage:
        lines.append("data: " + json.dumps({"choices": [], "usage": usage}))
        lines.append("")
    lines.append("data: [DONE]")
    lines.append("")
    return "\n".join(lines).encode()


class GatedStream(httpx.AsyncByteStream):
    """SSE body that yields chunks, optionally waiting on an event before a given chunk."""

    def __init__(self, chunks: list[str], gate: asyncio.Event | None = None, gate_at: int = 1):
        self.chunks, self.gate, self.gate_at = chunks, gate, gate_at
        self.closed = False
        self.finished = False

    async def __aiter__(self):
        for i, c in enumerate(self.chunks):
            if self.gate is not None and i == self.gate_at:
                await self.gate.wait()
            yield sse_bytes([c]).replace(b"data: [DONE]\n", b"")
            await asyncio.sleep(0)
        self.finished = True
        yield b"data: [DONE]\n\n"

    async def aclose(self) -> None:
        self.closed = True


def logprob_body(top: dict[str, float]) -> dict:
    return {
        "choices": [
            {
                "message": {"content": "A"},
                "logprobs": {
                    "content": [
                        {
                            "token": "A",
                            "logprob": 0.0,
                            "top_logprobs": [{"token": k, "logprob": v} for k, v in top.items()],
                        }
                    ]
                },
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 1},
    }


class FakeServer:
    """Scripted /chat/completions. Queue behaviours by kind; records every request body."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.stream_scripts: list[Any] = []  # list[str] | GatedStream | Exception
        self.complete_texts: list[str] = []
        self.logprob_fn: Callable[[dict], dict[str, float] | None] | None = None
        self.reject_logprobs = False
        self.reject_prefill = False
        self.fail_status: list[int] = []
        self.auth_headers: list[str | None] = []
        self.stream_usage = {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.0001}

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        self.auth_headers.append(request.headers.get("authorization"))
        if self.fail_status:
            return httpx.Response(self.fail_status.pop(0), text="boom")
        if body.get("stream"):
            script = self.stream_scripts.pop(0) if self.stream_scripts else []
            if isinstance(script, GatedStream):
                self.last_stream = script
                return httpx.Response(
                    200, stream=script, headers={"content-type": "text/event-stream"}
                )
            return httpx.Response(
                200,
                content=sse_bytes(script, self.stream_usage),
                headers={"content-type": "text/event-stream"},
            )
        if body.get("logprobs"):
            if self.reject_logprobs:
                return httpx.Response(400, text="logprobs unsupported")
            if self.reject_prefill and body["messages"][-1]["role"] == "assistant":
                return httpx.Response(400, text="prefill unsupported")
            top = (
                self.logprob_fn(body)
                if self.logprob_fn
                else {"A": math.log(0.9), "B": math.log(0.1)}
            )
            if top is None:
                return httpx.Response(200, json={"choices": [{"message": {"content": "A"}}]})
            return httpx.Response(200, json=logprob_body(top))
        if self.reject_prefill and body["messages"][-1]["role"] == "assistant":
            return httpx.Response(400, text="prefill unsupported")
        text = self.complete_texts.pop(0) if self.complete_texts else "A"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": text}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 2, "cost": 0.00002},
            },
        )

    def llm(self, tmp_path: Path, model: str = "m", base_url: str = "http://fake.test/v1") -> LLM:
        return LLM(
            ModelConfig(base_url, model, SECRET),
            transport=self.transport(),
            cache_dir=tmp_path,
            max_retries=1,
        )


# --------------------------------------------------------------------------- fake desktop


def el(id_: str, role: str, name: str | None = None, text: str | None = None, **kw) -> Element:
    return Element(
        id=id_, role=role, name=name, text=text, actions=kw.pop("actions", ("click",)), **kw
    )


class FakeDesk:
    """Minimal Desktop double; ``on_click`` / ``on_key`` / ``on_launch`` callbacks mutate it."""

    BOUNDS_ARE_SCREEN = True

    def __init__(
        self, elements: list[Element] | None = None, window: str = "Home", app: str = "test.app"
    ):
        self.elements = list(elements or [])
        self.window = window
        self.app = app
        self.focused: str | None = None
        self.calls: list[tuple] = []
        self.on_click: dict[str, Callable[[FakeDesk], None]] = {}
        self.on_key: dict[str, Callable[[FakeDesk], None]] = {}
        self.on_launch: dict[str, Callable[[FakeDesk], None]] = {}
        self.on_type: Callable[[FakeDesk, str, str | None], None] | None = None
        self.first_action = asyncio.Event()
        self.snap_n = 0
        self.shot = Image(b"\xff\xd8fake", 1, 1)
        self.shot_error: Exception | None = None
        self.shots = 0

    async def start(self) -> None: ...
    async def close(self) -> None: ...

    async def snapshot(
        self, scope="focused_window", *, max_nodes: int = 400, window: str | None = None
    ) -> Snapshot:
        self.snap_n += 1
        return Snapshot(
            id=f"s{self.snap_n}",
            app=self.app,
            window=self.window,
            elements=list(self.elements),
            focused=self.focused,
        )

    async def find(self, query, *, role=None, limit=10):
        return [e for e in self.elements if query.lower() in (e.name or "").lower()][:limit]

    def _done(self, call: tuple, ok: bool = True, detail: str = "") -> ActionResult:
        self.calls.append(call)
        self.first_action.set()
        return ActionResult(ok=ok, detail=detail)

    async def click(self, target, *, button="left", count=1, observe=False, relative=False):
        if isinstance(target, tuple):
            return self._done(("click_xy", target, relative, button, count))
        if isinstance(target, str) and not any(e.id == target for e in self.elements):
            return self._done(("click", target), False, "no such element")
        r = self._done(("click", target, button, count))
        if target in self.on_click:
            self.on_click[target](self)
        return r

    async def type(self, text, *, into=None, observe=False):
        r = self._done(("type", text, into))
        if self.on_type:
            self.on_type(self, text, into)
        return r

    async def set_value(self, target, value, *, observe=False):
        return self._done(("set_value", target, value))

    async def key(self, combo, *, observe=False):
        r = self._done(("key", combo))
        if combo in self.on_key:
            self.on_key[combo](self)
        return r

    async def scroll(self, target, dy, *, observe=False):
        return self._done(("scroll", target, dy))

    async def launch(self, app, *, wait_window: float = 10.0):
        r = self._done(("launch", app))
        if app in self.on_launch:
            self.on_launch[app](self)
        return r

    async def open(self, uri):
        return self._done(("open", uri))

    async def windows(self):
        return [{"title": self.window}]

    async def drag(self, start, end, *, relative=False, observe=False):
        return self._done(("drag", start, end, relative))

    async def screenshot(self, *, window_only=True, max_width=1280):
        self.shots += 1
        if self.shot_error is not None:
            raise self.shot_error
        return self.shot

    async def doctor(self):
        return {}
