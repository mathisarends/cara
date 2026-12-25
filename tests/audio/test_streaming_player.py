import asyncio
from collections.abc import AsyncIterator

from doubles import RecordingAudioOutput

from cara.audio import AudioPlayer


def test_first_pcm_chunk_is_played_before_synthesis_finishes() -> None:
    async def run() -> tuple[RecordingAudioOutput, bool]:
        output = RecordingAudioOutput()
        release = asyncio.Event()

        async def chunks() -> AsyncIterator[bytes]:
            yield b"first"
            await release.wait()
            yield b"second"

        task = asyncio.create_task(
            AudioPlayer(output).stream(chunks(), sample_rate=24_000)
        )
        async with asyncio.timeout(2):
            while not output.chunks:
                await asyncio.sleep(0)
        was_running = not task.done()
        release.set()
        async with asyncio.timeout(2):
            await task
        return output, was_running

    output, was_running = asyncio.run(run())

    assert was_running
    assert output.chunks == [b"first", b"second"]
    assert output.start_formats == [(24_000, 1)]
    assert output.finish_calls == 1
