"""Speech-to-text engines behind the :class:`SpeechEngine` interface."""

from __future__ import annotations

from swoopr.voice.stt.base import SpeechEngine, TextCallback

__all__ = ["SpeechEngine", "TextCallback"]
