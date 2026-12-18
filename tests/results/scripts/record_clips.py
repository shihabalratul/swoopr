"""Record your voice for the speech-model comparison. Each sentence becomes one WAV clip
(16 kHz mono, cut by Swoopr's own speech detector) in tests/results/clips (or $CLIPS),
next to the sentence that was meant. Nothing leaves this computer here. Run from the repo root.
If you said something else, set "said" for that clip in truth.json; "skip": true leaves it out."""

import json
import os
import queue
import sys
from pathlib import Path

sys.path.insert(0, "src")
from swoopr.voice.listener import Listener
from swoopr.voice.mic import Microphone
from swoopr.voice.stt.base import SpeechEngine
from swoopr.voice.stt.cloud import wav_bytes

OUT = Path(os.environ.get("CLIPS", "tests/results/clips"))
SENTENCES = [
    "Open Claude and tell it hi.",
    "Ask him which model is the bottleneck.",
    "Open StudyWise and go to Mathematical Analysis 1.",
    "Go to the Polytechnic of Turin website in Zen Browser.",
    "Scroll down a little bit.",
    "No, no, the other one.",
    "Open LM Studio and load the Qwen model.",
    "Search YouTube for lo-fi music.",
    "Close System Monitor.",
    "Tell Claude that the decision model might be the bottleneck.",
    "Yes.",
    "Open AnyDesk and Zutty.",
    "I think we should test this later, it's getting late.",
    "Make the StudyWise app full screen, it's not covering the whole window.",
]


class Capture(SpeechEngine):
    def __init__(self):
        super().__init__("en")
        self.got = queue.Queue()

    def _transcribe(self, audio):
        self.got.put(audio)
        return "captured"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    eng = Capture()
    # A longer pause than the app (1.2 s) so a sentence with a breath in it stays one clip.
    lis = Listener(eng, min_speech_ms=300, min_silence_ms=1200)
    lis.early_ms = 10**9  # no early transcriptions: we only want the audio
    lis.start(Microphone(None))
    print("\nSpeak each sentence the way you normally talk to Swoopr.")
    print("After each one: Enter = next, r = say it again, q = stop.\n")
    meta = []
    i = 0
    try:
        while i < len(SENTENCES):
            s = SENTENCES[i]
            while not eng.got.empty():
                eng.got.get()
            print(f"[{i + 1}/{len(SENTENCES)}]  Say:  {s}")
            try:
                audio = eng.got.get(timeout=30)
            except queue.Empty:
                print("   (heard nothing in 30 s - try again)")
                continue
            dur = len(audio) / 16000
            ans = input(f"   got {dur:.1f} s of audio.  Enter / r / q: ").strip().lower()
            if ans == "q":
                break
            if ans == "r":
                continue
            f = OUT / f"clip{i + 1:02d}.wav"
            f.write_bytes(wav_bytes(audio))
            meta.append({"file": f.name, "text": s, "seconds": round(dur, 2)})
            i += 1
    finally:
        lis.stop()
        (OUT / "truth.json").write_text(json.dumps(meta, indent=1))
    print(f"\nSaved {len(meta)} clips. Next: python tests/results/scripts/stt_cloud_bench.py")


main()
