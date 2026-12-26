import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from unittest.mock import create_autospec

import pytest
from doubles import StreamingAudioInput
from harnessed.kernel import Scope

from cara.audio import BufferedAudioInput
from cara.extensions.local_commands import recognition
from cara.speech import FinalTranscript, SpeechDetected
from cara.voice import COMMAND_RECOGNITION, CommandCatalog, VoiceCommand

_SPEECH = b"\x01\x00" * 1280
_SILENCE = bytes(len(_SPEECH))


class _GeneralRecognition:
    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.previous: str | None = None

    async def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[FinalTranscript]:
        self.previous = previous_reply
        self.frames = [frame async for frame in audio]
        yield FinalTranscript("general")


@pytest.fixture
def decoder(monkeypatch):
    model = create_autospec(recognition.Model)
    model.return_value.vosk_model_find_word.side_effect = lambda word: (
        1 if word in {"szene", "stadt", "regen", "[unk]"} else -1
    )
    vad = create_autospec(recognition.SileroVoiceActivityDetector)
    vad.return_value.window_samples = 512
    vad.return_value.speech_probability.side_effect = lambda data: float(any(data))
    recognizer = create_autospec(recognition.KaldiRecognizer)
    monkeypatch.setattr(recognition, "Model", model)
    monkeypatch.setattr(recognition, "SileroVoiceActivityDetector", vad)
    monkeypatch.setattr(recognition, "KaldiRecognizer", recognizer)
    return recognizer.return_value


async def _recognize(tmp_path, frames, fallback, *, ambiguous=False):
    async def microphone():
        for frame in frames:
            yield frame

    async def execute():
        pytest.fail("Recognition must not run a command")

    source = StreamingAudioInput()
    microphone_buffer = BufferedAudioInput(source)
    local = recognition.LocalCommands(tmp_path)
    commands = CommandCatalog()
    command = VoiceCommand("recall scene", execute)
    commands.add(("Szene Stadtregen",), command)
    if ambiguous:
        other = VoiceCommand("other scene", execute)
        commands.add(("Szene Stadt Regen",), other)
    async with asyncio.timeout(4), Scope() as scope:
        scope.provide(BufferedAudioInput, microphone_buffer)
        await scope.install([local], strict=True)
        factory = scope.get(COMMAND_RECOGNITION)
        assert factory is not None
        turn = factory(commands, fallback)
        audio = microphone()
        stream = turn.recognize(audio, previous_reply="Welche Szene?")
        return [event async for event in stream]


async def test_local_match_does_not_send_audio_to_general_recognition(
    tmp_path, decoder
):
    decoder.FinalResult.return_value = json.dumps(
        {
            "text": "szene stadt regen",
            "result": [{"conf": 0.97, "start": 0, "end": 0.72}],
        }
    )
    fallback = _GeneralRecognition()
    frames = [_SPEECH] * 9 + [_SILENCE] * 8
    events = await _recognize(tmp_path, frames, fallback)
    assert events == [SpeechDetected(), FinalTranscript("szene stadtregen")]
    assert fallback.frames == []


@pytest.mark.parametrize(
    ("confidence", "duration", "ambiguous", "end"),
    [
        (0.6, 9, False, 0.72),
        (1.0, 9, True, 0.72),
        (1.0, 9, False, 0.2),
        (1.0, 55, False, 0.72),
    ],
)
async def test_rejected_speech_replays_whole_turn_in_order(
    tmp_path, decoder, confidence, duration, ambiguous, end
):
    decoder.FinalResult.return_value = json.dumps(
        {
            "text": "szene stadt regen",
            "result": [{"conf": confidence, "start": 0, "end": end}],
        }
    )
    fallback = _GeneralRecognition()
    frames = [_SILENCE] + [_SPEECH] * duration + [_SILENCE] * 10 + [_SPEECH]
    events = await _recognize(tmp_path, frames, fallback, ambiguous=ambiguous)
    assert events == [SpeechDetected(), FinalTranscript("general")]
    assert fallback.frames == frames
    assert fallback.previous == "Welche Szene?"
