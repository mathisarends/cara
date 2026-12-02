import asyncio
import io
import wave

from doubles import RecordingAudioOutput

from cara.audio import AudioPlayer


class BlockingOutput(RecordingAudioOutput):
    def __init__(self) -> None:
        super().__init__()
        self.finish_started = asyncio.Event()

    async def finish_response(self) -> None:
        self.finish_started.set()
        await asyncio.Event().wait()


def _wav(pcm: bytes, *, sample_rate: int = 16_000, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm)
    return buffer.getvalue()


def test_audio_player_decodes_wav_and_delegates_to_output() -> None:
    async def run() -> RecordingAudioOutput:
        output = RecordingAudioOutput()
        player = AudioPlayer(output)

        await player.play(_wav(b"\x01\x00\x02\x00"))

        return output

    output = asyncio.run(run())

    assert output.start_formats == [(16_000, 1)]
    assert b"".join(output.chunks) == b"\x01\x00\x02\x00"
    assert output.finish_calls == 1


def test_audio_player_stops_output() -> None:
    async def run() -> int:
        output = RecordingAudioOutput()
        player = AudioPlayer(output)

        await player.stop()

        return output.stop_calls

    assert asyncio.run(run()) == 1


def test_cancel_interrupts_wav_output_while_finishing() -> None:
    async def run() -> BlockingOutput:
        output = BlockingOutput()
        cancel = asyncio.Event()
        playback = asyncio.create_task(
            AudioPlayer(output).play(_wav(b"\x01\x00"), cancel=cancel)
        )
        await output.finish_started.wait()
        cancel.set()
        async with asyncio.timeout(2):
            await playback
        return output

    output = asyncio.run(run())

    assert output.clear_calls == 1
