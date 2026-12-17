from __future__ import annotations

import numpy as np
import pytest

from swoopr.voice.listener import Listener
from swoopr.voice.mic import RingBuffer, iter_chunks, read_wav, resample_16k
from swoopr.voice.stt.base import SpeechEngine
from swoopr.voice.vad import CHUNK, SileroVAD, VadSegmenter

ASSETS = None
try:
    from pathlib import Path

    import moonshine_voice

    ASSETS = Path(moonshine_voice.__file__).parent / "assets"
except Exception:  # pragma: no cover
    pass

needs_speech = pytest.mark.skipif(ASSETS is None, reason="moonshine-voice assets missing")


class ScriptedProb:
    """prob_fn driven by the chunk's first sample (1.0 = speech, 0.0 = silence)."""

    def __call__(self, chunk):
        return float(chunk[0])


def speech_chunk():
    return np.ones(CHUNK, np.float32)


def silence_chunk():
    return np.zeros(CHUNK, np.float32)


class FakeEngine(SpeechEngine):
    name = "fake"

    def __init__(self):
        super().__init__("en")
        self.sessions: list[int] = []
        self.cancelled = 0

    def _transcribe(self, audio):
        self.sessions.append(len(audio))
        return "hello world"

    def cancel(self):
        self.cancelled += 1
        super().cancel()


def run(listener, pattern):
    for kind, n in pattern:
        for _ in range(n):
            listener.process(speech_chunk() if kind == "s" else silence_chunk())


def mk(**kw):
    eng = FakeEngine()
    finals: list[str] = []
    ev: list[str] = []
    seg = VadSegmenter(ScriptedProb(), min_silence_ms=320)  # 10 chunks
    L = Listener(
        eng,
        seg,
        min_silence_ms=320,
        on_final=finals.append,
        on_speech_start=lambda: ev.append("start"),
        on_barge_in=lambda: ev.append("barge"),
        **kw,
    )
    return eng, L, finals, ev


def test_segmenter_start_end_and_preroll():
    seg = VadSegmenter(ScriptedProb(), min_silence_ms=320, preroll_ms=96)
    events = []
    for _ in range(5):
        events += seg.process(silence_chunk())
    for _ in range(3):
        events += seg.process(speech_chunk())
    assert [e.kind for e in events] == ["start"]
    assert len(events[0].preroll) == 3 * CHUNK  # 96 ms preroll window
    for _ in range(9):
        assert seg.process(silence_chunk()) == []
    (end,) = seg.process(silence_chunk())
    assert end.kind == "end" and not end.forced and not seg.active


def test_segmenter_single_blip_is_not_speech():
    seg = VadSegmenter(ScriptedProb())
    out = seg.process(speech_chunk()) + seg.process(silence_chunk())
    assert out == []


def test_segmenter_forces_end_at_max_utterance():
    seg = VadSegmenter(ScriptedProb(), max_utterance_s=0.5)
    ends = [e for _ in range(40) for e in seg.process(speech_chunk()) if e.kind == "end"]
    assert ends and ends[0].forced


def test_listener_final_after_silence():
    eng, L, finals, ev = mk()
    run(L, [("s", 20), ("n", 12)])
    assert finals == ["hello world"]
    assert ev == ["start"]
    assert eng.sessions and eng.sessions[0] >= 20 * CHUNK
    assert L.last_final_latency_ms is not None


def test_listener_drops_too_short_utterance():
    eng, L, finals, _ = mk(min_speech_ms=500)
    run(L, [("s", 3), ("n", 12)])
    assert finals == [] and eng.cancelled == 1


def test_barge_in_only_when_busy():
    busy = {"v": True}
    eng, L, finals, ev = mk(is_busy=lambda: busy["v"], barge_in_ms=150)
    run(L, [("s", 3)])
    assert "barge" not in ev  # < 150 ms of speech so far
    run(L, [("s", 10), ("n", 12)])
    assert ev == ["start", "barge"]
    # idle: no barge-in
    busy["v"] = False
    run(L, [("s", 15), ("n", 12)])
    assert ev == ["start", "barge", "start"]
    assert finals == ["hello world"] * 2


def test_barge_in_fires_once_per_utterance():
    eng, L, _, ev = mk(is_busy=lambda: True)
    run(L, [("s", 30), ("n", 12), ("s", 30), ("n", 12)])
    assert ev.count("barge") == 2


# ---- ring buffer / audio helpers -----------------------------------------------------------
def test_ring_buffer_wraps():
    r = RingBuffer(seconds=0.001)  # 16 samples
    r.write(np.arange(10, dtype=np.float32))
    r.write(np.arange(10, 20, dtype=np.float32))
    assert list(r.last(4)) == [16, 17, 18, 19]
    assert list(r.last(100)) == list(range(4, 20))


def test_resample_and_chunks():
    x = np.ones(48000, np.float32)
    assert len(resample_16k(x, 48000)) == 16000
    assert len(resample_16k(x, 44100)) == int(48000 * 16000 / 44100)
    chunks = list(iter_chunks(np.zeros(2000, np.float32)))
    assert len(chunks) == 3 and all(len(c) == CHUNK for c in chunks)


# ---- real Silero ONNX ----------------------------------------------------------------------
def test_silero_noise_and_silence_are_not_speech():
    vad = SileroVAD()
    assert vad(np.zeros(CHUNK, np.float32)) < 0.1
    rng = np.random.default_rng(0)
    probs = [vad((rng.standard_normal(CHUNK) * 0.01).astype(np.float32)) for _ in range(20)]
    assert max(probs) < 0.5
    with pytest.raises(ValueError):
        vad(np.zeros(100, np.float32))


@needs_speech
def test_silero_detects_real_speech_and_segments_it():
    audio = read_wav(str(ASSETS / "beckett.wav"))[: 16000 * 4]
    seg = VadSegmenter(min_silence_ms=500)
    kinds = [e.kind for c in iter_chunks(audio, pad_silence_ms=1000) for e in seg.process(c)]
    assert kinds[0] == "start" and "end" in kinds


def test_early_transcription_is_used_at_the_end_and_dropped_when_speech_resumes():
    eng, L, finals, _ = mk()
    # pause (6 chunks = 192 ms) -> early transcription starts; speech resumes -> dropped
    run(L, [("s", 20), ("n", 6), ("s", 10), ("n", 12)])
    assert finals == ["hello world"]
    assert L.early_hits == 1  # the second pause's early result was used
    # the used result covered all the speech (the stale first one did not count)
    assert max(eng.sessions) >= 30 * CHUNK
