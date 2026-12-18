"""Cloud STT engines. API keys come from the caller/env and are never logged.

Three modes, all taking a free-form ``language`` (ISO code, language name, or ``"auto"``):

* :class:`TranscriptionsEngine` - OpenAI-style ``POST {base_url}/audio/transcriptions``
  (OpenAI, Groq, Together, vLLM, ...).
* :class:`ChatAudioEngine` - ``POST {base_url}/chat/completions`` with an ``input_audio``
  content part (base64 WAV). Reaches audio-capable chat models, e.g. on OpenRouter.
* :class:`DeepgramEngine` - Deepgram live websocket (streaming partials/finals).
"""

from __future__ import annotations

import base64
import io
import json
import queue
import re
import threading
import wave
from typing import Any

from swoopr.voice.stt.base import SAMPLE_RATE, SpeechEngine, TextCallback

AUTO = {"", "auto", "none"}


def pcm16(audio) -> bytes:
    import numpy as np

    return (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def wav_bytes(audio, sample_rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm16(audio))
    return buf.getvalue()


class _HttpEngine(SpeechEngine):
    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        model: str,
        language: str = "auto",
        *,
        timeout: float = 30.0,
        client: Any = None,
    ) -> None:
        super().__init__(language)
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self._api_key = api_key
        self._client = client

    def __repr__(self) -> str:  # never leak the key
        return f"{type(self).__name__}({self.base_url!r}, model={self.model!r})"

    def _http(self):
        if self._client is None:
            import httpx

            self._client = httpx.Client(timeout=self.timeout)
        return self._client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None


class TranscriptionsEngine(_HttpEngine):
    name = "openai-transcriptions"

    def __init__(self, *args, **kw) -> None:
        super().__init__(*args, **kw)
        self.hints: list[str] = []  # app/window names; set by the app before listening
        self._keyterms_ok = True  # until the server refuses them

    def _post(self, wav: bytes, hints: list[str]):
        data: dict[str, Any] = {"model": self.model, "response_format": "json"}
        if self.language.lower() not in AUTO:
            data["language"] = self.language
        if hints:  # names to spell right ("Zutty", "StudyWise"); OpenRouter's keyterms
            data["keyterms[]"] = hints
        return self._http().post(
            f"{self.base_url}/audio/transcriptions",
            headers=self._headers(),
            data=data,
            files={"file": ("speech.wav", wav, "audio/wav")},
        )

    def _transcribe(self, audio) -> str:
        wav = wav_bytes(audio)
        hints = self.hints[:40] if self._keyterms_ok else []
        r = self._post(wav, hints)
        if hints and r.status_code in (400, 422):  # this model/server takes no hints
            self._keyterms_ok = False
            r = self._post(wav, [])
        r.raise_for_status()
        return r.json().get("text", "")


_META = re.compile(
    r"^\W*(?:the spoken language is\b.*|transcri(?:pt|ption|be)\b.*:?\s*$|"
    r"\(?\s*(?:silence|inaudible|no (?:clear )?(?:speech|audio)[^)]*)\s*\)?|\[.*\]|"
    r"nothing\.?)\W*$",
    re.I,
)


def clean_transcript(text: str) -> str:
    """Drop what chat models say instead of a transcript (echoed instructions, "(silence)"),
    and cut runaway repetition ("uh, uh, uh, ...") that they produce on noise."""
    t = (text or "").strip().strip('"').strip()
    if not t or _META.match(t):
        return ""
    words = t.split()
    out: list[str] = []
    run = 0
    for w in words:
        run = run + 1 if out and w.strip(",.!?").lower() == out[-1].strip(",.!?").lower() else 0
        if run < 3:  # keep at most 3 identical words in a row
            out.append(w)
    t = " ".join(out)
    return "" if _META.match(t) else t


def echoes_hints(text: str, hints: list[str]) -> bool:
    """True when a chat model returned the spelling hints it was given instead of what was said
    ("Claude, Zutty, LM-Studio, ..."): a list of three or more items, nearly all of them hints."""
    items = [i.strip(" .!?\"'").lower() for i in re.split(r"[,;\n]", text or "")]
    items = [i for i in items if i]
    if len(items) < 3 or not hints:
        return False
    known = {h.strip().lower() for h in hints}
    return sum(i in known for i in items) >= 0.7 * len(items)


