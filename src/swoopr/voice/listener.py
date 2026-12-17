"""VAD-gated listening loop: audio chunks in, final transcripts out, barge-in events."""

from __future__ import annotations

import concurrent.futures
import threading
import time
from collections.abc import Callable, Iterable

from swoopr.voice.stt.base import SpeechEngine
from swoopr.voice.vad import CHUNK_MS, VadSegmenter


class Listener:
    """Feeds audio to a :class:`SpeechEngine` between VAD start/end of speech.

    Callbacks (all optional, called from the listener thread):
      on_speech_start()            - VAD onset
      on_speech_end()              - VAD end of speech (before transcription)
      on_partial(text)             - streaming engines only
      on_final(text)               - one per utterance (empty transcripts are dropped)
      on_barge_in()                - speech began while ``is_busy()`` is true (an action is
                                     running / TTS playing); fires once per utterance after
                                     ``barge_in_ms`` of speech to ignore clicks and coughs.
    ``on_final`` is invoked after ``engine.stop()``; for non-streaming engines that call blocks
    the loop (the mic queue buffers meanwhile).
    """

    def __init__(
        self,
        engine: SpeechEngine,
        segmenter: VadSegmenter | None = None,
        *,
        min_silence_ms: int = 600,
        min_speech_ms: int = 160,
        barge_in_ms: int = 150,
        is_busy: Callable[[], bool] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        on_partial: Callable[[str], None] | None = None,
        on_final: Callable[[str], None] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        on_speech_end: Callable[[], None] | None = None,
    ) -> None:
        self.engine = engine
        self.seg = segmenter or VadSegmenter(min_silence_ms=min_silence_ms)
        self.min_speech_ms = min_speech_ms
        self.barge_in_ms = barge_in_ms
        self.is_busy = is_busy or (lambda: False)
        self.on_speech_start = on_speech_start
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_barge_in = on_barge_in
        self.on_speech_end = on_speech_end
        self._barged = False
        self._busy_at_start = False
        self._mic = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_final_latency_ms: float | None = None  # end-of-speech -> text (engine.stop())
        self.early_ms = 150  # pause length that starts an early transcription
        self._early: concurrent.futures.Future | None = None
        self.early_hits = 0

    def process(self, chunk) -> None:
        was_active = self.seg.active
        events = self.seg.process(chunk)
        if was_active:
            self.engine.feed(chunk)
            if self.seg.active:  # not on the chunk that ends the sentence (counter reset)
                self._early_check()
        for ev in events:
            if ev.kind == "start":
                self._barged = False
                self._busy_at_start = bool(self.is_busy())
                if self.on_speech_start:
                    self.on_speech_start()
                self.engine.start(self.on_partial, None)
                self.engine.feed(ev.preroll)
            else:
                if self.on_speech_end:
                    self.on_speech_end()
                self._finish(ev.duration_ms)
        if (
            self.seg.active
            and not self._barged
            and self._busy_at_start
            and self.seg.speech_chunks * CHUNK_MS >= self.barge_in_ms
        ):
            self._barged = True
            if self.on_barge_in:
                self.on_barge_in()

    def _early_check(self) -> None:
        """Streaming for batch engines: at the first short pause, send what was said so far.
        If the pause turns into the end of the sentence, that text is already (nearly) back;
        if speech resumes, the early result is dropped."""
        if self.engine.streaming or not hasattr(self.engine, "transcribe_prefix"):
            return
        silent_ms = self.seg._silence * CHUNK_MS
        if silent_ms == 0:
            self._early = None  # speaking again: any early result is stale
            return
        if self._early is None and silent_ms >= self.early_ms:
            n = self.engine.snapshot_len()
            fut: concurrent.futures.Future = concurrent.futures.Future()

            def work() -> None:
                try:
                    fut.set_result(self.engine.transcribe_prefix(n))
                except Exception as e:  # noqa: BLE001
                    fut.set_exception(e)

            threading.Thread(target=work, name="stt-early", daemon=True).start()
            self._early = fut

    def _finish(self, duration_ms: int) -> None:
        early, self._early = self._early, None
        if duration_ms - self.seg.min_silence_ms < self.min_speech_ms:
            self.engine.cancel()
            return
        t0 = time.perf_counter()
        text = None
        if early is not None:
            try:
                text = early.result(timeout=20)
                self.engine.cancel()
                self.early_hits += 1
            except Exception:  # noqa: BLE001
                text = None
        if text is None:
            text = self.engine.stop()
        self.last_final_latency_ms = (time.perf_counter() - t0) * 1000
        if text and self.on_final:
            self.on_final(text)

    # -- loops -----------------------------------------------------------
    def run(self, chunks: Iterable) -> None:
        for c in chunks:
            if self._stop.is_set():
                break
            self.process(c)

    def start(self, mic) -> None:
        """Run in a background thread against ``mic`` (a Microphone)."""
        self._stop.clear()
        mic.start()
        self._thread = threading.Thread(
            target=self.run, args=(mic.chunks(),), name="swoopr-listener", daemon=True
        )
        self._thread.start()
        self._mic = mic

    def stop(self) -> None:
        self._stop.set()
        if self._mic is not None:
            self._mic.stop()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
