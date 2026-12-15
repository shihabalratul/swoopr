"""Silero VAD via its ONNX model + onnxruntime (no torch), and a start/end-of-speech segmenter."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

CHUNK = 512  # samples @ 16 kHz = 32 ms
SAMPLE_RATE = 16000
CHUNK_MS = CHUNK * 1000 // SAMPLE_RATE
_CTX = 64


def default_model_path() -> Path:
    """Vendored silero_vad.onnx (MIT); falls back to the ``silero_vad`` pip package if present."""
    p = Path(__file__).parent / "data" / "silero_vad.onnx"
    if p.is_file():
        return p
    from importlib.resources import files

    return Path(str(files("silero_vad.data") / "silero_vad.onnx"))


class SileroVAD:
    """Speech probability for 512-sample chunks of 16 kHz mono float32 audio."""

    def __init__(self, model_path: str | Path | None = None) -> None:
        import numpy as np
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = opts.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(
            str(model_path or default_model_path()), opts, providers=["CPUExecutionProvider"]
        )
        self._np = np
        self._sr = np.array(SAMPLE_RATE, np.int64)
        self.reset()

    def reset(self) -> None:
        np = self._np
        self._state = np.zeros((2, 1, 128), np.float32)
        self._ctx = np.zeros((1, _CTX), np.float32)

    def __call__(self, chunk) -> float:
        np = self._np
        if len(chunk) != CHUNK:
            raise ValueError(f"VAD needs exactly {CHUNK} samples, got {len(chunk)}")
        x = np.concatenate([self._ctx, chunk[None].astype(np.float32)], axis=1)
        out, self._state = self._sess.run(None, {"input": x, "state": self._state, "sr": self._sr})
        self._ctx = x[:, -_CTX:]
        return float(out[0, 0])


@dataclass
class VadEvent:
    kind: str  # "start" | "end"
    preroll: object | None = None  # start: float32 audio preceding (and incl.) onset
    duration_ms: int = 0  # end: speech duration incl. trailing silence
    forced: bool = False  # end: hit max_utterance_s


class VadSegmenter:
    """Turns per-chunk speech probabilities into start/end events.

    onset: prob >= threshold for ``onset_chunks`` consecutive chunks (default 2 = 64 ms).
    offset: prob < neg_threshold for ``min_silence_ms``.
    """

    def __init__(
        self,
        prob_fn: Callable[[object], float] | None = None,
        *,
        threshold: float = 0.5,
        neg_threshold: float | None = None,
        min_silence_ms: int = 600,
        onset_chunks: int = 2,
        preroll_ms: int = 300,
        max_utterance_s: float = 20.0,
    ) -> None:
        self.prob_fn = prob_fn
        self.threshold = threshold
        self.neg_threshold = threshold - 0.15 if neg_threshold is None else neg_threshold
        self.min_silence_ms = min_silence_ms
        self.onset_chunks = onset_chunks
        self.max_utterance_s = max_utterance_s
        self._preroll: deque = deque(maxlen=max(preroll_ms // CHUNK_MS, onset_chunks))
        self.reset()

    def _prob(self, chunk) -> float:
        if self.prob_fn is None:
            self.prob_fn = SileroVAD()
        return self.prob_fn(chunk)

    def reset(self) -> None:
        self.active = False
        self.speech_chunks = 0  # chunks since onset (while active)
        self._hits = 0
        self._silence = 0
        self._chunks = 0
        self._preroll.clear()
        if hasattr(self.prob_fn, "reset"):
            self.prob_fn.reset()

    def process(self, chunk) -> list[VadEvent]:
        import numpy as np

        p = self._prob(chunk)
        events: list[VadEvent] = []
        if not self.active:
            self._preroll.append(chunk)
            self._hits = self._hits + 1 if p >= self.threshold else 0
            if self._hits >= self.onset_chunks:
                self.active = True
                self._hits = self._silence = 0
                self.speech_chunks = self._chunks = len(self._preroll)
                events.append(VadEvent("start", np.concatenate(list(self._preroll))))
                self._preroll.clear()
            return events
        self._chunks += 1
        self.speech_chunks += 1
        if p < self.neg_threshold:
            self._silence += 1
        elif p >= self.threshold:
            self._silence = 0
        dur = self._chunks * CHUNK_MS
        if self._silence * CHUNK_MS >= self.min_silence_ms:
            events.append(VadEvent("end", duration_ms=dur))
        elif dur >= self.max_utterance_s * 1000:
            events.append(VadEvent("end", duration_ms=dur, forced=True))
        if events:
            self.active = False
            self._silence = self._chunks = self.speech_chunks = 0
            if hasattr(self.prob_fn, "reset"):
                self.prob_fn.reset()
        return events
