"""Local engine: NVIDIA Parakeet TDT 0.6B v3 through ``onnx-asr`` (25 European languages).

On a Ryzen 7 4700U (CPU only) it was as accurate as its cloud version (9.3% words wrong on
recorded commands vs 31% for Moonshine) at 0.42 s median per command, using ~2.9 GB of RAM;
see tests/results/speech-recognition.md. The full-precision model is used: the int8 build
produced nonsense on that CPU.
"""

from __future__ import annotations

import os
from pathlib import Path

from swoopr.voice.stt.base import SAMPLE_RATE, SpeechEngine

MODEL = "nemo-parakeet-tdt-0.6b-v3"
LANGS = frozenset(
    [
        "bg",
        "hr",
        "cs",
        "da",
        "nl",
        "en",
        "et",
        "fi",
        "fr",
        "de",
        "el",
        "hu",
        "it",
        "lv",
        "lt",
        "mt",
        "pl",
        "pt",
        "ro",
        "sk",
        "sl",
        "es",
        "sv",
        "ru",
        "uk",
    ]
)
APPROX_MB = 3000


def model_dir() -> Path:
    """``$SWOOPR_PARAKEET_DIR`` or ``<data dir>/models/parakeet-tdt-0.6b-v3``; downloaded on
    first use when missing (not created here: onnx-asr downloads only into a new folder)."""
    from swoopr.voice.models import models_dir

    env = os.environ.get("SWOOPR_PARAKEET_DIR")
    return Path(env) if env else models_dir() / "parakeet-tdt-0.6b-v3"


class ParakeetEngine(SpeechEngine):
    name = "parakeet"
    streaming = False

    def __init__(self, language: str = "en", *, threads: int = 4) -> None:
        super().__init__(language)
        self.threads = threads  # 4 of 8 cores was as fast as all 8 and leaves the desktop room
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        import onnx_asr
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = self.threads
        self._model = onnx_asr.load_model(MODEL, model_dir(), sess_options=so)

    def _transcribe(self, audio) -> str:
        self.load()
        return str(self._model.recognize(audio, sample_rate=SAMPLE_RATE) or "")
