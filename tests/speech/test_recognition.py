import asyncio
from collections.abc import AsyncGenerator, AsyncIterable, Mapping, Sequence

from vocalbin import Stream, StreamingSpeechToText, events

from cara.audio import AudioFormat
from cara.speech import (
    FinalTranscript,
    LikelyTranscript,
    RecognitionEvent,
    SpeechDetected,
    SpeechResumed,
    TurnRecognition,
)


class _ScriptedStreamingRecognizer(StreamingSpeechToText):
    """Reports the scripted turn events once it has heard the given audio chunk."""

    def __init__(self, script: Mapping[int, Sequence[events.Event]]) -> None:
        self._script = script

    def listen(self, audio: AsyncIterable[bytes]) -> Stream[events.Event]:
        return Stream(self._listen(audio))

    async def _listen(
        self, audio: AsyncIterable[bytes]
    ) -> AsyncGenerator[events.Event]:
        index = 0
        async for _chunk in audio:
            for event in self._script.get(index, ()):
                yield event
            index += 1


class _TurnTranscriber:
    """Writes each turn down as the next scripted text, or fails with it."""

    def __init__(self, *texts: str | Exception) -> None:
        self._texts = list(texts)
        self.heard: list[tuple[bytes, str | None]] = []

    async def transcribe(
        self, pcm: bytes, audio_format: AudioFormat, *, previous_reply: str | None
    ) -> str:
        self.heard.append((pcm, previous_reply))
        text = self._texts.pop(0)
        if isinstance(text, Exception):
            raise text
        return text


async def _chunks(count: int) -> AsyncGenerator[bytes]:
    for index in range(count):
        yield bytes([index])


def _recognize(
    script: Mapping[int, Sequence[events.Event]],
    turn_transcriber: _TurnTranscriber,
    *,
    previous_reply: str | None = None,
) -> list[RecognitionEvent]:
    async def run() -> list[RecognitionEvent]:
        streaming_stt = _ScriptedStreamingRecognizer(script)
        recognition = TurnRecognition(streaming_stt, AudioFormat(), turn_transcriber)
        audio = _chunks(max(script) + 1)
        stream = recognition.recognize(audio, previous_reply=previous_reply)
        async with asyncio.timeout(5):
            return [event async for event in stream]

    return asyncio.run(run())


def test_the_turn_transcriber_writes_down_the_finished_turn() -> None:
    turn_transcriber = _TurnTranscriber("Mach das Licht im Arbeitszimmer an.")

    recognized = _recognize(
        {
            0: [events.TurnStart()],
            2: [events.TurnEnd(transcript="Mach das letzte Mal Arbeitszimmer an.")],
        },
        turn_transcriber,
        previous_reply="Was soll ich tun?",
    )

    assert recognized == [
        SpeechDetected(),
        FinalTranscript("Mach das Licht im Arbeitszimmer an."),
    ]
    assert turn_transcriber.heard == [(b"\x00\x01\x02", "Was soll ich tun?")]


def test_the_transcript_from_the_likely_end_also_ends_the_turn() -> None:
    turn_transcriber = _TurnTranscriber("Stell den Timer auf zwölf Minuten.")

    recognized = _recognize(
        {
            1: [events.TurnEagerEnd(transcript="Stell den Teller auf zwölf Minuten.")],
            2: [events.TurnEnd(transcript="Stell den Teller auf zwölf Minuten.")],
        },
        turn_transcriber,
    )

    assert recognized == [
        LikelyTranscript("Stell den Timer auf zwölf Minuten."),
        FinalTranscript("Stell den Timer auf zwölf Minuten."),
    ]
    assert len(turn_transcriber.heard) == 1


def test_speaking_on_after_the_likely_end_writes_the_whole_turn_down_again() -> None:
    turn_transcriber = _TurnTranscriber(
        "Erinnere mich morgen daran,",
        "Erinnere mich morgen daran, den Müll rauszubringen.",
    )

    recognized = _recognize(
        {
            1: [events.TurnEagerEnd(transcript="Erinnere mich morgen daran")],
            2: [events.TurnResume()],
            3: [
                events.TurnEnd(
                    transcript="Erinnere mich morgen daran den Müll rauszubringen"
                )
            ],
        },
        turn_transcriber,
    )

    assert recognized == [
        LikelyTranscript("Erinnere mich morgen daran,"),
        SpeechResumed(),
        FinalTranscript("Erinnere mich morgen daran, den Müll rauszubringen."),
    ]
    assert [pcm for pcm, _ in turn_transcriber.heard] == [
        b"\x00\x01",
        b"\x00\x01\x02\x03",
    ]


def test_a_failed_transcription_keeps_what_the_streaming_recognizer_heard() -> None:
    turn_transcriber = _TurnTranscriber(ConnectionError("offline"))

    recognized = _recognize(
        {1: [events.TurnEnd(transcript=" Lauter. ")]}, turn_transcriber
    )

    assert recognized == [FinalTranscript("Lauter.")]


def test_a_turn_without_words_is_not_written_down() -> None:
    turn_transcriber = _TurnTranscriber()

    recognized = _recognize({1: [events.TurnEnd(transcript="")]}, turn_transcriber)

    assert recognized == [FinalTranscript("")]
    assert turn_transcriber.heard == []
