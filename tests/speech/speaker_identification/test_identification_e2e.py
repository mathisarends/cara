import asyncio
import os
import subprocess
import sys
import wave
from pathlib import Path

import pytest
from doubles import (
    CHUNK,
    FakeAudioDevices,
    ManualActivationSource,
    StreamingAudioInput,
    cara_host,
)
from harnessed import Plugin, hook
from harnessed.testing import ScriptedModel

from cara import run_channels
from cara.audio import AudioFormat, BufferedAudio
from cara.speech import (
    SPEECH_RECOGNITION,
    SPEECH_SYNTHESIS,
    FinalTranscript,
    SpeakerMatch,
)
from cara.speech.speaker_identification import SpeakerIdentification
from cara.voice import CollectVoiceInputs, ListenActivation, VoiceTurns
from cara.voice.backends.pipeline import SpokenConversation
from cara.voice.lifecycle import (
    AssistantSpeechCompleted,
    SessionStarted,
    UserSpeechEnded,
    UserTurnStarted,
)

_END_OF_CLIP = bytes(2)


@pytest.fixture
def enrolled_speakers(tmp_path: Path) -> Path:
    script = Path(__file__).with_name("synthesize.ps1")
    subprocess.run(
        ["powershell", "-NoProfile", "-File", str(script), str(tmp_path)],
        check=True,
        timeout=300,
    )
    cli = [
        sys.executable,
        "-m",
        "cara.speech.speaker_identification",
        "--directory",
        str(tmp_path),
    ]
    for name in ("Hedda", "Stefan"):
        recordings = [str(tmp_path / f"{name}-{i}.wav") for i in (0, 1)]
        subprocess.run([*cli, "enroll", name, *recordings], check=True, timeout=120)
    return tmp_path


@pytest.mark.skipif(
    os.getenv("CARA_TEST_SPEAKERS") != "1",
    reason="opt-in Windows speech synthesis and model download",
)
async def test_identifies_alternating_synthetic_speakers_and_rejects_guest(
    enrolled_speakers: Path,
):
    probes = [
        enrolled_speakers / f"{name}-{i}.wav"
        for i in (2, 3)
        for name in ("Hedda", "Stefan", "Katja")
    ]
    devices = FakeAudioDevices()
    results = []
    offline_speech = _OfflineSpeech(devices.input, probes, results)
    plugins = [
        devices.plugin(),
        BufferedAudio(),
        offline_speech,
        SpeakerIdentification(enrolled_speakers),
        SpokenConversation(5),
        VoiceTurns(),
    ]
    model = ScriptedModel(["Hallo."] * len(probes))
    host = cara_host(model, host_plugins=plugins)

    async with asyncio.timeout(30):
        await run_channels(host)
    assert [match.name for match in results] == [
        "Hedda",
        "Stefan",
        None,
    ] * 2


class _OfflineSpeech(Plugin):
    output_format = AudioFormat()

    def __init__(
        self,
        microphone: StreamingAudioInput,
        probes: list[Path],
        results: list[SpeakerMatch],
    ) -> None:
        super().__init__()
        self._microphone = microphone
        self._probes = probes
        self._results = results
        self._activation = ManualActivationSource()

    async def setup(self, scope):
        scope.provide(SPEECH_RECOGNITION, self)
        scope.provide(SPEECH_SYNTHESIS, self)

    async def recognize(self, audio, *, previous_reply=None):
        async for frame in audio:
            if frame == _END_OF_CLIP:
                yield FinalTranscript("Hallo")
                return

    def warm_up(self):
        pass

    async def synthesize(self, phrases):
        async for _phrase in phrases:
            yield CHUNK

    @hook(CollectVoiceInputs)
    def _register(self, event):
        event.activations.append(self._activation)

    @hook(SessionStarted)
    def _activate(self, event):
        self._activation.activate(ListenActivation())

    @hook(UserTurnStarted)
    async def _speak(self, event):
        if len(self._results) >= len(self._probes):
            return
        with wave.open(str(self._probes[len(self._results)]), "rb") as wav:
            while pcm := wav.readframes(1280):
                self._microphone.emit(pcm.ljust(len(CHUNK), b"\0"))
                await asyncio.sleep(0)
        self._microphone.emit(_END_OF_CLIP)

    @hook(UserSpeechEnded)
    def _result(self, event):
        self._results.append(event.speaker)

    @hook(AssistantSpeechCompleted)
    def _stop(self, event):
        if len(self._results) == len(self._probes):
            self._activation.end()
