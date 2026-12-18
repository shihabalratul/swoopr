"""Language -> engine/model table, engine factory and on-demand model download.

Policy (``prefer``):
* ``"auto"``  - Moonshine if it has the language, else the configured cloud engine, else Whisper.
* ``"local"`` - Moonshine if it has the language, else local Whisper (any Whisper language).
* ``"cloud"`` - the configured cloud engine (any language the provider supports).

Cloud config (env): ``SWOOPR_STT_MODE`` = ``transcriptions`` | ``chat`` | ``deepgram``,
``SWOOPR_STT_BASE_URL``, ``SWOOPR_STT_API_KEY``, ``SWOOPR_STT_MODEL``. If unset, falls back to
``DEEPGRAM_API_KEY`` (deepgram), then ``OPENROUTER_API_KEY``, ``GROQ_API_KEY`` and
``OPENAI_API_KEY`` (transcriptions). ``SWOOPR_STT_LOCAL=parakeet`` picks Parakeet over
Moonshine as the local engine.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass

from swoopr.voice.stt.base import SpeechEngine

ProgressCallback = Callable[[float, str], None]


@dataclass(frozen=True)
class LangSpec:
    code: str
    name: str
    engine: str  # "moonshine" | "whisper"
    model: str
    streaming: bool = True
    license: str = "MIT"  # "non-commercial" for Moonshine Community models
    approx_mb: int = 0


# Moonshine v2 catalog (docs/research/02-voice.md section 1.2). Default arch per language.
MOONSHINE: dict[str, LangSpec] = {
    s.code: s
    for s in [
        LangSpec("en", "English", "moonshine", "small_streaming", approx_mb=143),
        LangSpec("es", "Spanish", "moonshine", "small_streaming", approx_mb=143),
        LangSpec("de", "German", "moonshine", "small_streaming", approx_mb=143),
        LangSpec("ja", "Japanese", "moonshine", "small_streaming", approx_mb=143),
        LangSpec("zh", "Chinese", "moonshine", "tiny_streaming", approx_mb=45),
        LangSpec("ar", "Arabic", "moonshine", "tiny_streaming", approx_mb=45),
        LangSpec("vi", "Vietnamese", "moonshine", "tiny_streaming", approx_mb=45),
        LangSpec("tl", "Filipino", "moonshine", "tiny_streaming", approx_mb=45),
        LangSpec("ko", "Korean", "moonshine", "tiny", False, "non-commercial", 30),
        LangSpec("uk", "Ukrainian", "moonshine", "base", False, "non-commercial", 60),
    ]
}

# Whisper size hints for languages where `base` is poor. Everything else defaults to `base`.
WHISPER_SIZE: dict[str, str] = {"bn": "small", "hi": "small", "ta": "small", "ur": "small"}
WHISPER_DEFAULT = "base"
_WHISPER_MB = {"tiny": 75, "base": 145, "small": 460, "medium": 1500}

# Whisper's language codes (ISO-639-1 plus a few 639-2). Unknown codes are still passed through.
WHISPER_LANGS = frozenset(
    [
        "af",
        "am",
        "ar",
        "as",
        "az",
        "ba",
        "be",
        "bg",
        "bn",
        "bo",
        "br",
        "bs",
        "ca",
        "cs",
        "cy",
        "da",
        "de",
        "el",
        "en",
        "es",
        "et",
        "eu",
        "fa",
        "fi",
        "fo",
        "fr",
        "gl",
        "gu",
        "ha",
        "haw",
        "he",
        "hi",
        "hr",
        "ht",
        "hu",
        "hy",
        "id",
        "is",
        "it",
        "ja",
        "jw",
        "ka",
        "kk",
        "km",
        "kn",
        "ko",
        "la",
        "lb",
        "ln",
        "lo",
        "lt",
        "lv",
        "mg",
        "mi",
        "mk",
        "ml",
        "mn",
        "mr",
        "ms",
        "mt",
        "my",
        "ne",
        "nl",
        "nn",
        "no",
        "oc",
        "pa",
        "pl",
        "ps",
        "pt",
        "ro",
        "ru",
        "sa",
        "sd",
        "si",
        "sk",
        "sl",
        "sn",
        "so",
        "sq",
        "sr",
        "su",
        "sv",
        "sw",
        "ta",
        "te",
        "tg",
        "th",
        "tk",
        "tl",
        "tr",
        "tt",
        "uk",
        "ur",
        "uz",
        "vi",
        "yi",
        "yo",
        "zh",
        "yue",
    ]
)

# Languages Moonshine ships are matched case-insensitively and by primary subtag (en-US -> en).
_ALIASES = {"fil": "tl", "bangla": "bn", "bengali": "bn", "english": "en", "auto": "auto"}


def normalize(lang: str | None) -> str:
    lang = (lang or "en").strip().lower().replace("_", "-")
    lang = _ALIASES.get(lang, lang)
    return lang.split("-")[0] if "-" in lang and lang != "auto" else lang


@dataclass
class CloudConfig:
    mode: str  # transcriptions | chat | deepgram
    base_url: str = ""
    api_key: str | None = None
    model: str = ""

    def __repr__(self) -> str:
        return f"CloudConfig({self.mode!r}, {self.base_url!r}, {self.model!r})"


# Defaults per provider. On OpenRouter the transcription endpoint with Voxtral Mini Transcribe
# was the most accurate of 13 options on real recorded commands (2% words wrong, vs 13%+ for a
# chat audio model, which also invents text). SWOOPR_STT_MODE=chat keeps the
# chat-audio route for audio-capable chat models.
_DEFAULT_OPENROUTER_STT_MODEL = "mistralai/voxtral-mini-transcribe-3-0"
_DEFAULT_OPENROUTER_AUDIO_MODEL = "google/gemini-2.5-flash-lite"
_PROVIDERS = (  # (base url, key variable, default transcription model)
    ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", _DEFAULT_OPENROUTER_STT_MODEL),
    ("https://api.groq.com/openai/v1", "GROQ_API_KEY", "whisper-large-v3-turbo"),
    ("https://api.openai.com/v1", "OPENAI_API_KEY", "whisper-1"),
)


def cloud_config(env: dict[str, str] | None = None) -> CloudConfig | None:
    e = os.environ if env is None else env
    mode = e.get("SWOOPR_STT_MODE", "")
    base = e.get("SWOOPR_STT_BASE_URL", "")
    key = e.get("SWOOPR_STT_API_KEY")
    model = e.get("SWOOPR_STT_MODEL", "")
    if mode == "deepgram" or (not mode and not base and e.get("DEEPGRAM_API_KEY")):
        return CloudConfig("deepgram", base, key or e.get("DEEPGRAM_API_KEY"), model or "nova-3")
    default = "whisper-1"
    if base:  # a server of the user's own: the key named after its host, if any
        for url, var, dflt in _PROVIDERS:
            if url.split("/")[2].split(".", 1)[-1] in base:
                key, default = key or e.get(var), dflt
    else:  # the first provider there is a key for
        for url, var, dflt in _PROVIDERS:
            if e.get(var):
                base, key, default = url, key or e[var], dflt
                break
        else:
            if not mode:
                return None
            base = "https://api.openai.com/v1"
    mode = mode or "transcriptions"
    if mode == "chat":
        default = _DEFAULT_OPENROUTER_AUDIO_MODEL
    return CloudConfig(mode, base, key, model or default)


@dataclass(frozen=True)
class Choice:
    engine: str  # moonshine | parakeet | whisper | cloud
    language: str
    model: str
    note: str = ""


def resolve(
    lang: str, prefer: str = "auto", cloud: CloudConfig | None = None, local: str = ""
) -> Choice:
    """Decide which engine/model serves ``lang`` (no downloads, no imports of heavy libs).
    ``local="parakeet"`` (``SWOOPR_STT_LOCAL``) uses Parakeet instead of Moonshine for the
    languages it has: more accurate, a 3 GB model."""
    code = normalize(lang)
    if prefer == "cloud":
        if cloud is None:
            raise RuntimeError("cloud STT requested but not configured (see SWOOPR_STT_*)")
        return Choice("cloud", code, cloud.model)
    if local == "parakeet":
        from swoopr.voice.stt.parakeet import LANGS, MODEL

        if code in LANGS:
            return Choice("parakeet", code, MODEL)
    spec = MOONSHINE.get(code)
    if spec is not None:
        note = "non-commercial licence" if spec.license != "MIT" else ""
        return Choice("moonshine", code, spec.model, note)
    if prefer == "auto" and cloud is not None:
        return Choice("cloud", code, cloud.model, "no local fast model for this language")
    if code == "auto":
        return Choice("whisper", "auto", WHISPER_DEFAULT, "auto language detection (slower)")
    note = "" if code in WHISPER_LANGS else "unknown to Whisper; passing code through"
    return Choice("whisper", code, WHISPER_SIZE.get(code, WHISPER_DEFAULT), note)


def create_engine(
    lang: str,
    prefer: str = "auto",
    cloud: CloudConfig | None = None,
    on_progress: ProgressCallback | None = None,
) -> SpeechEngine:
    """Build an engine for ``lang`` (models download on ``load()`` / first use)."""
    cloud = cloud if cloud is not None else (cloud_config() if prefer != "local" else None)
    c = resolve(lang, prefer, cloud, os.environ.get("SWOOPR_STT_LOCAL", ""))
    if c.engine == "parakeet":
        from swoopr.voice.stt.parakeet import ParakeetEngine

        return ParakeetEngine(c.language)
    if c.engine == "moonshine":
        from swoopr.voice.stt.moonshine import MoonshineEngine

        return MoonshineEngine(c.language, c.model, on_progress=on_progress)
    if c.engine == "whisper":
        from swoopr.voice.stt.whisper import WhisperEngine

        return WhisperEngine(c.language, c.model, on_progress=on_progress)
    assert cloud is not None
    if cloud.mode == "deepgram":
        from swoopr.voice.stt.cloud import DeepgramEngine

        kw = {"url": cloud.base_url} if cloud.base_url else {}
        return DeepgramEngine(cloud.api_key, c.language, cloud.model, **kw)
    from swoopr.voice.stt import cloud as cl

    cls = cl.ChatAudioEngine if cloud.mode == "chat" else cl.TranscriptionsEngine
    return cls(cloud.base_url, cloud.api_key, cloud.model, c.language)


def ensure_model(
    lang: str, prefer: str = "local", on_progress: ProgressCallback | None = None
) -> Choice:
    """Download the local model for ``lang`` on first use (no-op for cloud). Returns the choice."""
    c = resolve(lang, prefer, None, os.environ.get("SWOOPR_STT_LOCAL", ""))
    if c.engine == "parakeet":
        from swoopr.voice.stt.parakeet import ParakeetEngine

        ParakeetEngine(c.language).load()  # downloads into model_dir() on first use
    elif c.engine == "moonshine":
        from swoopr.voice.stt.moonshine import download

        download(c.language, c.model, on_progress)
    elif c.engine == "whisper":
        from swoopr.voice.stt.whisper import download_model

        download_model(c.model, on_progress)
    return c
