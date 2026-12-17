"""Thin OpenAI-compatible LLM client (httpx, one shared HTTP/2 connection pool).

Works with any provider that speaks ``/chat/completions``: OpenRouter, Groq, OpenAI, Together,
Ollama, LM Studio, vLLM... The API key is only ever placed in the Authorization header; it is
never logged, repr'd or included in error messages.
"""

from __future__ import annotations

import contextlib
import json
import math
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from swoopr.config import DATA_DIR, ModelConfig

Messages = list[dict[str, Any]]


class LLMError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"LLM HTTP {status}: {message[:300]}")
        self.status = status


@dataclass
class Caps:
    """What an endpoint+model supports (probed once, cached per (base_url, model))."""

    logprobs: bool = False
    prefill: bool = False  # trailing assistant message is continued, not replied to
    probed: bool = False
    reasoning_param: bool = True  # False once the provider rejected the reasoning parameter


@dataclass
class Usage:
    kind: str  # "stream" | "complete" | "logprobs" | "probe"
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float = 0.0  # USD; provider-reported (OpenRouter) or estimated from prices
    latency_ms: float = 0.0
    first_token_ms: float | None = None
    cached_tokens: int = 0  # prompt tokens served from the provider's prompt cache


class Ledger:
    """In-memory usage ledger shared by one or more LLM clients."""

    def __init__(self) -> None:
        self.records: list[Usage] = []

    def add(self, u: Usage) -> None:
        self.records.append(u)

    @property
    def prompt_tokens(self) -> int:
        return sum(r.prompt_tokens for r in self.records)

    @property
    def completion_tokens(self) -> int:
        return sum(r.completion_tokens for r in self.records)

    @property
    def cost(self) -> float:
        return sum(r.cost for r in self.records)

    def summary(self) -> dict[str, Any]:
        return {
            "calls": len(self.records),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": round(self.cost, 6),
        }


def _without_reasoning(body: dict) -> dict:
    return {k: v for k, v in body.items() if k not in ("reasoning", "reasoning_effort")}


def _caps_key(base_url: str, model: str) -> str:
    return f"{base_url.rstrip('/')}|{model}"


