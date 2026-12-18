"""Compare speech models on the recorded clips: accuracy (word errors, names), speed, cost.
Usage (repo root, OPENROUTER_API_KEY in .env): stt_cloud_bench.py [model,model,...]
(default: the shortlist below). Clips from record_clips.py; a run costs about $0.03."""

import json
import re
import statistics as st
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import repeat
from pathlib import Path

import httpx

sys.path.insert(0, "src")
import os

from swoopr.config import load_env

load_env()
KEY = (
    os.environ.get("OPENROUTER_API_KEY")
    or os.environ.get("SWOOPR_STT_API_KEY")
    or os.environ.get("SWOOPR_API_KEY")
)
BASE = "https://openrouter.ai/api/v1"
CLIPS = Path(os.environ.get("CLIPS", "tests/results/clips"))
KEYTERMS = {
    "openai/gpt-transcribe",
    "deepgram/nova-3",
    "elevenlabs/scribe-v2",
    "mistralai/voxtral-mini-transcribe-3-0",
    "nvidia/nemotron-3.5-transcribe",
    "microsoft/mai-transcribe-2.5",
    "assemblyai/universal-3-6-pro",
}
SHORT = [
    "chat:mistralai/voxtral-small-24b-2507",
    "mistralai/voxtral-small-24b-2507-stt",
    "mistralai/voxtral-mini-transcribe-3-0",
    "openai/whisper-large-v3-turbo",
    "openai/gpt-transcribe",
    "openai/gpt-4o-mini-transcribe",
    "nvidia/parakeet-tdt-0.6b-v3",
    "deepgram/nova-3",
    "elevenlabs/scribe-v2",
    "nvidia/nemotron-3.5-transcribe",
    "qwen/qwen3-asr-1.7b",
    "cohere/transcribe-2",
    "local:moonshine",
]


def hints():
    from swoopr.desktop.launch import list_desktop_apps

    names = ["Swoopr", "Claude"] + [str(a.get("name") or "") for a in list_desktop_apps()][:80]
    return list(dict.fromkeys(n for n in names if n))[:40]


HINTS = hints()
http = httpx.Client(timeout=60)
_local = {}
_lock = threading.Lock()


def run(model, wav):
    """-> (text, seconds, cost)"""
    t = time.perf_counter()
    if model == "local:moonshine":
        with _lock:
            if "m" not in _local:
                from swoopr.voice.stt.moonshine import MoonshineEngine

                _local["m"] = MoonshineEngine("en")
                _local["m"].load()
            from swoopr.voice.mic import read_wav

            t = time.perf_counter()
            return _local["m"].transcribe(read_wav(str(wav))), time.perf_counter() - t, 0.0
    if model.startswith("chat:"):
        from swoopr.voice.mic import read_wav
        from swoopr.voice.stt.cloud import ChatAudioEngine

        e = ChatAudioEngine(BASE, KEY, model[5:], "en", client=http)
        e.hints = HINTS
        body = e.build_payload(read_wav(str(wav)))
        r = http.post(
            f"{BASE}/chat/completions", headers={"Authorization": f"Bearer {KEY}"}, json=body
        )
        r.raise_for_status()
        j = r.json()
        txt = j["choices"][0]["message"].get("content") or ""
        return txt, time.perf_counter() - t, float((j.get("usage") or {}).get("cost") or 0)
    data = {"model": model, "language": "en"}
    if model in KEYTERMS:
        data["keyterms[]"] = HINTS
    r = http.post(
        f"{BASE}/audio/transcriptions",
        headers={"Authorization": f"Bearer {KEY}"},
        data=data,
        files={"file": (wav.name, wav.read_bytes(), "audio/wav")},
    )
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code} {r.text[:200]}")
    j = r.json()
    return (
        j.get("text", ""),
        time.perf_counter() - t,
        float((j.get("usage") or {}).get("cost") or 0),
    )


NUM = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five"}


def norm(s):
    s = s.lower().replace("-", " ")
    s = re.sub(r"[^\w\s']", " ", s)
    return [NUM.get(w, w) for w in s.split()]


def wer(ref, hyp):
    r, h = norm(ref), norm(hyp)
    d = list(range(len(h) + 1))
    for i in range(1, len(r) + 1):
        prev, d[0] = d[0], i
        for j in range(1, len(h) + 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (r[i - 1] != h[j - 1]))
            prev, d[j] = d[j], cur
    return d[len(h)], len(r)


NAMES = [
    "Claude",
    "StudyWise",
    "Zen Browser",
    "LM Studio",
    "Qwen",
    "YouTube",
    "System Monitor",
    "AnyDesk",
    "Zutty",
    "Polytechnic of Turin",
    "Mathematical Analysis",
]


def names_in(ref):
    return [n for n in NAMES if n.lower() in ref.lower()]


def has(name, hyp):
    def k(x):
        return re.sub(r"[\s\-_.]", "", x.lower())

    return k(name) in k(hyp)


def main():
    truth = [
        dict(c, text=c.get("said", c["text"]))
        for c in json.loads((CLIPS / "truth.json").read_text())
        if not c.get("skip")
    ]
    models = sys.argv[1].split(",") if len(sys.argv) > 1 else SHORT
    res = {m: [] for m in models}

    def job(m, c):
        try:
            txt, sec, cost = run(m, CLIPS / c["file"])
        except Exception as e:  # noqa: BLE001
            txt, sec, cost = f"<ERROR {e}>", float("nan"), 0.0
        res[m].append((c, txt.strip(), sec, cost))

    with ThreadPoolExecutor(2) as ex:
        for c in truth:  # one clip at a time, all models together: same moment for each
            list(ex.map(job, [m for m in models if m != "local:moonshine"], repeat(c)))
            if "local:moonshine" in models:
                job("local:moonshine", c)
    rows = []
    for m in models:
        errs = refs = nm = nt = 0
        secs = []
        cost = 0
        bad = []
        for c, txt, sec, cst in res[m]:
            e, n = wer(c["text"], txt)
            errs += e
            refs += n
            for name in names_in(c["text"]):
                nt += 1
                nm += has(name, txt)
            if sec == sec:
                secs.append(sec)
            cost += cst
            if e:
                bad.append((c["text"], txt))
        rows.append(
            (
                errs / max(refs, 1),
                m,
                nm,
                nt,
                st.median(secs) if secs else float("nan"),
                max(secs) if secs else float("nan"),
                cost,
                bad,
            )
        )
    rows.sort()
    print(f"\n{'model':42} {'word err':>8} {'names':>7} {'median':>7} {'max':>6} {'cost $':>8}")
    for w, m, nm, nt, med, mx, cost, _ in rows:
        print(f"{m:42} {w:8.1%} {nm:>3}/{nt:<3} {med:6.2f}s {mx:5.1f}s {cost:8.5f}")
    print("\nMistakes:")
    for _w, m, *_, bad in rows:
        for ref, hyp in bad:
            print(f"  {m:38} | {ref!r} -> {hyp[:100]!r}")
    out = {m: [(c["file"], t, s, k) for c, t, s, k in v] for m, v in res.items()}
    (CLIPS / f"bench_{int(time.time())}.json").write_text(json.dumps(out, indent=1))


main()
