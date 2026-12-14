import asyncio
import os
import subprocess
import sys
import wave
from pathlib import Path

import pytest
from doubles import CHUNK, FakeAudioDevices, ManualActivationSource, cara_host
from harnessed import Plugin, hook
from harnessed.testing import ScriptedModel

from cara import run_channels
from cara.audio import AudioFormat, BufferedAudio
from cara.extensions.speakers import SpeakerIdentification
from cara.speech import SPEECH_RECOGNITION, SPEECH_SYNTHESIS, FinalTranscript
from cara.voice import (
    CollectVoiceInputs,
    ListenActivation,
    SpokenConversation,
    VoiceTurns,
)
from cara.voice.lifecycle import (
    AssistantSpeechCompleted,
    SessionStarted,
    UserSpeechEnded,
    UserTurnStarted,
)


@pytest.mark.skipif(
    os.getenv("CARA_TEST_SPEAKERS") != "1",
    reason="opt-in Windows speech synthesis and model download",
)
def test_identifies_alternating_synthetic_speakers_and_rejects_guest(tmp_path):
    # Enrollment and playback use different sentences. All three voices say
    # the exact same test sentences, so the words cannot distinguish them.
    script = Path(__file__).with_name("synthesize.ps1")
    subprocess.run(
        ["powershell", "-NoProfile", "-File", str(script), str(tmp_path)],
        check=True,
        timeout=300,
    )
    cli = [
        sys.executable,
        "-m",
        "cara.extensions.speakers",
        "--directory",
        str(tmp_path),
    ]
    for name in ("Hedda", "Stefan"):
        recordings = [str(tmp_path / f"{name}-{i}.wav") for i in (0, 1)]
        subprocess.run([*cli, "enroll", name, *recordings], check=True, timeout=120)

    probes = [
        tmp_path / f"{name}-{i}.wav"
        for i in (2, 3)
        for name in ("Hedda", "Stefan", "Katja")
    ]
    results = []
    devices = FakeAudioDevices()
    activation = ManualActivationSource()
    end_of_clip = bytes(2)

    class OfflineSpeech(Plugin):
        output_format = AudioFormat()

        async def setup(self, scope):
            scope.provide(SPEECH_RECOGNITION, self)
            scope.provide(SPEECH_SYNTHESIS, self)

        async def recognize(self, audio, *, previous_reply=None, keyterms=()):
            async for frame in audio:
                if frame == end_of_clip:
                    yield FinalTranscript("Hallo")
                    return

        def warm_up(self):
            pass

        async def synthesize(self, phrases):
            async for _phrase in phrases:
                yield CHUNK

        @hook(CollectVoiceInputs)
        def _register(self, event):
            event.activations.append(activation)

        @hook(SessionStarted)
        def _activate(self, event):
            activation.activate(ListenActivation())

        @hook(UserTurnStarted)
        async def _speak(self, event):
            if len(results) >= len(probes):
                return
            with wave.open(str(probes[len(results)]), "rb") as wav:
                while pcm := wav.readframes(1280):
                    devices.input.emit(pcm.ljust(len(CHUNK), b"\0"))
                    await asyncio.sleep(0)
            devices.input.emit(end_of_clip)

        @hook(UserSpeechEnded)
        def _result(self, event):
            results.append(event.speaker)

        @hook(AssistantSpeechCompleted)
        def _stop(self, event):
            if len(results) == len(probes):
                activation.end()

    plugins = [
        devices.plugin(),
        BufferedAudio(),
        OfflineSpeech(),
        SpeakerIdentification(tmp_path),
        SpokenConversation(5),
        VoiceTurns(),
    ]
    model = ScriptedModel(["Hallo."] * len(probes))
    host = cara_host(model, host_plugins=plugins)

    async def run():
        async with asyncio.timeout(30):
            await run_channels(host)

    asyncio.run(run())
    assert [match.name for match in results] == ["Hedda", "Stefan", None] * 2
