import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Protocol, cast

from cara.audio import AudioFrame, AudioOverrunError, BufferedAudioInput
from cara.extensions.wake_word import (
    SwitchableWakeWord,
    WakeWord,
    WakeWordSettings,
)
from cara.extensions.wake_word.listener import WakeWordListener
from cara.voice import WakeWordDetection


class _Detector(Protocol):
    calls: list[tuple[bytes, "_DetectorFormat"]]
    reset_count: int


class _DetectorFormat(Protocol):
    sample_rate: int
    channels: int
    sample_format: str


class _DetectionResult(Protocol):
    score: float
    name: str


class _Reader:
    def __init__(
        self,
        owner: "_BufferedInput",
        items: list[AudioFrame | AudioOverrunError],
    ) -> None:
        self._owner = owner
        self._items = iter(items)
        self.closed = False

    def __aiter__(self) -> AsyncIterator[AudioFrame]:
        return self

    async def __anext__(self) -> AudioFrame:
        try:
            item = next(self._items)
        except StopIteration:
            self._owner.reader_finished()
            raise StopAsyncIteration from None
        if isinstance(item, AudioOverrunError):
            self._owner.reader_finished()
            raise item
        return item

    async def aclose(self) -> None:
        self.closed = True


class _BufferedInput:
    sample_rate = 16_000
    channels = 1
    chunk_seconds = 0.1

    def __init__(self, *readers: list[AudioFrame | AudioOverrunError]) -> None:
        self._pending = list(readers)
        self._running = True
        self.opened: list[_Reader] = []

    @property
    def is_running(self) -> bool:
        return self._running

    async def open_reader(self) -> _Reader:
        reader = _Reader(self, self._pending.pop(0))
        self.opened.append(reader)
        return reader

    def reader_finished(self) -> None:
        self._running = bool(self._pending)


def test_cooldown_counts_audio_chunks_between_detections(
    detector_factory: Callable[..., list[_Detector]],
    detection_result: _DetectionResult,
) -> None:
    detector_factory(detection_result, detection_result, detection_result)
    buffered_input = _BufferedInput(
        [
            AudioFrame(sequence=56, pcm=b"wake word"),
            AudioFrame(sequence=62, pcm=b"same utterance, 6 chunks later"),
            AudioFrame(sequence=98, pcm=b"new utterance, 42 chunks later"),
        ]
    )
    listener = WakeWordListener(
        cast(BufferedAudioInput, buffered_input),
        switchable_wake_word=SwitchableWakeWord(WakeWordSettings(cooldown=1.9)),
    )

    detections = asyncio.run(_collect(listener.detections()))

    assert [item.sequence for item in detections] == [56, 98]


def test_cooldown_survives_reopening_the_reader_after_an_overrun(
    detector_factory: Callable[..., list[_Detector]],
    detection_result: _DetectionResult,
) -> None:
    detector_factory(detection_result, detection_result, detection_result)
    buffered_input = _BufferedInput(
        [
            AudioFrame(sequence=62, pcm=b"wake word"),
            AudioOverrunError("reader fell behind"),
        ],
        [
            AudioFrame(sequence=63, pcm=b"same utterance at the live tail"),
            AudioFrame(sequence=200, pcm=b"new utterance"),
        ],
    )
    listener = WakeWordListener(
        cast(BufferedAudioInput, buffered_input),
        switchable_wake_word=SwitchableWakeWord(WakeWordSettings(cooldown=1.9)),
    )

    detections = asyncio.run(_collect(listener.detections()))

    assert [item.sequence for item in detections] == [62, 200]


def test_detects_configured_wake_word_and_applies_audio_cooldown(
    detector_factory: Callable[..., list[_Detector]],
    detection_result: _DetectionResult,
) -> None:
    created = detector_factory(detection_result, detection_result, None)
    buffered_input = _BufferedInput(
        [
            AudioFrame(sequence=1, pcm=b"first"),
            AudioFrame(sequence=2, pcm=b"same utterance"),
            AudioFrame(sequence=20, pcm=b"silence"),
        ]
    )
    listener = WakeWordListener(
        cast(BufferedAudioInput, buffered_input),
        switchable_wake_word=SwitchableWakeWord(
            WakeWordSettings(wake_word=WakeWord.ALEXA, cooldown=1.5)
        ),
    )

    detections = asyncio.run(_collect(listener.detections()))

    assert listener.phrase == "alexa"
    assert [(item.sequence, item.score, item.name) for item in detections] == [
        (1, 0.91, "hey_mycroft")
    ]
    assert [call[0] for call in created[0].calls] == [
        b"first",
        b"same utterance",
        b"silence",
    ]
    detector_format = created[0].calls[0][1]
    assert detector_format.sample_rate == 16_000
    assert detector_format.channels == 1
    assert detector_format.sample_format == "pcm_s16le"
    assert buffered_input.opened[0].closed


