# Speech recognition

Which model turns spoken commands into text most accurately and fastest.

## Setup (2026-12-18)

- **Voice:** one speaker, speaking English, the laptop's built-in microphone, a normal room. A news video was playing in the background during one clip.
- **Clips:** 13 short commands, the kind you say to Swoopr. They include app names that are
  hard to hear: Claude, StudyWise, Zen Browser, LM Studio, Qwen, AnyDesk, Zutty. A 14th clip held
  only laughter and was left out. Each clip was scored against what was actually said.
- **Cloud models** were called through OpenRouter's `/audio/transcriptions` endpoint. The names
  of the installed apps were sent as key terms to the models that accept them.
- **Machine:** AMD Ryzen 7 4700U laptop (8 cores, AVX2), 14 GB RAM, no dedicated GPU, Fedora 44.
- **Measures:**
  - **Words wrong:** word error rate (lower is better).
  - **Names:** app and place names spelled right.
  - **Garbled:** clips where more than half the words were wrong.
  - **Time:** from sending the audio to getting the text back.
  - **Cost:** per 1,000 commands.

## Cloud and local, all models

| Model | Where | Words wrong | Names | Garbled | Median | Slowest | $ / 1000 commands |
|---|---|---|---|---|---|---|---|
| **mistralai/voxtral-mini-transcribe-3-0** | cloud | **2.3%** | 11/12 | 0 | 0.45 s | 0.8 s | 0.22 |
| openai/gpt-transcribe | cloud | 5.8% | 11/12 | 0 | 0.62 s | 0.7 s | 0.35 |
| nvidia/parakeet-tdt-0.6b-v3 | cloud | 9.3% | 9/12 | 1 | 0.54 s | 1.0 s | 0.07 |
| **nvidia/parakeet-tdt-0.6b-v3 (fp32)** | **this laptop, CPU** | **9.3%** | 9/12 | 0 | **0.42 s** | 1.2 s | free |
| nvidia/nemotron-3.5-transcribe | cloud | 10.5% | 11/12 | 0 | 0.40 s | 0.9 s | 0.07 |
| qwen/qwen3-asr-1.7b | cloud | 10.5% | 8/12 | 1 | 0.51 s | 1.1 s | 0.03 |
| mistralai/voxtral-small-24b-2507 (transcription) | cloud | 12.8% | 7/12 | 1 | 1.08 s | 1.6 s | 0.22 |
| openai/gpt-4o-mini-transcribe | cloud | 14.0% | 7/12 | 1 | 0.49 s | 0.7 s | 0.10 |
| elevenlabs/scribe-v2 | cloud | 24.4% | 12/12 | 1 | 0.59 s | 1.1 s | 0.32 |
| cohere/transcribe-2 | cloud | 25.6% | 10/12 | 2 | 0.53 s | 0.7 s | 0.11 |
| openai/whisper-large-v3-turbo | cloud | 25.6% | 8/12 | 2 | 1.21 s | 2.4 s | 0.03 |
| deepgram/nova-3 | cloud | 29.1% | 9/12 | 1 | 1.17 s | 1.8 s | 0.31 |
| Moonshine base (Swoopr's offline default) | this laptop, CPU | 31.4% | 6/12 | 3 | 0.37 s | 0.7 s | free |
| mistralai/voxtral-small-24b-2507 as a chat model | cloud | 199% | 9/12 | 2 | 0.80 s | 2.0 s | 0.40 |

Cloud times include the network round trip. Names ignore spaces and hyphens
("study wise" counts as StudyWise).

## What stood out

- **Background speech:** Scribe, Cohere, Whisper and Deepgram also wrote down the news playing
  in the background. The top models wrote only the speaker's words.
- **Chat models make things up.** A chat model asked to transcribe sometimes:
  - answered the speaker ("To make the StudyWise app full screen, follow these steps…");
  - returned its list of name hints;
  - transcribed laughter as words.

  This is why Swoopr now uses a dedicated transcription endpoint by default.
- **Qwen** was heard as "coin", "Quen" or "Queen" by almost every model.
- **On-device Parakeet** was as accurate as its cloud version and a little faster than every
  cloud model. It needs about 2.9 GB of RAM and a 3 GB download (fp32); loading from disk takes
  about 2.5 s. With 4 threads it was as fast as with all 8. The int8 build (0.6 GB) produced
  nonsense on this CPU with onnxruntime 1.32.

## Run it yourself

```bash
python tests/results/scripts/record_clips.py        # say 14 sentences; saves tests/results/clips
python tests/results/scripts/stt_cloud_bench.py     # cloud models + Moonshine (needs OPENROUTER_API_KEY, ~$0.03)
# on-device Parakeet, in a separate venv with: pip install "onnx-asr[cpu,hub]"
python tests/results/scripts/stt_local_parakeet.py fp32 4
```
