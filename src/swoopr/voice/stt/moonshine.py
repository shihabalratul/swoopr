"""Local streaming engine: Moonshine (``moonshine-voice``), default English SMALL_STREAMING."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from swoopr.voice.stt.base import SpeechEngine, TextCallback

ProgressCallback = Callable[[float, str], None]

# Languages with long scripts need a higher token budget (docs: avoid truncation).
_NEEDS_TOKEN_BUDGET = {"ar", "ja", "zh", "ko", "uk"}


def cache_dir() -> Path:
    """Moonshine model cache: ``$MOONSHINE_VOICE_CACHE`` or ``<data dir>/models/moonshine``."""
    from swoopr.voice.models import models_dir

    env = os.environ.get("MOONSHINE_VOICE_CACHE")
    p = Path(env) if env else models_dir("moonshine")
    os.environ["MOONSHINE_VOICE_CACHE"] = str(p)
    return p


def _arch(name: str):
    from moonshine_voice.moonshine_api import ModelArch

    return getattr(ModelArch, name.upper())


def download(language: str, arch: str | None, on_progress: ProgressCallback | None = None):
    """Download (if needed) and return ``(model_path, ModelArch)``."""
    from moonshine_voice import get_model_for_language

    return get_model_for_language(
        language,
        _arch(arch) if arch else None,
        cache_root=cache_dir(),
        on_progress=on_progress,
    )


class MoonshineEngine(SpeechEngine):
    name = "moonshine"
    streaming = True

    def __init__(
        self,
        language: str = "en",
        arch: str | None = "small_streaming",
        *,
        update_interval: float = 0.3,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        super().__init__(language)
        self.arch = arch
        self.update_interval = update_interval
        self._on_progress = on_progress
        self._tr = None
        self._stream = None
        self._lines: list[str] = []

    def load(self) -> None:
        if self._tr is not None:
            return
        from moonshine_voice import Transcriber

        path, arch = download(self.language, self.arch, self._on_progress)
        options = {"vad_threshold": "0.5"}
        if self.language in _NEEDS_TOKEN_BUDGET:
            options["max_tokens_per_second"] = "13.0"
        self._tr = Transcriber(path, arch, update_interval=self.update_interval, options=options)

    def start(
        self, on_partial: TextCallback | None = None, on_final: TextCallback | None = None
    ) -> None:
        from moonshine_voice import TranscriptEventListener

        self.load()
        super().start(on_partial, on_final)
        self._lines = []
        engine = self

        class _L(TranscriptEventListener):
            def on_line_text_changed(self, event):
                engine._emit_partial(" ".join([*engine._lines, event.line.text]).strip())

            def on_line_completed(self, event):
                if event.line.text.strip():
                    engine._lines.append(event.line.text.strip())

        self._stream = self._tr.create_stream(update_interval=self.update_interval)
        self._stream.add_listener(_L())
        self._stream.start()

    def feed(self, pcm) -> None:
        if self._stream is not None:
            self._stream.add_audio(pcm.tolist(), 16000)

    def stop(self) -> str:
        if self._stream is None:
            return ""
        stream, self._stream = self._stream, None
        stream.stop()
        text = " ".join(self._lines).strip()
        if self._on_final and text:
            self._on_final(text)
        return text

    def cancel(self) -> None:
        if self._stream is not None:
            stream, self._stream = self._stream, None
            stream.stop()
        self._lines = []

    def close(self) -> None:
        self.cancel()
        if self._tr is not None:
            self._tr.close()
            self._tr = None
