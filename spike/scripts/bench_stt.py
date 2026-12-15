import time, statistics, glob, os, sys, json
import numpy as np, soundfile as sf
os.environ.setdefault("OMP_NUM_THREADS", "8")
A = sorted(glob.glob(os.path.join(os.environ["S"], "audio/16k/*.wav")))
RUNS = 5
out = []
def bench(name, load, run):
    t0 = time.perf_counter(); m = load(); lt = time.perf_counter() - t0
    for f in A:
        a, sr = sf.read(f, dtype="float32"); dur = len(a) / sr
        run(m, a)  # warmup
        ts, txt = [], ""
        for _ in range(RUNS):
            t = time.perf_counter(); txt = run(m, a); ts.append(time.perf_counter() - t)
        med = statistics.median(ts)
        r = dict(model=name, clip=os.path.basename(f), dur_s=round(dur, 2), median_ms=round(med*1000), min_ms=round(min(ts)*1000), rtf=round(med/dur, 3), load_s=round(lt, 2), text=txt.strip())
        print(json.dumps(r), flush=True); out.append(r)

which = sys.argv[1:]
if "moonshine" in which:
    from moonshine_onnx import MoonshineOnnxModel, load_tokenizer
    tok = load_tokenizer()
    for size in ("tiny", "base"):
        def run(m, a): return tok.decode_batch(m.generate(a[None, :]))[0]
        bench(f"moonshine-{size} (onnx fp32)", lambda: MoonshineOnnxModel(model_name=f"moonshine/{size}"), run)
if "whisper" in which:
    from faster_whisper import WhisperModel
    for size in ("tiny", "base", "small"):
        def run(m, a):
            segs, info = m.transcribe(a, beam_size=1, vad_filter=False)
            return f"[{info.language}] " + " ".join(s.text for s in segs)
        bench(f"faster-whisper {size} int8 (multilingual)", lambda: WhisperModel(size, device="cpu", compute_type="int8", cpu_threads=8, download_root=os.path.join(os.environ["S"], "models/whisper")), run)
