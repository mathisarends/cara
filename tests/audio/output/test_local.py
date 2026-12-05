import asyncio
import struct

from pytest import MonkeyPatch

import cara.extensions.local_audio.portaudio as portaudio_module
from cara.extensions.local_audio import LocalOutputSettings, LocalSpeaker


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


def test_local_speaker_plays_volume_adjusted_pcm_and_releases_the_device(
    monkeypatch: MonkeyPatch,
) -> None:
    backend = _PyAudio()
    monkeypatch.setattr(portaudio_module.pyaudio, "PyAudio", lambda: backend)

    async def run() -> None:
        settings = LocalOutputSettings()
        async with LocalSpeaker(settings, trailing_silence_seconds=0) as speaker:
            await speaker.set_volume(50)
            await speaker.start(sample_rate=16_000, channels=1)
            await speaker.play_chunk(struct.pack("<2h", 100, -100))
            await speaker.stop()
            # Stopping keeps the device for the next playback.
            assert not backend.terminated

    asyncio.run(run())

    assert backend.stream.writes == [struct.pack("<2h", 50, -50)]
    assert backend.stream.stopped
    assert backend.stream.closed
    assert backend.terminated