def test_recovers_from_an_overrun_and_reopens_at_the_live_tail(
    detector_factory: Callable[..., list[_Detector]],
    detection_result: _DetectionResult,
    caplog,
) -> None:
    created = detector_factory(detection_result)
    buffered_input = _BufferedInput(
        [AudioOverrunError("reader fell behind")],
        [AudioFrame(sequence=200, pcm=b"live")],
    )
    listener = WakeWordListener(
        cast(BufferedAudioInput, buffered_input),
        switchable_wake_word=SwitchableWakeWord(WakeWordSettings()),
    )

    detections = asyncio.run(_collect(listener.detections()))

    assert [item.sequence for item in detections] == [200]
    assert created[0].reset_count == 1
    assert all(reader.closed for reader in buffered_input.opened)
    assert "overran the audio buffer" in caplog.text


def test_speaker_cannot_wake_cara_or_start_a_cooldown_for_the_user(
    detector_factory: Callable[..., list[_Detector]],
    detection_result: _DetectionResult,
) -> None:
    created = detector_factory(None, detection_result)
    buffered_input = _BufferedInput(
        [
            AudioFrame(0, b"start of phrase"),
            AudioFrame(1, b"speaker wake word", echo_confidence=0.8),
            AudioFrame(2, b"speaker tail", echo_confidence=0.7),
            AudioFrame(3, b"user wake word", echo_confidence=0.1),
        ]
    )
    listener = WakeWordListener(
        cast(BufferedAudioInput, buffered_input),
        switchable_wake_word=SwitchableWakeWord(WakeWordSettings()),
    )

    detections = asyncio.run(_collect(listener.detections()))
    assert [d.sequence for d in detections] == [3]
    assert created[0].reset_count == 1
    assert [pcm for pcm, _ in created[0].calls] == [
        b"start of phrase",
        b"user wake word",
    ]


def test_a_switched_wake_word_takes_over_from_the_next_frame(
    detector_factory: Callable[..., list[_Detector]],
    detection_result: _DetectionResult,
) -> None:
    created = detector_factory(detection_result)
    switchable_wake_word = SwitchableWakeWord(WakeWordSettings())
    friday = WakeWordSettings(wake_word=WakeWord.HEY_FRIDAY)
    buffered_input = _SwitchingInput(
        lambda: switchable_wake_word.apply(friday),
        AudioFrame(0, b"hey mycroft"),
        AudioFrame(100, b"hey friday"),
    )
    listener = WakeWordListener(
        cast(BufferedAudioInput, buffered_input),
        switchable_wake_word=switchable_wake_word,
    )

    detections = asyncio.run(_collect(listener.detections()))

    assert [item.sequence for item in detections] == [0, 100]
    assert listener.phrase == "hey friday"
    assert [pcm for pcm, _ in created[0].calls] == [b"hey mycroft"]
    assert [pcm for pcm, _ in created[-1].calls] == [b"hey friday"]


class _SwitchingReader(_Reader):
    """Switches the wake word before it delivers the second frame."""

    def __init__(
        self,
        owner: "_BufferedInput",
        items: list[AudioFrame | AudioOverrunError],
        switch: Callable[[], Awaitable[None]],
    ) -> None:
        super().__init__(owner, items)
        self._switch = switch
        self._delivered = 0

    async def __anext__(self) -> AudioFrame:
        if self._delivered == 1:
            await self._switch()
        self._delivered += 1
        return await super().__anext__()


class _SwitchingInput(_BufferedInput):
    def __init__(
        self, switch: Callable[[], Awaitable[None]], *frames: AudioFrame
    ) -> None:
        super().__init__(list(frames))
        self._switch = switch

    async def open_reader(self) -> _Reader:
        reader = _SwitchingReader(self, self._pending.pop(0), self._switch)
        self.opened.append(reader)
        return reader


async def _collect(
    detections: AsyncIterator[WakeWordDetection],
) -> list[WakeWordDetection]:
    return [detection async for detection in detections]
