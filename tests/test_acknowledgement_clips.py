import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path

import pytest
from harnessed import Plugin, PluginScope
from harnessed.kernel import Scope
from harnessed.models import Model, ModelChunk, ModelRequest, TextPartRef, TextPurpose
from harnessed.testing import CallbackModel
from pydantic import ValidationError

from cara.audio import AudioFormat
from cara.extensions.acknowledgement_clips import (
    AcknowledgementClips,
    ClipPhrases,
    packaged_phrases,
    voice_name,
)
from cara.extensions.acknowledgement_clips.clips import RECORDINGS_DIR, ClipLibrary
from cara.settings import CaraSettings
from cara.speech import (
    SPEECH_SYNTHESIS,
    PrerenderedPhrase,
    SpeechSynthesis,
    VoiceEffect,
)
from cara.voice import ACKNOWLEDGE, AcknowledgementOutcome
from cara.voice.acknowledgement import acknowledged_phrases

_PHRASES = ClipPhrases(
    action=("On it.",), lookup=("Let me check.",), correction=("Got it.",)
)
_SAMPLE_RATE = AudioFormat().sample_rate
_VOICE = "test-voice"


class _ToneSynthesizer:
    """Speaks each phrase as a tone as long as its text, framed in half a second
    of silence, and notes every phrase it spoke."""

    def __init__(self, sample_rate: int = _SAMPLE_RATE) -> None:
        self.output_format = AudioFormat(sample_rate=sample_rate)
        self.synthesized: list[str] = []

    def warm_up(self) -> None:
        pass

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        silence = _silence(0.5)
        async for phrase in phrases:
            self.synthesized.append(phrase)
            yield silence + _tone(phrase) + silence


class _Speech(Plugin):
    def __init__(self, synthesizer: SpeechSynthesis) -> None:
        super().__init__()
        self._synthesizer = synthesizer

    async def setup(self, scope: PluginScope) -> None:
        scope.provide(SPEECH_SYNTHESIS, self._synthesizer)


@pytest.mark.parametrize(
    ("written", "acknowledgement"),
    [
        ("lookup", "Let me check."),
        ("Action.", "On it."),
        # Only the first word counts, however the model goes on.
        ("action, since the user wants the light off", "On it."),
        ("skip", None),
        ("I would say lookup", None),
    ],
)
def test_the_model_only_sorts_the_request_into_a_kind_of_stock_phrase(
    tmp_path: Path, written: str, acknowledgement: str | None
) -> None:
    async def run() -> str | None:
        plugins = [
            AcknowledgementClips(_answering(written), _PHRASES, tmp_path, voice=_VOICE)
        ]
        async with asyncio.timeout(5), Scope() as scope:
            await scope.install(plugins, strict=True)
            return await scope.get(ACKNOWLEDGE)("Wie wird das Wetter morgen?")

    assert asyncio.run(run()) == acknowledgement


def test_a_label_written_twice_in_two_text_parts_counts_once(tmp_path: Path) -> None:
    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        # Codex writes its answer as a preamble and then again in full.
        yield ModelChunk(text="lookup", text_part=TextPartRef(0, TextPurpose.PROGRESS))
        yield ModelChunk(text="lookup", text_part=TextPartRef(1, TextPurpose.ANSWER))

    async def run() -> str | None:
        plugins = [
            AcknowledgementClips(CallbackModel(write), _PHRASES, tmp_path, voice=_VOICE)
        ]
        async with asyncio.timeout(5), Scope() as scope:
            await scope.install(plugins, strict=True)
            return await scope.get(ACKNOWLEDGE)("Wie wird das Wetter morgen?")

    assert asyncio.run(run()) == "Let me check."