class LLM:
    def __init__(
        self,
        cfg: ModelConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ledger: Ledger | None = None,
        cache_dir: Path | None = None,
        prices: tuple[float, float] | None = None,  # (usd per 1M prompt, per 1M completion)
        timeout: float = 60.0,
        max_retries: int = 2,
    ):
        self.cfg = cfg
        self.model = cfg.model
        self.ledger = ledger if ledger is not None else Ledger()
        self.prices = prices
        self.max_retries = max_retries
        self._cache_file = (cache_dir or DATA_DIR) / "llm_caps.json"
        self._caps: Caps | None = None
        _c = self._load_caps()
        self._reasoning_ok = _c.reasoning_param if _c else True
        self._openrouter = "openrouter.ai" in (urlparse(cfg.base_url).hostname or "")
        headers = {"Content-Type": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        self._client = httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout,
            transport=transport,
            http2=transport is None,
        )

    def __repr__(self) -> str:  # never include the key
        return f"LLM(base_url={self.cfg.base_url!r}, model={self.model!r})"

    async def aclose(self) -> None:
        await self._client.aclose()

    async def warm(self, timeout: float = 5.0) -> bool:
        """Open the pooled HTTP/2 connection (DNS + TCP + TLS) ahead of the first real call.
        A header-only request: no tokens, no cost. Any HTTP answer counts as warm."""
        try:
            await self._client.request("HEAD", "models", timeout=timeout)
        except Exception:  # noqa: BLE001 - best effort; the real call will retry
            return False
        return True

    # ------------------------------------------------------------------ plumbing
    def _body(self, messages: Messages, max_tokens: int, **extra: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": extra.pop("temperature", 0),
        }
        body.update({k: v for k, v in extra.items() if v is not None})
        body.update(self._reasoning_params())
        if self._openrouter:
            body["usage"] = {"include": True}
            if body.get("logprobs"):
                body["provider"] = {"require_parameters": True}
        return body

    def _reasoning_params(self) -> dict[str, Any]:
        """Hidden-reasoning control (SWOOPR_REASONING): off by default for speed."""
        mode = (self.cfg.reasoning or "off").lower()
        if mode == "default" or not self._reasoning_ok:
            return {}
        if self._openrouter:
            if mode == "off":
                return {"reasoning": {"enabled": False}}
            if mode in ("low", "medium", "high"):
                return {"reasoning": {"effort": mode}}
            return {}
        if mode in ("low", "medium", "high"):
            return {"reasoning_effort": mode}
        return {}

    def _drop_reasoning(self, status: int, text: str) -> bool:
        """True if a 400 rejected the reasoning param: disable it, cache that, caller retries."""
        if status != 400 or not self._reasoning_ok or not self._reasoning_params():
            return False
        if "reasoning" not in text.lower():
            return False
        self._reasoning_ok = False
        caps = self._caps or self._load_caps() or Caps()
        caps.reasoning_param = False
        self._save_caps(caps)
        return True

    def _record(self, kind: str, usage: dict | None, t0: float, ttft: float | None) -> Usage:
        usage = usage or {}
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        cost = usage.get("cost")
        if not isinstance(cost, (int, float)):
            cost = 0.0
            if self.prices:
                cost = (pt * self.prices[0] + ct * self.prices[1]) / 1e6
        details = usage.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
        u = Usage(kind, self.model, pt, ct, float(cost), (time.perf_counter() - t0) * 1000, ttft,
                  cached)
        self.ledger.add(u)
        return u

    async def _post(self, body: dict) -> dict:
        import asyncio

        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                r = await self._client.post("chat/completions", json=body)
            except httpx.TransportError as e:
                last = LLMError(0, f"transport error: {type(e).__name__}")
            else:
                if r.status_code < 400:
                    return r.json()
                if self._drop_reasoning(r.status_code, r.text):
                    body = _without_reasoning(body)
                    continue
                last = LLMError(r.status_code, r.text)
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise last
            if attempt < self.max_retries:
                await asyncio.sleep(0.4 * (2**attempt))
        assert last is not None
        raise last

    # ------------------------------------------------------------------ public API
    @contextlib.asynccontextmanager
    async def _open_stream(self, body: dict):
        """POST a streaming request; on a 400 about reasoning retry once without the param."""
        for attempt in (0, 1):
            async with self._client.stream("POST", "chat/completions", json=body) as r:
                if r.status_code >= 400:
                    await r.aread()
                    if attempt == 0 and self._drop_reasoning(r.status_code, r.text):
                        body = _without_reasoning(body)
                        continue
                    raise LLMError(r.status_code, r.text)
                yield r
                return

    async def stream(
        self,
        messages: Messages,
        max_tokens: int = 1024,
        *,
        json_mode: bool = False,
        temperature: float = 0,
    ) -> AsyncIterator[str]:
        """Yield content deltas as they arrive (SSE). Closing the generator closes the request."""
        body = self._body(
            messages,
            max_tokens,
            temperature=temperature,
            stream=True,
            stream_options={"include_usage": True},
            response_format={"type": "json_object"} if json_mode else None,
        )
        t0 = time.perf_counter()
        ttft: float | None = None
        usage: dict | None = None
        try:
            async with self._open_stream(body) as r:
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue  # comments / keep-alives
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except ValueError:
                        continue
                    if obj.get("usage"):
                        usage = obj["usage"]
                    for ch in obj.get("choices") or []:
                        piece = (ch.get("delta") or {}).get("content")
                        if piece:
                            if ttft is None:
                                ttft = (time.perf_counter() - t0) * 1000
                            yield piece
        finally:
            self._record("stream", usage, t0, ttft)

    async def complete(
        self,
        messages: Messages,
        max_tokens: int = 256,
        *,
        json_mode: bool = False,
        temperature: float = 0,
    ) -> str:
        body = self._body(
            messages,
            max_tokens,
            temperature=temperature,
            response_format={"type": "json_object"} if json_mode else None,
        )
        t0 = time.perf_counter()
        data = await self._post(body)
        self._record("complete", data.get("usage"), t0, None)
        try:
            return data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError):
            return ""

    # ------------------------------------------------------------------ capabilities
    @property
    def caps(self) -> Caps:
        return self._caps or Caps()

    def _load_caps(self) -> Caps | None:
        try:
            raw = json.loads(self._cache_file.read_text())
            c = raw.get(_caps_key(self.cfg.base_url, self.model))
            return Caps(**c) if c else None
        except (OSError, ValueError, TypeError):
            return None

    def _save_caps(self, caps: Caps) -> None:
        try:
            try:
                raw = json.loads(self._cache_file.read_text())
            except (OSError, ValueError):
                raw = {}
            raw[_caps_key(self.cfg.base_url, self.model)] = asdict(caps)
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._cache_file.write_text(json.dumps(raw, indent=1))
        except OSError:
            pass

    async def ensure_caps(self) -> Caps:
        """Probe (once, cached on disk) whether logprobs and assistant prefill work."""
        if self._caps is not None:
            return self._caps
        cached = self._load_caps()
        if cached and cached.probed:
            self._caps = cached
            return cached
        caps = Caps(probed=True, reasoning_param=self._reasoning_ok)
        probe = [
            {"role": "user", "content": "Pick one letter, A or B. Reply with the letter only."},
            {"role": "assistant", "content": "Answer:"},
        ]
        try:
            lp = await self._logprob_call(probe, 5, "probe")
            if lp is not None:
                caps.logprobs = True
                caps.prefill = True
        except LLMError:
            pass
        if not caps.logprobs:
            try:  # logprobs may work without prefill
                lp = await self._logprob_call(probe[:1], 5, "probe")
                caps.logprobs = lp is not None
            except LLMError:
                pass
            try:
                await self._post(self._body(probe, 1))
                caps.prefill = True
            except LLMError:
                pass
        caps.reasoning_param = self._reasoning_ok
        self._caps = caps
        self._save_caps(caps)
        return caps

    async def _logprob_call(
        self, messages: Messages, top_k: int, kind: str
    ) -> list[tuple[str, float]] | None:
        body = self._body(messages, 1, logprobs=True, top_logprobs=top_k)
        t0 = time.perf_counter()
        data = await self._post(body)
        self._record(kind if kind == "probe" else "logprobs", data.get("usage"), t0, None)
        try:
            top = data["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
            return [(t["token"], float(t["logprob"])) for t in top]
        except (KeyError, IndexError, TypeError):
            return None

    async def first_token_logprobs(
        self, messages: Messages, labels: list[str], top_k: int = 20, *, prefill: str | None = None
    ) -> dict[str, float] | None:
        """Log-probability of each label as the first generated token, or None if unsupported.

        With ``prefill`` the text is appended as an assistant turn the model continues (if the
        endpoint supports it); otherwise the messages are sent as-is.
        """
        caps = await self.ensure_caps()
        if not caps.logprobs:
            return None
        msgs = list(messages)
        if prefill and caps.prefill:
            msgs.append({"role": "assistant", "content": prefill})
        try:
            top = await self._logprob_call(msgs, top_k, "logprobs")
        except LLMError:
            return None
        if top is None:
            return None
        out: dict[str, float] = {}
        wanted = {lab.strip().lower(): lab for lab in labels}
        for tok, lp in top:
            lab = wanted.get(tok.strip().lower())
            if lab is not None and (lab not in out or lp > out[lab]):
                out[lab] = lp
        return out


def softmax_logprobs(lps: dict[str, float]) -> dict[str, float]:
    """Renormalise log-probs over just the given labels."""
    if not lps:
        return {}
    m = max(lps.values())
    exps = {k: math.exp(v - m) for k, v in lps.items()}
    z = sum(exps.values())
    return {k: v / z for k, v in exps.items()}


__all__ = [
    "LLM",
    "LLMError",
    "Caps",
    "Usage",
    "Ledger",
    "Messages",
    "softmax_logprobs",
]


class HedgedLLM:
    """A model plus a backup that is asked only when the first is slow to start.

    Provider latency comes in bursts (the same model measured 0.6 s and, minutes later, 7-15 s
    to its first token). If no text has arrived after ``after_s``, the same request goes to the
    backup too and whichever answers first is used; the other request is closed."""

    def __init__(self, primary: LLM, backup: LLM, after_s: float = 1.2):
        self.primary, self.backup, self.after_s = primary, backup, after_s
        self.won: str = ""  # "primary" | "backup": who answered the last call

    def __getattr__(self, name: str) -> Any:  # model, cfg, ledger, ... of the primary
        return getattr(self.primary, name)

    async def stream(self, messages: Messages, max_tokens: int = 1024, **kw: Any
                     ) -> AsyncIterator[str]:
        import asyncio

        q: asyncio.Queue = asyncio.Queue()

        async def pump(tag: str, llm: LLM) -> None:
            try:
                async for piece in llm.stream(messages, max_tokens, **kw):
                    await q.put((tag, piece))
                await q.put((tag, None))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the other one may still answer
                await q.put((tag, e))

        tasks = {"primary": asyncio.create_task(pump("primary", self.primary))}
        winner: str | None = None
        try:
            while True:
                timeout = self.after_s if "backup" not in tasks and winner is None else None
                try:
                    tag, piece = await asyncio.wait_for(q.get(), timeout)
                except TimeoutError:
                    tasks["backup"] = asyncio.create_task(pump("backup", self.backup))
                    continue
                if winner is None:
                    if isinstance(piece, str):
                        winner = self.won = tag
                        for t, task in tasks.items():
                            if t != tag:
                                task.cancel()
                    else:  # this one ended or failed before any text
                        tasks.pop(tag).cancel()
                        if tag == "primary" and "backup" not in tasks and not isinstance(
                                piece, type(None)):
                            tasks["backup"] = asyncio.create_task(pump("backup", self.backup))
                            continue
                        if not tasks:
                            if isinstance(piece, Exception):
                                raise piece
                            return
                        continue
                if tag != winner:
                    continue
                if piece is None:
                    return
                if isinstance(piece, Exception):
                    raise piece
                yield piece
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)

    async def complete(self, messages: Messages, max_tokens: int = 256, **kw: Any) -> str:
        import asyncio

        first = asyncio.ensure_future(self.primary.complete(messages, max_tokens, **kw))
        done, _ = await asyncio.wait({first}, timeout=self.after_s)
        if done and not first.exception():
            self.won = "primary"
            return first.result()
        second = asyncio.ensure_future(self.backup.complete(messages, max_tokens, **kw))
        pending = {second} | ({first} if not done else set())
        last: BaseException | None = first.exception() if done else None
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    if t.exception() is None and t.result():
                        self.won = "primary" if t is first else "backup"
                        return t.result()
                    last = t.exception() or last
        finally:
            for t in pending:
                t.cancel()
        if last is not None:
            raise last
        return ""
