from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import wave

import httpx
import numpy as np
import pytest

from swoopr.voice import registry
from swoopr.voice.stt.cloud import (
    ChatAudioEngine,
    DeepgramEngine,
    TranscriptionsEngine,
    wav_bytes,
)

AUDIO = (np.sin(np.linspace(0, 300, 16000)) * 0.3).astype(np.float32)


def test_wav_bytes_roundtrip():
    with wave.open(io.BytesIO(wav_bytes(AUDIO)), "rb") as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (16000, 1, 16000)


def test_transcriptions_engine_posts_multipart_with_language():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"], seen["body"] = (
            str(req.url),
            req.headers["authorization"],
            req.content,
        )
        return httpx.Response(200, json={"text": " namaste "})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    e = TranscriptionsEngine(
        "https://api.groq.com/openai/v1/", "k", "whisper-large-v3", "hi", client=c
    )
    assert e.transcribe(AUDIO) == "namaste"
    assert seen["url"] == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert seen["auth"] == "Bearer k"
    assert b'name="language"' in seen["body"] and b"\r\n\r\nhi\r\n" in seen["body"]
    assert "k" not in repr(e).replace("api.groq", "")  # key not in repr


def test_transcriptions_auto_omits_language():
    seen = {}

    def handler(req):
        seen["body"] = req.content
        return httpx.Response(200, json={"text": "x"})

    e = TranscriptionsEngine(
        "http://h/v1",
        None,
        "m",
        "auto",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    e.transcribe(AUDIO)
    assert b'name="language"' not in seen["body"]


def test_transcriptions_sends_hints_as_keyterms_and_drops_them_if_refused():
    bodies = []

    def handler(req):
        bodies.append(req.content)
        if len(bodies) == 1:
            return httpx.Response(400, json={"error": "keyterms not supported"})
        return httpx.Response(200, json={"text": "open Zutty"})

    e = TranscriptionsEngine(
        "http://h/v1", None, "m", "en", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    e.hints = ["Zutty", "StudyWise"]
    assert e.transcribe(AUDIO) == "open Zutty"
    assert b'name="keyterms[]"' in bodies[0] and b"StudyWise" in bodies[0]
    assert b"keyterms" not in bodies[1]  # retried without, and remembers it
    e.transcribe(AUDIO)
    assert len(bodies) == 3 and b"keyterms" not in bodies[2]


def test_chat_audio_engine_sends_input_audio_part():
    seen = {}

    def handler(req):
        seen["json"] = json.loads(req.content)
        seen["url"] = str(req.url)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": ' "tere naam ki?" '}}]}
        )

    c = httpx.Client(transport=httpx.MockTransport(handler))
    e = ChatAudioEngine(
        "https://openrouter.ai/api/v1", "k", "some/audio-model", "Bengali", client=c
    )
    assert e.transcribe(AUDIO) == "tere naam ki?"
    assert seen["url"].endswith("/chat/completions")
    parts = seen["json"]["messages"][0]["content"]
    assert parts[0]["type"] == "text" and "Bengali" in parts[0]["text"]
    ia = parts[1]
    assert ia["type"] == "input_audio" and ia["input_audio"]["format"] == "wav"
    assert base64.b64decode(ia["input_audio"]["data"])[:4] == b"RIFF"


def test_chat_audio_auto_language_and_error():
    def handler(req):
        return httpx.Response(200, json={"error": {"message": "no audio support"}})

    e = ChatAudioEngine(
        "http://h/v1", "k", "m", "auto", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert "spoken words" in e.build_payload(AUDIO)["messages"][0]["content"][0]["text"]
    with pytest.raises(RuntimeError, match="no audio support"):
        e.transcribe(AUDIO)


def test_deepgram_streaming_against_local_websocket():
    from websockets.asyncio.server import serve

    got = {"bytes": 0, "ctrl": [], "path": None, "auth": None}
    ready = threading.Event()
    port_box = {}

    async def handler(ws):
        got["path"] = ws.request.path
        got["auth"] = ws.request.headers.get("Authorization")
        async for m in ws:
            if isinstance(m, bytes):
                got["bytes"] += len(m)
                if got["bytes"] == 3200:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "Results",
                                "is_final": False,
                                "channel": {"alternatives": [{"transcript": "open fire"}]},
                            }
                        )
                    )
            else:
                t = json.loads(m)["type"]
                got["ctrl"].append(t)
                if t == "Finalize":
                    await ws.send(
                        json.dumps(
                            {
                                "type": "Results",
                                "is_final": True,
                                "channel": {"alternatives": [{"transcript": "open firefox"}]},
                            }
                        )
                    )
                if t == "CloseStream":
                    await ws.close()

    def server():
        async def main():
            async with serve(handler, "127.0.0.1", 0) as s:
                port_box["p"] = s.sockets[0].getsockname()[1]
                ready.set()
                await asyncio.sleep(10)

        asyncio.run(main())

    threading.Thread(target=server, daemon=True).start()
    assert ready.wait(5)
    partials, finals = [], []
    e = DeepgramEngine("dgkey", "bn", url=f"ws://127.0.0.1:{port_box['p']}/v1/listen")
    e.start(partials.append, finals.append)
    e.feed(AUDIO[:1600])
    e.feed(AUDIO[1600 : 3200 // 2 * 1])  # total 1600 samples -> 3200 bytes
    assert e.stop() == "open firefox"
    assert finals == ["open firefox"] and partials[0] == "open fire"
    assert "language=bn" in got["path"] and got["auth"] == "Token dgkey"
    assert got["ctrl"] == ["Finalize", "CloseStream"]


# ---- registry ------------------------------------------------------------------------------
CLOUD_CHAT = registry.CloudConfig("chat", "https://openrouter.ai/api/v1", "k", "m")


def test_resolve_moonshine_languages():
    assert registry.resolve("en").engine == "moonshine"
    assert registry.resolve("en-US").model == "small_streaming"
    assert registry.resolve("ES", prefer="local").engine == "moonshine"
    assert registry.resolve("ko").note == "non-commercial licence"
    assert registry.resolve("en", prefer="auto", cloud=CLOUD_CHAT).engine == "moonshine"


def test_resolve_other_languages_local_vs_cloud():
    assert registry.resolve("bn", "local", CLOUD_CHAT).engine == "whisper"
    assert registry.resolve("bn", "local").model == "small"
    assert registry.resolve("fr", "auto").engine == "whisper"  # nothing configured
    assert registry.resolve("fr", "auto", CLOUD_CHAT).engine == "cloud"
    assert registry.resolve("fr", "cloud", CLOUD_CHAT).engine == "cloud"
    assert registry.resolve("en", "cloud", CLOUD_CHAT).engine == "cloud"
    with pytest.raises(RuntimeError):
        registry.resolve("fr", "cloud")
    assert registry.resolve("xx-unknown", "local").note  # passthrough with a note


def test_cloud_config_from_env():
    cc = registry.cloud_config
    assert cc({}) is None
    c = cc({"OPENROUTER_API_KEY": "k"})
    assert c.mode == "transcriptions" and "openrouter" in c.base_url and c.api_key == "k"
    assert c.model == "mistralai/voxtral-mini-transcribe-3-0"
    c = cc({"OPENROUTER_API_KEY": "k", "SWOOPR_STT_MODE": "chat"})
    assert c.mode == "chat" and "openrouter" in c.base_url and c.api_key == "k"
    env = {"OPENROUTER_API_KEY": "k", "SWOOPR_STT_MODE": "transcriptions", "SWOOPR_STT_MODEL": "x"}
    c = cc(env)
    assert ("openrouter" in c.base_url, c.api_key, c.model) == (True, "k", "x")
    assert cc({"GROQ_API_KEY": "g"}).mode == "transcriptions"
    assert cc({"DEEPGRAM_API_KEY": "d"}).mode == "deepgram"
    c = cc({"SWOOPR_STT_BASE_URL": "http://localhost:8000/v1", "SWOOPR_STT_MODEL": "m"})
    assert (c.mode, c.model, c.api_key) == ("transcriptions", "m", None)
    assert "secret-k" not in repr(registry.CloudConfig("chat", "u", "secret-k", "m"))


def test_create_engine_types(monkeypatch):
    monkeypatch.delenv("SWOOPR_STT_LOCAL", raising=False)  # the developer's .env may set it
    assert registry.create_engine("en", "local").name == "moonshine"
    assert registry.create_engine("bn", "local").name == "whisper"
    assert registry.create_engine("bn", "auto", CLOUD_CHAT).name == "chat-audio"
    dg = registry.CloudConfig("deepgram", "", "k", "nova-3")
    assert registry.create_engine("bn", "cloud", dg).name == "deepgram"


def test_import_swoopr_stays_light():
    import subprocess
    import sys

    code = (
        "import sys, swoopr, swoopr.voice, swoopr.voice.registry, swoopr.voice.listener;"
        "heavy=('torch','numpy','onnxruntime','moonshine_voice','sounddevice','faster_whisper');"
        "bad=[m for m in heavy if m in sys.modules];"
        "print(bad)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_clean_transcript_drops_echoes_and_runaway_repetition():
    from swoopr.voice.stt.cloud import clean_transcript

    assert clean_transcript("The spoken language is: en.") == ""
    assert clean_transcript("(silence)") == "" and clean_transcript("[no speech]") == ""
    assert clean_transcript('"Open GitHub in Zen."') == "Open GitHub in Zen."
    t = clean_transcript("Open GitHub, uh, uh, uh, uh, uh, uh, uh, uh")
    assert t == "Open GitHub, uh, uh, uh,"
    assert clean_transcript("no no no keep it") == "no no no keep it"


def test_chat_stt_drops_echoed_name_hints():
    from swoopr.voice.stt.cloud import echoes_hints

    hints = ["Swoopr", "Claude", "Zutty", "LM-Studio", "StudyWise", "Zen Browser", "Files"]
    assert echoes_hints("Claude, Zutty, LM-Studio, StudyWise, Zen Browser, Spotify.", hints)
    assert not echoes_hints("Open Claude and tell it hi.", hints)
    assert not echoes_hints("open Files, then Zen Browser", hints)  # two items: a real command
    assert not echoes_hints("Claude, Zutty, StudyWise", [])


def test_transcript_too_long_for_the_audio_is_dropped():
    import numpy as np

    from swoopr.voice.stt.base import SpeechEngine

    class Chatty(SpeechEngine):
        reply = ""

        def _transcribe(self, audio):
            return self.reply

    e = Chatty()
    two_s = np.zeros(32000, np.float32)
    e.reply = "Make the StudyWise app full screen, it's not covering the whole window."
    assert e.transcribe(two_s) == e.reply  # 12 words in 2 s: fast but possible
    e.reply = "To make the app full screen, you can follow these steps: 1. Open the app. " * 3
    assert e.transcribe(two_s) == ""  # an answer, not what was said


def test_parakeet_is_the_local_engine_when_chosen(monkeypatch):
    assert registry.resolve("en", "local", None, "parakeet").engine == "parakeet"
    assert registry.resolve("it-IT", "auto", None, "parakeet").engine == "parakeet"
    assert registry.resolve("en", "local").engine == "moonshine"  # default unchanged
    assert registry.resolve("ja", "local", None, "parakeet").engine == "moonshine"  # not in v3
    assert registry.resolve("en", "cloud", CLOUD_CHAT, "parakeet").engine == "cloud"
    monkeypatch.setenv("SWOOPR_STT_LOCAL", "parakeet")
    assert registry.create_engine("en", "local").name == "parakeet"


def test_parakeet_engine_runs_the_model_on_16k_audio(monkeypatch, tmp_path):
    import sys
    import types

    import numpy as np

    from swoopr.voice.stt.parakeet import ParakeetEngine

    seen = {}

    class Model:
        def recognize(self, audio, sample_rate):
            seen["n"], seen["sr"] = len(audio), sample_rate
            return "open Zutty"

    def load_model(name, path, sess_options=None):
        seen["name"], seen["path"] = name, path
        return Model()

    monkeypatch.setitem(sys.modules, "onnx_asr", types.SimpleNamespace(load_model=load_model))
    monkeypatch.setenv("SWOOPR_PARAKEET_DIR", str(tmp_path / "p"))
    e = ParakeetEngine("en")
    assert e.transcribe(np.zeros(16000, np.float32)) == "open Zutty"
    assert (seen["name"], seen["sr"], seen["n"]) == ("nemo-parakeet-tdt-0.6b-v3", 16000, 16000)
    assert str(seen["path"]) == str(tmp_path / "p") and not (tmp_path / "p").exists()