def test_a_correction_is_acknowledged_without_asking_the_model(tmp_path: Path) -> None:
    async def refuse(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        raise AssertionError("A correction needs no model")
        yield ModelChunk(text="")

    async def run() -> str | None:
        plugins = [
            AcknowledgementClips(
                CallbackModel(refuse), _PHRASES, tmp_path, voice=_VOICE
            )
        ]
        async with asyncio.timeout(5), Scope() as scope:
            await scope.install(plugins, strict=True)
            return await scope.get(ACKNOWLEDGE)("Nur direkte.", steering=True)

    assert asyncio.run(run()) == "Got it."


def test_stock_phrases_are_synthesized_once_and_then_played_from_disk(
    tmp_path: Path,
) -> None:
    first_voice = _ToneSynthesizer()
    later_voice = _ToneSynthesizer()

    first = asyncio.run(_recorded_correction(first_voice, tmp_path))
    later = asyncio.run(_recorded_correction(later_voice, tmp_path))

    assert first_voice.synthesized == ["On it.", "Let me check.", "Got it."]
    assert later_voice.synthesized == []
    assert first == later == "Got it."
    # Only a short margin of the silence around the speech remains.
    trimmed = _silence(0.03) + _tone("Got it.") + _silence(0.12)
    assert first.audio == later.audio == trimmed


def test_the_shipped_recordings_speak_every_english_stock_phrase(
    tmp_path: Path,
) -> None:
    phrases = packaged_phrases("en")
    assert phrases is not None
    recorded = RECORDINGS_DIR / voice_name("flux-warren-en", VoiceEffect.METALLIC)
    clip_library = ClipLibrary(phrases.all(), tmp_path, recorded=(recorded,))
    # Cara's text to speech speaks at 24 kHz.
    synthesizer = _ToneSynthesizer(sample_rate=24_000)

    asyncio.run(clip_library.render(synthesizer))

    assert synthesizer.synthesized == []
    assert all(clip_library.audio(phrase) for phrase in phrases.all())


def test_a_recorded_acknowledgement_keeps_its_speech_ahead_of_the_answer() -> None:
    async def answer() -> AsyncGenerator[str]:
        await asyncio.sleep(0.05)
        yield "Es bleibt trocken."

    async def acknowledge() -> str | None:
        return PrerenderedPhrase("Let me check.", b"speech")

    async def run() -> list[str]:
        acknowledgement = asyncio.create_task(acknowledge())
        settled: list[AcknowledgementOutcome] = []
        led = acknowledged_phrases(
            answer(), acknowledgement, lambda outcome, _: settled.append(outcome)
        )
        async with asyncio.timeout(5), led as phrases:
            spoken = [phrase async for phrase in phrases]
        assert settled == [AcknowledgementOutcome.SPOKEN]
        return spoken

    first, rest = asyncio.run(run())

    assert isinstance(first, PrerenderedPhrase)
    assert (first, first.audio) == ("Let me check. ", b"speech")
    assert rest == "Es bleibt trocken."


def test_clips_need_stock_phrases_in_the_reply_language() -> None:
    clips = {"style": "clips"}

    with pytest.raises(ValidationError, match="no stock phrases for the reply"):
        CaraSettings.model_validate({"language": "fr", "acknowledgements": clips})
    with pytest.raises(ValidationError, match="phrases need the clips style"):
        CaraSettings.model_validate(
            {
                "acknowledgements": {
                    "style": "phrased",
                    "phrases": _PHRASES.model_dump(),
                }
            }
        )
    own_phrases = clips | {"phrases": _PHRASES.model_dump()}
    settings = CaraSettings.model_validate(
        {"language": "fr", "acknowledgements": own_phrases}
    )

    assert settings.acknowledgements is not None
    assert settings.acknowledgements.phrases == _PHRASES


def test_acknowledgements_play_clips_by_default_where_cara_has_stock_phrases() -> None:
    def default_style(language: str | None) -> str:
        settings = CaraSettings.model_validate({"language": language})
        assert settings.acknowledgements is not None
        return settings.acknowledgements.style_for(settings.language)

    assert default_style("en") == "clips"
    assert default_style("fr") == "phrased"
    assert default_style(None) == "phrased"


async def _recorded_correction(
    synthesizer: _ToneSynthesizer, clips_dir: Path
) -> PrerenderedPhrase:
    """The correction's acknowledgement once its speech is ready, rendered last."""
    plugins = [
        _Speech(synthesizer),
        AcknowledgementClips(_answering("skip"), _PHRASES, clips_dir, voice=_VOICE),
    ]
    async with asyncio.timeout(5), Scope() as scope:
        await scope.install(plugins, strict=True)
        acknowledge = scope.get(ACKNOWLEDGE)
        while True:
            acknowledgement = await acknowledge("Nur direkte.", steering=True)
            if isinstance(acknowledgement, PrerenderedPhrase):
                return acknowledgement
            await asyncio.sleep(0.01)


def _silence(seconds: float) -> bytes:
    samples = round(_SAMPLE_RATE * seconds)
    return bytes(samples * 2)


def _tone(phrase: str) -> bytes:
    """A loud square wave, ten milliseconds per character of ``phrase``."""
    period = [8_000, -8_000] * 80
    samples = period * len(phrase)
    return b"".join(sample.to_bytes(2, "little", signed=True) for sample in samples)


def _answering(written: str) -> Model:
    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        yield ModelChunk(text=written)

    return CallbackModel(write)
