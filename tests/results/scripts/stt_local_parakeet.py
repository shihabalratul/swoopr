"""Parakeet TDT 0.6B v3 on this laptop's CPU (onnx-asr): load time, per-clip latency, accuracy, RAM.
Usage (repo root): pip install "onnx-asr[cpu,hub]" in a separate venv, then
stt_local_parakeet.py [fp32|int8] [threads]. Downloads the model (fp32 about 3 GB) on first run.
Note: the int8 build produced nonsense on a Ryzen 7 4700U (onnxruntime 1.32); use fp32."""

import json
import os
import re
import resource
import statistics as st
import sys
import time
import wave
from pathlib import Path

import numpy as np
import onnx_asr
import onnxruntime as ort

Q = sys.argv[1] if len(sys.argv) > 1 else "fp32"
TH = int(sys.argv[2]) if len(sys.argv) > 2 else 0
CLIPS = Path(os.environ.get("CLIPS", "tests/results/clips"))
NUM = {"1": "one"}


def norm(s):
    return [NUM.get(w, w) for w in re.sub(r"[^\w\s']", " ", s.lower().replace("-", " ")).split()]


def wer(r, h):
    r, h = norm(r), norm(h)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)], len(r)


def read(p):
    with wave.open(str(p)) as w:
        a = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
        return a, w.getframerate()


so = ort.SessionOptions()
if TH:
    so.intra_op_num_threads = TH
t = time.perf_counter()
m = onnx_asr.load_model(
    "nemo-parakeet-tdt-0.6b-v3", quantization=None if Q == "fp32" else Q, sess_options=so
)
load = time.perf_counter() - t
truth = [c for c in json.loads((CLIPS / "truth.json").read_text()) if not c.get("skip")]
a, sr = read(CLIPS / truth[0]["file"])
t = time.perf_counter()
m.recognize(a, sample_rate=sr)
first = time.perf_counter() - t
E = R = 0
secs = []
ratio = []
for c in truth:
    a, sr = read(CLIPS / c["file"])
    ref = c.get("said", c["text"])
    t = time.perf_counter()
    txt = m.recognize(a, sample_rate=sr)
    dt = time.perf_counter() - t
    e, n = wer(ref, txt)
    E += e
    R += n
    secs.append(dt)
    ratio.append(dt / (len(a) / sr))
    print(
        f"  {dt:5.2f}s for {len(a) / sr:4.1f}s audio | {txt!r}"
        + ("" if not e else f"   (said: {ref!r})")
    )
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
print(
    f"\n{Q} threads={TH or 'auto'}: load {load:.1f}s, first clip {first:.2f}s, "
    f"words wrong {E / R:.1%}, median {st.median(secs):.2f}s, max {max(secs):.2f}s, "
    f"{st.median(ratio):.2f}s per audio second, peak RAM {rss:.0f} MB"
)
