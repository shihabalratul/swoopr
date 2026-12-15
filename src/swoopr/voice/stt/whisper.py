"""Offline fallback for languages without a Moonshine model: faster-whisper (CTranslate2, int8)."""

from __future__ import annotations

from swoopr.voice.stt.base import SpeechEngine

AUTO = {"", "auto", "none"}


def download_model(size: str, on_progress=None):
    """Fetch the CT2 model into the Swoopr data dir (returns its path)."""
    from faster_whisper.utils import download_model as _dl

    from swoopr.voice.models import models_dir

    if on_progress:
        on_progress(0.0, size)
    path = _dl(size, cache_dir=str(models_dir("whisper")))
    if on_progress:
        on_progress(1.0, size)
    return path


class WhisperEngine(SpeechEngine):
    name = "whisper"

    def __init__(
        self,
        language: str = "en",
        model: str = "base",
        *,
        compute_type: str = "int8",
        cpu_threads: int = 0,
        on_progress=None,
    ) -> None:
        super().__init__(language)
        self.model = model
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self._on_progress = on_progress
        self._wm = None

    def load(self) -> None:
        if self._wm is not None:
            return
        from faster_whisper import WhisperModel

        path = download_model(self.model, self._on_progress)
        self._wm = WhisperModel(
            path, device="cpu", compute_type=self.compute_type, cpu_threads=self.cpu_threads
        )

    def _transcribe(self, audio) -> str:
        self.load()
        lang = None if self.language.lower() in AUTO else self.language
        segs, _ = self._wm.transcribe(
            audio, language=lang, beam_size=1, without_timestamps=True, vad_filter=False
        )
        return " ".join(s.text.strip() for s in segs)

    def close(self) -> None:
        self._wm = None
