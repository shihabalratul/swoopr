"""The SpeechEngine interface.

Audio is always mono float32 at 16 kHz. Lifecycle for one utterance::

    engine.start(on_partial, on_final)   # open a session
    engine.feed(chunk)                   # any number of times
    text = engine.stop()                 # finalize; also fires on_final(text)

Engines that cannot stream (Whisper, HTTP APIs) buffer audio in ``feed`` and
transcribe in ``stop``. ``transcribe(audio)`` is the one-shot helper.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

TextCallback = Callable[[str], None]
SAMPLE_RATE = 16000
MAX_WORDS_PER_S = 5.0  # fast speech is ~3-4 words/s


def plausible(text: str, seconds: float) -> str:
    """The text, or "" when it has far more words than the audio could hold: a model that
    answered or made up text (a podcast intro, "Here are the steps: ...") instead of
    transcribing."""
    return text if len(text.split()) <= 4 + MAX_WORDS_PER_S * seconds else ""


class SpeechEngine:
    """Base class; subclasses implement ``_transcribe`` (batch) or override the session methods."""

    name = "base"
    streaming = False

    def __init__(self, language: str = "en") -> None:
        self.language = language
        self._on_partial: TextCallback | None = None
        self._on_final: TextCallback | None = None
        self._buf: list[np.ndarray] = []

    # -- lifecycle -------------------------------------------------------
    def load(self) -> None:
        """Load/download the model eagerly (optional; ``start`` loads lazily)."""

    def close(self) -> None:
        """Release resources."""

    # -- session ---------------------------------------------------------
    def start(
        self, on_partial: TextCallback | None = None, on_final: TextCallback | None = None
    ) -> None:
        self._on_partial, self._on_final = on_partial, on_final
        self._buf = []

    def feed(self, pcm: np.ndarray) -> None:
        self._buf.append(pcm)

    def stop(self) -> str:
        import numpy as np

        audio = np.concatenate(self._buf) if self._buf else np.zeros(0, np.float32)
        self._buf = []
        text = self._transcribe(audio).strip() if audio.size else ""
        text = plausible(text, audio.size / SAMPLE_RATE)
        if self._on_final and text:
            self._on_final(text)
        return text

    def cancel(self) -> None:
        """Drop the current session without producing a final."""
        self._buf = []

    # -- early transcription (batch engines) ---------------------------------
    def snapshot_len(self) -> int:
        return len(self._buf)

    def transcribe_prefix(self, n: int) -> str:
        """Transcribe the first ``n`` fed chunks (thread-safe read; used to start early)."""
        import numpy as np

        chunks = list(self._buf[:n])
        audio = np.concatenate(chunks) if chunks else np.zeros(0, np.float32)
        text = self._transcribe(audio).strip() if audio.size else ""
        return plausible(text, audio.size / SAMPLE_RATE)

    # -- one-shot --------------------------------------------------------
    def transcribe(self, audio: np.ndarray) -> str:
        self.start()
        self.feed(audio)
        return self.stop()

    def _transcribe(self, audio: np.ndarray) -> str:  # pragma: no cover - abstract
        raise NotImplementedError

    def _emit_partial(self, text: str) -> None:
        if self._on_partial and text:
            self._on_partial(text)
