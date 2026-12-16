"""Voice loop: mic -> VAD -> STT -> async callback per utterance, with barge-in cancellation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from swoopr.voice.listener import Listener
from swoopr.voice.mic import Microphone
from swoopr.voice.registry import create_engine


async def listen_loop(
    on_utterance: Callable[[str], Awaitable[object]],
    lang: str | None = None,
    prefer: str = "auto",
    device: str | int | None = None,
) -> None:
    """Run until cancelled. Speaking while a task runs cancels that task (barge-in)."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str] = asyncio.Queue()
    current: list[asyncio.Task | None] = [None]

    def busy() -> bool:
        t = current[0]
        return t is not None and not t.done()

    def barge_in() -> None:
        t = current[0]
        if t is not None and not t.done():
            loop.call_soon_threadsafe(t.cancel)

    engine = create_engine(lang or "en", prefer)
    await asyncio.to_thread(engine.load)
    listener = Listener(
        engine,
        is_busy=busy,
        on_final=lambda text: loop.call_soon_threadsafe(queue.put_nowait, text),
        on_barge_in=barge_in,
    )
    listener.start(Microphone(device))
    print("listening… (Ctrl+C to quit)", flush=True)
    try:
        while True:
            text = await queue.get()
            if busy():
                current[0].cancel()  # type: ignore[union-attr]
            current[0] = asyncio.create_task(on_utterance(text))
    finally:
        listener.stop()
        if busy():
            current[0].cancel()  # type: ignore[union-attr]