class ChatAudioEngine(_HttpEngine):
    """Chat-completions with an ``input_audio`` part (OpenRouter audio models etc.)."""

    name = "chat-audio"

    def __init__(self, *args, max_tokens: int = 400, **kw) -> None:
        super().__init__(*args, **kw)
        self.max_tokens = max_tokens
        self.hints: list[str] = []  # app/window names; set by the app before listening

    def build_payload(self, audio) -> dict:
        if self.language.lower() in AUTO:
            ask = ("Transcribe the speech in this audio exactly. Output only the spoken words. "
                   "If there is no clear speech, output nothing.")
        else:
            ask = ("Transcribe the speech in this audio exactly (language code "
                   f"{self.language}). Output only the spoken words. "
                   "If there is no clear speech, output nothing.")
        ask += " Reply with only the transcript text: no commentary, no translation, no quotes."
        if self.hints:  # names on the user's screen, so "Claude" is not heard as "Cloud"
            ask += (" Names that may be spoken (spell them like this): "
                    + ", ".join(self.hints[:40]) + ".")
        return {
            "model": self.model,
            "temperature": 0,
            "max_tokens": self.max_tokens,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": ask},
                        {
                            "type": "input_audio",
                            "input_audio": {
                                "data": base64.b64encode(wav_bytes(audio)).decode(),
                                "format": "wav",
                            },
                        },
                    ],
                }
            ],
        }

    def _transcribe(self, audio) -> str:
        r = self._http().post(
            f"{self.base_url}/chat/completions",
            headers={**self._headers(), "Content-Type": "application/json"},
            content=json.dumps(self.build_payload(audio)),
        )
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise RuntimeError(f"STT chat error: {body['error'].get('message', body['error'])}")
        content = body["choices"][0]["message"].get("content") or ""
        if isinstance(content, list):  # some providers return parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        text = clean_transcript(content)
        return "" if echoes_hints(text, self.hints) else text


class DeepgramEngine(SpeechEngine):
    """Deepgram live transcription over a websocket (runs its own asyncio loop in a thread)."""

    name = "deepgram"
    streaming = True

    def __init__(
        self,
        api_key: str | None,
        language: str = "en",
        model: str = "nova-3",
        *,
        url: str = "wss://api.deepgram.com/v1/listen",
        endpointing_ms: int = 300,
    ) -> None:
        super().__init__(language)
        self._api_key = api_key
        self.model = model
        self.url = url
        self.endpointing_ms = endpointing_ms
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._finals: list[str] = []
        self._error: BaseException | None = None

    def __repr__(self) -> str:
        return f"DeepgramEngine(model={self.model!r}, language={self.language!r})"

    def _query(self) -> str:
        lang = "multi" if self.language.lower() in AUTO else self.language
        return (
            f"?model={self.model}&language={lang}&encoding=linear16&sample_rate={SAMPLE_RATE}"
            f"&channels=1&interim_results=true&endpointing={self.endpointing_ms}"
            "&smart_format=true"
        )

    def start(
        self, on_partial: TextCallback | None = None, on_final: TextCallback | None = None
    ) -> None:
        super().start(on_partial, on_final)
        self._q = queue.Queue()
        self._finals, self._error = [], None
        self._thread = threading.Thread(target=self._run, name="deepgram-stt", daemon=True)
        self._thread.start()

    def feed(self, pcm) -> None:
        self._q.put(pcm16(pcm))

    def stop(self) -> str:
        if self._thread is None:
            return ""
        self._q.put(None)
        self._thread.join(timeout=15)
        self._thread = None
        if self._error:
            raise RuntimeError(f"Deepgram error: {self._error}") from self._error
        text = " ".join(self._finals).strip()
        if self._on_final and text:
            self._on_final(text)
        return text

    def cancel(self) -> None:
        if self._thread is not None:
            self._q.put(b"__cancel__")
            self._thread.join(timeout=5)
            self._thread = None
        self._finals = []

    def _run(self) -> None:
        import asyncio

        try:
            asyncio.run(self._session())
        except BaseException as e:  # surfaced from stop()
            self._error = e

    async def _session(self) -> None:
        import asyncio

        from websockets.asyncio.client import connect

        headers = {"Authorization": f"Token {self._api_key}"} if self._api_key else {}
        async with connect(self.url + self._query(), additional_headers=headers) as ws:
            loop = asyncio.get_running_loop()
            cancelled = False

            async def pump() -> None:
                nonlocal cancelled
                while True:
                    item = await loop.run_in_executor(None, self._q.get)
                    if item == b"__cancel__":
                        cancelled = True
                        await ws.close()
                        break
                    if item is None:
                        await ws.send(json.dumps({"type": "Finalize"}))
                        await ws.send(json.dumps({"type": "CloseStream"}))
                        break
                    await ws.send(item)

            pump_task = asyncio.create_task(pump())
            try:
                async for raw in ws:
                    if isinstance(raw, bytes):
                        continue
                    d = json.loads(raw)
                    if d.get("type") != "Results":
                        continue
                    alts = d.get("channel", {}).get("alternatives") or [{}]
                    txt = (alts[0].get("transcript") or "").strip()
                    if not txt or cancelled:
                        continue
                    if d.get("is_final"):
                        self._finals.append(txt)
                        self._emit_partial(" ".join(self._finals))
                    else:
                        self._emit_partial(" ".join([*self._finals, txt]))
            finally:
                await pump_task
