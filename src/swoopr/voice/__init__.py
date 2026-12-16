"""Swoopr voice input: VAD, STT engines, registry, mic, listener.

Everything heavy (numpy, onnxruntime, sounddevice, moonshine, faster-whisper,
httpx, websockets) is imported lazily; ``import swoopr.voice`` is cheap and
nothing here imports torch.
"""

from __future__ import annotations

__all__ = ["create_engine", "ensure_model", "resolve", "listen_loop"]


def __getattr__(name: str):
    if name == "listen_loop":
        from swoopr.voice.loop import listen_loop

        return listen_loop
    if name in __all__:
        from swoopr.voice import registry

        return getattr(registry, name)
    raise AttributeError(name)
