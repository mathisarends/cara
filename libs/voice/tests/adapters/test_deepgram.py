import asyncio
import sys
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path

from vocalbin.deepgram import events

from voice import ActivationKind, backend
from voice.adapters.deepgram import DeepgramVoiceBackend
from voice.adapters.hermes import HermesConversation
from voice.audio import AudioFormat, AudioFrame
from voice.config import HermesConfig


class _Transcriber:
    async def stream(self, audio: AsyncIterator[bytes]) -> AsyncGenerator[events.Event]:
        async for frame in audio:
            fields = {
                "request_id": "flux",
                "turn_index": 0,
                "end_of_turn_confidence": 0.8,
            }
            yield events.TurnUpdate(transcript="partial", **fields)
            yield events.TurnEagerEnd(transcript="tentative", **fields)
            yield events.TurnEnd(transcript=frame.decode(), **fields)


class _Synthesizer:
    async def stream_incremental(
        self, phrases: AsyncIterator[str]
    ) -> AsyncGenerator[bytes]:
        async for phrase in phrases:
            yield phrase.encode()


def test_stream_interrupt_follow_up_and_idle_conversation_boundary() -> None:
    async def run() -> None:
        peer = Path(__file__).with_name("echo_acp_agent.py")
        settings = HermesConfig(command=(sys.executable, str(peer)))
        async with AsyncExitStack() as resources:
            conversation = await HermesConversation.connect(settings, resources)
            fmt = AudioFormat()
            options = backend.BackendConnectionOptions("office", "voice", fmt, fmt)
            transcriber = _Transcriber()
            synthesizer = _Synthesizer()
            audio_resources = AsyncExitStack()
            voice_backend = DeepgramVoiceBackend(
                options, transcriber, synthesizer, conversation, audio_resources, 0.25
            )
            resources.push_async_callback(voice_backend.close)
            audio = voice_backend.output_audio()
            updates = voice_backend.events()

            request = backend.StartTurn(ActivationKind.MANUAL)
            started = await voice_backend.start_turn(request)
            frame = AudioFrame(0, b"pause")
            await voice_backend.send_input(started.turn, frame)
            # The peer waits for cancellation. First PCM must arrive while
            # the prompt is still open, and thought chunks must stay silent.
            assert await anext(audio) == backend.BackendAudioFrame(
                started.turn, b"Sitzung 1. "
            )
            await voice_backend.interrupt(started.turn, 1)
            replacement = await voice_backend.start_turn(request)
            frame = AudioFrame(1, b"Hallo")
            await voice_backend.send_input(replacement.turn, frame)
            assert await anext(audio) == backend.BackendAudioFrame(
                replacement.turn, b"Sitzung 1. "
            )
            assert await anext(audio) == backend.BackendAudioFrame(
                replacement.turn, b"Hallo"
            )
            assert await anext(audio) == backend.BackendAudioEnd(replacement.turn)

            await voice_backend.playback_completed(replacement.turn)
            async for event in updates:
                if isinstance(event, backend.TurnStarted):
                    follow_up = event.turn
                    break
            assert await anext(updates) == backend.TurnDiscarded(follow_up)
            assert await anext(updates) == backend.ConversationEnded("inactivity")
            fresh = await voice_backend.start_turn(request)
            await voice_backend.send_input(fresh.turn, frame)
            assert await anext(audio) == backend.BackendAudioFrame(
                fresh.turn, b"Sitzung 2. "
            )

    async def bounded_run() -> None:
        async with asyncio.timeout(15):
            await run()

    asyncio.run(bounded_run())
