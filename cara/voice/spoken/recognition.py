import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import dataclass

from harnessed.tracing import traced

from cara.audio import AudioFormat
from cara.speech import (
    FinalTranscript,
    LikelyTranscript,
    SpeakerMatch,
    SpeakerRecognizer,
    SpeechDetected,
    SpeechRecognition,
    SpeechResumed,
)
from cara.voice.fast_path import CommandCatalog, CommandRecognition, CommandSource

from .models import TurnRef
from .reply import EarlyReply
from .turn_recording import TurnRecording

logger = logging.getLogger(__name__)

_SPEAKER_SAMPLE_SECONDS = 12
_SPEAKER_SAMPLE_BYTES = _SPEAKER_SAMPLE_SECONDS * 16_000 * 2


class TurnMicrophone:
    def __init__(self, *, keeps_speaker_sample: bool) -> None:
        self._frames: asyncio.Queue[bytes] = asyncio.Queue(maxsize=16)
        self._keeps_speaker_sample = keeps_speaker_sample
        self._speaker_sample = bytearray()
        self._ended = False

    @property
    def ended(self) -> bool:
        return self._ended

    @property
    def speaker_sample(self) -> bytes:
        return bytes(self._speaker_sample)

    async def add(self, pcm: bytes) -> None:
        with contextlib.suppress(asyncio.QueueShutDown):
            await self._frames.put(pcm)

    def end(self) -> None:
        self._ended = True
        self._frames.shutdown()

    def close(self) -> None:
        self._frames.shutdown(immediate=True)

    async def frames(self, recording: TurnRecording | None) -> AsyncGenerator[bytes]:
        while True:
            try:
                frame = await self._frames.get()
            except asyncio.QueueShutDown:
                return
            if self._keeps_speaker_sample:
                self._speaker_sample.extend(frame)
                del self._speaker_sample[:-_SPEAKER_SAMPLE_BYTES]
            if recording is not None:
                recording.add_audio(frame)
            yield frame


@dataclass(frozen=True, slots=True)
class PreparedRecognition:
    commands: CommandCatalog
    transcriber: SpeechRecognition


class TurnRecognition:
    def __init__(
        self,
        transcriber: SpeechRecognition,
        input_format: AudioFormat,
        speech_start_timeout_seconds: float,
        *,
        speaker_recognizer: SpeakerRecognizer | None = None,
        commands_for: CommandSource | None = None,
        command_recognition: CommandRecognition | None = None,
    ) -> None:
        if speaker_recognizer is not None and input_format != AudioFormat():
            raise ValueError("Speaker recognition requires 16 kHz mono PCM16")
        self._transcriber = transcriber
        self._input_format = input_format
        self._speech_start_timeout_seconds = speech_start_timeout_seconds
        self._speaker_recognizer = speaker_recognizer
        self._commands_for = commands_for
        self._command_recognition = command_recognition

    @property
    def input_format(self) -> AudioFormat:
        return self._input_format

    def open_microphone(self) -> TurnMicrophone:
        return TurnMicrophone(keeps_speaker_sample=self._speaker_recognizer is not None)

    async def prepare(
        self, room_id: str | None, *, with_commands: bool
    ) -> PreparedRecognition:
        without_commands = PreparedRecognition(CommandCatalog(), self._transcriber)
        if not with_commands or self._commands_for is None:
            return without_commands
        try:
            commands = await self._commands_for(room_id)
            transcriber = self._transcriber
            if self._command_recognition is not None and commands.phrases:
                transcriber = self._command_recognition(commands, transcriber)
        except Exception:
            logger.exception("Could not prepare voice commands")
            return without_commands
        return PreparedRecognition(commands, transcriber)

    @traced
    async def transcribe(
        self,
        microphone: TurnMicrophone,
        prepared: PreparedRecognition,
        early_reply: EarlyReply,
        *,
        recording: TurnRecording | None,
        previous_reply: str | None,
        on_speech_started: Callable[[], None],
    ) -> str:
        audio = microphone.frames(recording)
        stream = prepared.transcriber.recognize(
            audio, previous_reply=previous_reply, keyterms=prepared.commands.keyterms
        )
        heard_speech = False
        deadline = asyncio.timeout(self._speech_start_timeout_seconds)
        async with aclosing(audio), aclosing(stream):
            try:
                async with deadline:
                    async for event in stream:
                        match event:
                            case FinalTranscript(text=text):
                                return text
                            case LikelyTranscript(text=text):
                                await early_reply.begin(text)
                            case SpeechResumed():
                                await early_reply.withdraw()
                            case SpeechDetected() if not heard_speech:
                                heard_speech = True
                                deadline.reschedule(None)
                                on_speech_started()
            except TimeoutError:
                if not deadline.expired():
                    raise
                return ""
        if heard_speech or not microphone.ended:
            raise ConnectionError(
                "Speech recognition closed before the final transcript"
            )
        return ""

    @traced
    async def identify(
        self, turn: TurnRef, microphone: TurnMicrophone
    ) -> SpeakerMatch | None:
        if self._speaker_recognizer is None:
            return None
        try:
            return await asyncio.to_thread(
                self._speaker_recognizer.identify, microphone.speaker_sample
            )
        except Exception:
            logger.exception("Could not identify the speaker for turn %s", turn.id)
            return SpeakerMatch()
