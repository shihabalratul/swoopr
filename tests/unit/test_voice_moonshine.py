"""Real Moonshine inference (downloads ~143 MB on first run into SWOOPR_DATA_DIR)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow


def test_moonshine_english_end_to_end(tmp_path, monkeypatch):
    moonshine_voice = pytest.importorskip("moonshine_voice")
    from swoopr.voice.listener import Listener
    from swoopr.voice.mic import iter_chunks, read_wav
    from swoopr.voice.registry import create_engine

    wav = Path(moonshine_voice.__file__).parent / "assets" / "two_cities.wav"
    audio = read_wav(str(wav))[: 16000 * 8]
    eng = create_engine("en", "local")
    partials: list[str] = []
    finals: list[str] = []
    L = Listener(eng, on_partial=partials.append, on_final=finals.append)
    t0 = time.perf_counter()
    L.run(iter_chunks(audio, pad_silence_ms=1200))
    assert finals, "no transcript"
    assert "best of times" in " ".join(finals).lower()
    assert partials
    assert L.last_final_latency_ms < 1500, time.perf_counter() - t0
    eng.close()
