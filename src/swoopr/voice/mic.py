"""Audio sources: sounddevice microphone (16 kHz mono) with a ring buffer, and WAV-file chunks."""

from __future__ import annotations

import contextlib
import queue
import wave
from collections.abc import Iterator

from swoopr.voice.vad import CHUNK, SAMPLE_RATE


class RingBuffer:
    """Fixed-size float32 ring holding the most recent audio."""

    def __init__(self, seconds: float = 10.0, sample_rate: int = SAMPLE_RATE) -> None:
        import numpy as np

        self._np = np
        self.size = int(seconds * sample_rate)
        self._buf = np.zeros(self.size, np.float32)
        self._pos = 0
        self.filled = 0

    def write(self, x) -> None:
        np = self._np
        x = x[-self.size :]
        n = len(x)
        end = self._pos + n
        if end <= self.size:
            self._buf[self._pos : end] = x
        else:
            k = self.size - self._pos
            self._buf[self._pos :] = x[:k]
            self._buf[: n - k] = x[k:]
        self._pos = end % self.size
        self.filled = min(self.size, self.filled + n)
        del np

    def last(self, n: int):
        """Most recent ``n`` samples (fewer if not yet filled), oldest first."""
        np = self._np
        n = min(n, self.filled)
        idx = (np.arange(self._pos - n, self._pos)) % self.size
        return self._buf[idx]


class Microphone:
    """Captures 16 kHz mono float32 in 512-sample blocks; iterate ``chunks()``.

    The PortAudio callback only enqueues; all processing happens in the consumer thread.
    """

    def __init__(self, device: str | int | None = None, ring_seconds: float = 10.0) -> None:
        self.device = device
        self.ring = RingBuffer(ring_seconds)
        self._q: queue.Queue = queue.Queue(maxsize=500)  # ~16 s
        self._stream = None
        self.dropped = 0

    def _callback(self, indata, frames, time_info, status) -> None:
        block = indata[:, 0].copy()
        self.ring.write(block)
        try:
            self._q.put_nowait(block)
        except queue.Full:
            self.dropped += 1

    def start(self) -> None:
        if self._stream is not None:
            return
        try:
            import sounddevice as sd

            sd.query_devices(kind="input")
        except (ImportError, OSError) as e:  # no PortAudio (e.g. minimal container)
            cmd = pipewire_command()
            if cmd is None:
                raise OSError(f"no microphone backend: {e}") from e
            self._stream = _ProcessStream(cmd, self._callback)
            self._stream.start()
            return
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=CHUNK,
            device=self.device,
            callback=self._callback,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self._q.put(None)  # wake consumers

    def chunks(self) -> Iterator:
        while True:
            c = self._q.get()
            if c is None:
                return
            yield c


def pipewire_command() -> list[str] | None:
    """Record 16 kHz mono float32 to stdout with the desktop's own recorder (no PortAudio).
    Inside a distrobox/toolbox container the host's recorder is used."""
    import shutil

    base = ["--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "f32", "-"]
    if shutil.which("pw-record"):
        return ["pw-record", *base]
    if shutil.which("distrobox-host-exec"):
        # Killing distrobox-host-exec does not stop the host process, so the recorder lives
        # only as long as its stdin: Swoopr closes stdin (or exits) -> the mic is released.
        rec = " ".join(["pw-record", *base])
        return ["distrobox-host-exec", "sh", "-c",
                f"{rec} & p=$!; cat >/dev/null; kill $p 2>/dev/null"]
    return None


class _ProcessStream:
    """Reads raw float32 frames from a recorder process and hands CHUNK blocks to ``callback``
    (same shape as the PortAudio callback)."""

    def __init__(self, cmd: list[str], callback) -> None:
        self.cmd, self.callback = cmd, callback
        self.proc = None
        self.thread = None

    def start(self) -> None:
        import subprocess
        import threading

        self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL)
        self.thread = threading.Thread(target=self._pump, name="swoopr-mic", daemon=True)
        self.thread.start()

    def _pump(self) -> None:
        import numpy as np

        n = CHUNK * 4
        out = self.proc.stdout
        dtype = np.dtype("<f4")
        head = out.read(4)
        if head == b".snd":  # pw-record to stdout writes Sun AU: header + BIG-endian samples
            rest = out.read(20)
            if len(rest) < 20:
                return
            offset = int.from_bytes(rest[0:4], "big")
            out.read(max(0, offset - 24))
            dtype = np.dtype(">f4")
            pending = b""
        else:
            pending = head
        while True:
            buf = pending + out.read(n - len(pending))
            pending = b""
            if not buf or len(buf) < n:
                return
            block = np.frombuffer(buf, dtype=dtype).astype(np.float32)
            block = (block - block.mean()).reshape(-1, 1)  # some mics carry a DC offset
            self.callback(block, CHUNK, None, None)

    def stop(self) -> None:
        if self.proc is not None and self.proc.stdin is not None:
            with contextlib.suppress(OSError):
                self.proc.stdin.close()  # host-side wrapper kills the recorder
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                self.proc.kill()

    def close(self) -> None:
        pass


def resample_16k(x, sr: int):
    """Mono float32 -> 16 kHz (box-filter decimation for integer ratios, linear otherwise)."""
    import numpy as np

    if sr == SAMPLE_RATE:
        return x
    if sr % SAMPLE_RATE == 0:
        k = sr // SAMPLE_RATE
        n = len(x) // k * k
        return x[:n].reshape(-1, k).mean(axis=1).astype(np.float32)
    n_out = int(len(x) * SAMPLE_RATE / sr)
    return np.interp(np.linspace(0, len(x) - 1, n_out), np.arange(len(x)), x).astype(np.float32)


def read_wav(path: str):
    """Load a PCM16 WAV as mono float32 @ 16 kHz."""
    import numpy as np

    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            raise ValueError("only 16-bit PCM WAV supported")
        ch, sr = w.getnchannels(), w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return resample_16k(a, sr)


def iter_chunks(audio, pad_silence_ms: int = 0) -> Iterator:
    """Yield 512-sample chunks (optionally followed by silence so the VAD sees the end)."""
    import numpy as np

    if pad_silence_ms:
        audio = np.concatenate([audio, np.zeros(SAMPLE_RATE * pad_silence_ms // 1000, np.float32)])
    for i in range(0, len(audio) - CHUNK + 1, CHUNK):
        yield audio[i : i + CHUNK]
