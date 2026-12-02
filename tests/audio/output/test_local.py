import asyncio
import struct

from pytest import MonkeyPatch

import cara.extensions.local_audio.session as session_module
from cara.extensions.local_audio.output import LocalAudioOutput


class _OutputStream:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.stopped = False
        self.closed = False

    def write(self, audio: bytes) -> None:
        self.writes.append(audio)

    def stop_stream(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class _PyAudio:
    def __init__(self) -> None:
        self.stream = _OutputStream()
        self.opened_with: dict[str, object] | None = None
        self.terminated = False

    def open(self, **options: object) -> _OutputStream:
        self.opened_with = options
        return self.stream

    def terminate(self) -> None:
        self.terminated = True


def test_local_output_streams_volume_adjusted_pcm_and_closes(
    monkeypatch: MonkeyPatch,
) -> None:
    backend = _PyAudio()
    monkeypatch.setattr(session_module.pyaudio, "PyAudio", lambda: backend)

    async def run() -> None:
        output = LocalAudioOutput(trailing_silence_seconds=0)
        await output.set_volume(50)
        await output.start(sample_rate=16_000, channels=1)
        await output.play_chunk(struct.pack("<2h", 100, -100))
        await output.stop()

    asyncio.run(run())

    assert backend.stream.writes == [struct.pack("<2h", 50, -50)]
    assert backend.stream.stopped
    assert backend.stream.closed
    assert backend.terminated
