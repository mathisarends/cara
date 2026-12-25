"""Find where to cut the wake word off the command that follows it.

Cara wakes on the audio frame where the wake word's score crosses
``wake_word.sensitivity``, which is not where the wake word ends. Speech
recognition should hear only the command: no rest of the wake word before it,
and no first sound of it missing. This script records the wake word followed by
commands, once with a pause and once in one breath. It then replays every
recording through the wake word model and through Deepgram, once for each way of
cutting, and shows which cut leaves the recognizer exactly the command:

    uv run --env-file .env python scripts/wake_word_cut.py record
    uv run --env-file .env python scripts/wake_word_cut.py evaluate

The cuts, counted in Cara's 80 ms frames:

    pre-roll   what Cara does today: from the detection frame minus its pre-roll
    detection  from the frame after the detection frame
    peak       from the frame after the wake word's score peaks
    pause      past the rest of the wake word and the pause after it, to the
               command; without such a pause, from the frame after detection

``evaluate --silence-ms 640`` sends that much silence before every cut, which
Cara does not do today, to see whether the recognizer needs a start to hear.

Recordings and results live in ~/.cara/experiments/wake-word-cut unless --dir
names another directory. The wake word, its sensitivity and the Deepgram
settings come from ~/.cara/cara.yml.
"""

import argparse
import asyncio
import json
import math
import re
import statistics
import time
import warnings
import wave
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

import numpy as np
from openwakeword.model import Model
from pysilero_vad import SileroVoiceActivityDetector
from rich.console import Console
from rich.table import Table
from vocalbin import LiveAudio, events
from vocalbin.deepgram import Transcriber, TurnDetection

from cara.extensions.local_audio import LocalMicrophone
from cara.extensions.wake_word import WakeWordSettings
from cara.settings import CaraSettings, load_settings

_SETTINGS_PATH = Path.home() / ".cara" / "cara.yml"
_SAMPLE_RATE = 16_000
_BYTES_PER_SAMPLE = 2
# Cara's microphone delivers 80 ms of audio at a time, the frame the wake word
# model scores.
_FRAME_SAMPLES = 1_280
_FRAME_BYTES = _FRAME_SAMPLES * _BYTES_PER_SAMPLE
_FRAME_SECONDS = _FRAME_SAMPLES / _SAMPLE_RATE
# The audio Cara's capture keeps from before the detection frame.
_PRE_ROLL_SECONDS = 0.16
# The wake word model scores nothing useful until it has heard about this much
# audio, so every take keeps this much of the room from before it began.
_LEAD_IN_SECONDS = 2.5
_LEAD_IN_FRAMES = round(_LEAD_IN_SECONDS / _FRAME_SECONDS)
_LEAD_OUT_SECONDS = 0.5
# Speech this close to the end of a take was probably cut off.
_EDGE_SECONDS = 0.15
# Silence sent after each recording, so the recognizer can end the turn.
_TRAILING_SILENCE_SECONDS = 4.0
_SPEECH_PROBABILITY = 0.5
# Speech shorter than this is a click or a breath.
_MIN_SPEECH_FRAMES = 2
# How long after the detection the score can still be rising.
_SCORE_LAG_FRAMES = 12
_DEFAULT_GAP_MS = 160
_DEFAULT_TAIL_MS = 480

_console = Console()


class _Style(StrEnum):
    PAUSE = "pause"
    BREATH = "breath"


_STYLE_HINTS = {
    _Style.PAUSE: "Wake word, wait as you would for Cara's sound, then the command.",
    _Style.BREATH: "Wake word and command in one breath, without a pause.",
}


class _Cut(StrEnum):
    PRE_ROLL = "pre-roll"
    DETECTION = "detection"
    PEAK = "peak"
    PAUSE = "pause"


class _Outcome(StrEnum):
    # The recognizer heard the command and nothing before it.
    CLEAN = "clean"
    # The command starts right, but a later word was misheard.
    MISHEARD = "misheard"
    # Words before the command: a rest of the wake word.
    WAKE_WORD = "wake word"
    # The command's first word is missing or garbled.
    CUT = "cut"
    # The recognizer ended the turn before the command was over, so Cara
    # would have answered only its first part.
    ENDED_EARLY = "ended early"
    NOTHING = "nothing"


# Outcomes that leave Cara the start of the command as spoken.
_START_KEPT = frozenset({_Outcome.CLEAN, _Outcome.MISHEARD})


@dataclass(frozen=True, slots=True)
class _Command:
    key: str
    text: str
    # Other spellings that count as correct, such as digits for number words.
    alternatives: tuple[str, ...] = ()


# The commands start with a plosive, a fricative and a vowel, and some are a
# single short word, because each of these is cut differently.
_COMMANDS = {
    "en": (
        _Command("light", "Turn on the light in the office."),
        _Command(
            "weather",
            "What's the weather tomorrow?",
            ("What is the weather tomorrow?",),
        ),
        _Command(
            "timer",
            "Set a timer for ten minutes.",
            ("Set a timer for 10 minutes.",),
        ),
        _Command("list", "Add milk to the shopping list."),
        _Command("louder", "Louder."),
        _Command("pause", "Pause."),
    ),
    "de": (
        _Command("licht", "Mach das Licht im Arbeitszimmer an."),
        _Command("wetter", "Wie wird das Wetter morgen?"),
        _Command(
            "timer",
            "Stell einen Timer auf zehn Minuten.",
            ("Stell einen Timer auf 10 Minuten.",),
        ),
        _Command("muell", "Erinnere mich an den Müll."),
        _Command("lauter", "Lauter."),
        _Command("stopp", "Stopp.", ("Stop.",)),
    ),
}


@dataclass(frozen=True, slots=True)
class _Take:
    command: _Command
    style: _Style

    @property
    def key(self) -> str:
        return f"{self.command.key}-{self.style}"


@dataclass(frozen=True, slots=True)
class _Analysis:
    """What the wake word model and the voice activity detector hear in a take."""

    scores: tuple[float, ...]
    speech: tuple[bool, ...]
    # The first frame whose score reaches the sensitivity; None if Cara slept.
    detection: int | None

    def spans(self, gap_frames: int) -> list[tuple[int, int]]:
        """The stretches of speech, as [start, end) frames.

        Speech that pauses for less than ``gap_frames`` is one stretch.
        """
        spans: list[tuple[int, int]] = []
        for frame, is_speech in enumerate(self.speech):
            if not is_speech:
                continue
            if spans and frame - spans[-1][1] < gap_frames:
                spans[-1] = (spans[-1][0], frame + 1)
            else:
                spans.append((frame, frame + 1))
        return [
            (start, end) for start, end in spans if end - start >= _MIN_SPEECH_FRAMES
        ]


@dataclass(frozen=True, slots=True)
class _Heard:
    cut: str
    # The first frame sent, counted from the detection frame.
    start_frame: int
    # The transcript of every turn the recognizer ended; Cara uses the first.
    turns: tuple[str, ...]
    outcome: str


@dataclass(frozen=True, slots=True)
class _Result:
    key: str
    style: str
    command: str
    score: float | None
    # Milliseconds from the end of the wake word to its detection, and from
    # the detection to the start of the command; known for pause takes only.
    detection_lag_ms: int | None
    command_after_detection_ms: int | None
    heard: tuple[_Heard, ...]


class _WakeWordScorer:
    """Scores every frame with the wake word model Cara listens with."""

    def __init__(self, settings: WakeWordSettings) -> None:
        self._model_path = settings.wake_word.model.path
        self._sensitivity = settings.sensitivity
        # onnxruntime warns about missing GPU providers it falls back from.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            self._model = Model(wakeword_model_paths=[str(self._model_path)])

    @property
    def sensitivity(self) -> float:
        return self._sensitivity

    def scores(self, pcm: bytes) -> tuple[float, ...]:
        self._model.reset()
        scores: list[float] = []
        for offset in range(0, len(pcm) - _FRAME_BYTES + 1, _FRAME_BYTES):
            frame = np.frombuffer(pcm[offset : offset + _FRAME_BYTES], dtype="<i2")
            # predict returns a (scores, timings) tuple only with timing=True.
            prediction = self._model.predict(frame)
            if not isinstance(prediction, dict):
                raise TypeError("openWakeWord returned timings instead of scores")
            scores.append(float(prediction[self._model_path.stem]))
        return tuple(scores)


def main() -> None:
    settings = load_settings(_SETTINGS_PATH)
    parser = argparse.ArgumentParser(
        description="Find where to cut the wake word off the command."
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path.home() / ".cara" / "experiments" / "wake-word-cut",
        help="where recordings and results are kept",
    )
    parser.add_argument(
        "--language",
        choices=sorted(_COMMANDS),
        default=_command_language(settings),
        help="language of the commands; default: the one Cara recognizes",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser("record", help="record the takes")
    record.add_argument("keys", nargs="*", help="takes to record, e.g. light-pause")
    record.add_argument(
        "--redo", action="store_true", help="record again what is already recorded"
    )
    record.add_argument(
        "--device", type=int, help="PortAudio input index; default: Cara's microphone"
    )

    evaluate = commands.add_parser("evaluate", help="replay the recordings")
    evaluate.add_argument("keys", nargs="*", help="takes to evaluate")
    evaluate.add_argument("--label", help="name of the result file")
    evaluate.add_argument(
        "--gap-ms",
        type=int,
        default=_DEFAULT_GAP_MS,
        help="shortest silence that ends the wake word, for the pause cut",
    )
    evaluate.add_argument(
        "--tail-ms",
        type=int,
        default=_DEFAULT_TAIL_MS,
        help="longest the wake word runs on after its detection, for the pause cut",
    )
    evaluate.add_argument(
        "--silence-ms",
        type=int,
        default=0,
        help="silence sent before every cut; Cara sends none",
    )
    evaluate.add_argument("--parallel", type=int, default=6)

    arguments = parser.parse_args()
    takes = _selected(arguments.language, arguments.keys)
    recordings = arguments.dir / "recordings" / arguments.language
    match arguments.command:
        case "record":
            recordings.mkdir(parents=True, exist_ok=True)
            asyncio.run(
                _record(
                    recordings,
                    takes,
                    settings,
                    device_index=arguments.device,
                    redo=arguments.redo,
                )
            )
        case "evaluate":
            asyncio.run(
                _evaluate(arguments.dir, recordings, takes, settings, arguments)
            )


def _command_language(settings: CaraSettings) -> str:
    if settings.deepgram.stt_model.endswith("-en"):
        return "en"
    languages = settings.deepgram.stt_languages or ()
    return next((language for language in languages if language in _COMMANDS), "de")


def _selected(language: str, keys: Sequence[str]) -> tuple[_Take, ...]:
    takes = tuple(
        _Take(command, style) for command in _COMMANDS[language] for style in _Style
    )
    if not keys:
        return takes
    known = {take.key for take in takes}
    if unknown := [key for key in keys if key not in known]:
        raise SystemExit(f"Unknown takes: {', '.join(unknown)}")
    return tuple(take for take in takes if take.key in keys)


async def _record(
    recordings: Path,
    takes: Sequence[_Take],
    settings: CaraSettings,
    *,
    device_index: int | None,
    redo: bool,
) -> None:
    if device_index is None:
        device_index = _cara_microphone(settings)
    phrase = settings.wake_word.wake_word.phrase.title()
    scorer = _WakeWordScorer(settings.wake_word)
    _console.print(
        f"Recording from PortAudio input {device_index} into {recordings}.\n"
        f'Say "{phrase}" and then the command, the way you would to Cara.\n'
    )
    microphone = LocalMicrophone(device_index, sample_rate=_SAMPLE_RATE)
    await microphone.start()
    recorder = _Recorder(microphone)
    capturing = asyncio.create_task(recorder.capture())
    try:
        # The first take needs the room's sound before it, like every other.
        await asyncio.sleep(_LEAD_IN_SECONDS)
        for number, take in enumerate(takes, start=1):
            path = recordings / f"{take.key}.wav"
            if path.exists() and not redo:
                continue
            _console.rule(f"{number}/{len(takes)}  {take.key}")
            separator = " …" if take.style is _Style.PAUSE else ","
            _console.print(f"\n  [bold]{phrase}{separator} {take.command.text}[/bold]")
            _console.print(f"  [yellow]{_STYLE_HINTS[take.style]}[/yellow]")
            pcm = await _record_take(recorder, take, scorer)
            _write_wav(path, pcm)
    finally:
        recorder.stop()
        await capturing
        await microphone.stop()
    _console.print("\nAll takes are recorded.")


def _cara_microphone(settings: CaraSettings) -> int | None:
    for source in settings.audio.inputs.values():
        if source != "node":
            return source
    return None


class _Recorder:
    """Keeps the microphone open and cuts each take out of what it hears.

    The capture runs for the whole session, as it does while Cara listens, so
    each take keeps the room's sound from before it began.
    """

    def __init__(self, microphone: LocalMicrophone) -> None:
        self._microphone = microphone
        self._chunks: list[bytes] = []
        self._stopped = False

    async def capture(self) -> None:
        async for chunk in self._microphone.stream_chunks():
            self._chunks.append(chunk)
            if self._stopped:
                return

    def stop(self) -> None:
        self._stopped = True

    def position(self) -> int:
        """Return how many chunks have been captured so far."""
        return len(self._chunks)

    def take(self, start: int, end: int) -> bytes:
        return b"".join(self._chunks[max(start, 0) : end])


async def _record_take(
    recorder: _Recorder, take: _Take, scorer: _WakeWordScorer
) -> bytes:
    """Record one take, again until Cara would have woken on it."""
    while True:
        await _ask("\nEnter, then speak.")
        start = recorder.position() - _LEAD_IN_FRAMES
        await _ask("[red]● recording[/red] - Enter when you are done.")
        await asyncio.sleep(_LEAD_OUT_SECONDS)
        pcm = recorder.take(start, recorder.position())
        analysis = _analyze(pcm, scorer)
        problem = _take_problem(pcm, take, analysis, scorer.sensitivity)
        if problem is None:
            answer = await _ask(
                f"[green]{_take_summary(take, analysis)}[/green]"
                " Enter keeps it, r repeats."
            )
            if answer.strip().lower() != "r":
                return pcm
        else:
            answer = await _ask(
                f"[red]{problem}[/red] Enter repeats, k keeps it anyway."
            )
            if answer.strip().lower() == "k":
                return pcm


def _take_problem(
    pcm: bytes, take: _Take, analysis: _Analysis, sensitivity: float
) -> str | None:
    """Say why a take cannot be evaluated, or None if it can."""
    spans = analysis.spans(_frames_for(_DEFAULT_GAP_MS))
    if not spans:
        return "No speech heard."
    if spans[0][0] < _LEAD_IN_FRAMES - _frames_for(500):
        return "You were speaking before you pressed Enter."
    duration = len(pcm) / (_SAMPLE_RATE * _BYTES_PER_SAMPLE)
    if duration - spans[-1][1] * _FRAME_SECONDS < _EDGE_SECONDS:
        return "You were still speaking when the recording ended."
    if analysis.detection is None:
        return (
            f"Cara would not have woken: the score peaked at "
            f"{max(analysis.scores):.2f}, below {sensitivity:.2f}."
        )
    if take.style is _Style.PAUSE and len(spans) < 2:
        return "No pause heard between the wake word and the command."
    return None


def _take_summary(take: _Take, analysis: _Analysis) -> str:
    detection = analysis.detection
    if detection is None:
        return "Complete."
    summary = f"Woke at score {analysis.scores[detection]:.2f}."
    timing = _pause_timing(take, analysis, _frames_for(_DEFAULT_GAP_MS))
    if timing is not None:
        lag, _ = timing
        summary += f" Detected {_ms(lag):+d} ms after the wake word ended."
    return summary


async def _ask(prompt: str) -> str:
    return await asyncio.to_thread(_console.input, prompt + " ")


def _analyze(pcm: bytes, scorer: _WakeWordScorer) -> _Analysis:
    scores = scorer.scores(pcm)
    detection = next(
        (frame for frame, score in enumerate(scores) if score >= scorer.sensitivity),
        None,
    )
    return _Analysis(
        scores=scores, speech=_speech(pcm, len(scores)), detection=detection
    )


def _speech(pcm: bytes, frame_count: int) -> tuple[bool, ...]:
    """Tell for every frame whether it carries speech.

    The detector scores windows of 32 ms; a frame carries speech when a window
    that ends in it does.
    """
    detector = SileroVoiceActivityDetector()
    window_samples = detector.chunk_samples()
    window_bytes = window_samples * _BYTES_PER_SAMPLE
    probabilities = [0.0] * frame_count
    for index, offset in enumerate(range(0, len(pcm) - window_bytes + 1, window_bytes)):
        probability = detector.process_chunk(pcm[offset : offset + window_bytes])
        frame = ((index + 1) * window_samples - 1) // _FRAME_SAMPLES
        if frame < frame_count:
            probabilities[frame] = max(probabilities[frame], probability)
    return tuple(probability >= _SPEECH_PROBABILITY for probability in probabilities)


def _pause_timing(take: _Take, analysis: _Analysis, gap: int) -> tuple[int, int] | None:
    """Where the detection falls between wake word and command, in frames.

    Returns the frames from the wake word's last frame to the detection,
    negative when Cara detects the wake word before it is over, and the frames
    from the detection to the command's first frame. Only a pause take tells
    where the wake word ends.
    """
    spans = analysis.spans(gap)
    detection = analysis.detection
    if take.style is not _Style.PAUSE or detection is None or len(spans) < 2:
        return None
    wake_word_end = spans[0][1] - 1
    return detection - wake_word_end, spans[1][0] - detection


def _cut_starts(
    analysis: _Analysis, detection: int, sensitivity: float, gap: int, tail: int
) -> dict[_Cut, int]:
    """The first frame each cut sends to the recognizer."""
    return {
        _Cut.PRE_ROLL: _pre_roll_start(detection),
        _Cut.DETECTION: detection + 1,
        _Cut.PEAK: _peak_start(analysis.scores, detection, sensitivity),
        _Cut.PAUSE: _pause_start(analysis.speech, detection, gap, tail),
    }


def _pre_roll_start(detection: int) -> int:
    # The same arithmetic as BufferedAudioInput.open_reader.
    pre_roll_frames = math.ceil(_PRE_ROLL_SECONDS / _FRAME_SECONDS)
    return max(detection - max(pre_roll_frames - 1, 0), 0)


def _peak_start(scores: Sequence[float], detection: int, sensitivity: float) -> int:
    end = detection
    while (
        end + 1 < len(scores)
        and end + 1 - detection < _SCORE_LAG_FRAMES
        and scores[end + 1] >= sensitivity
    ):
        end += 1
    peak = max(range(detection, end + 1), key=lambda frame: scores[frame])
    return peak + 1


def _pause_start(speech: Sequence[bool], detection: int, gap: int, tail: int) -> int:
    """Start at the command, past the rest of the wake word and the pause after it.

    The wake word may still run on for up to ``tail`` frames after its
    detection; a silence of ``gap`` frames ends it. Without such a pause the
    user spoke in one breath, and the cut falls back to the frame after the
    detection.
    """
    fallback = detection + 1
    frame = detection
    while frame < len(speech) and speech[frame]:
        frame += 1
    pause_start = frame
    if pause_start - detection > tail:
        return fallback
    while frame < len(speech) and not speech[frame]:
        frame += 1
    if frame == len(speech):
        return fallback
    # A pause that already ran when the detection came needs no length.
    needed = gap if speech[detection] else 1
    if frame - pause_start < needed:
        return fallback
    # One frame of the pause leads in to the command.
    return max(frame - 1, detection)


async def _evaluate(
    directory: Path,
    recordings: Path,
    takes: Sequence[_Take],
    settings: CaraSettings,
    arguments: argparse.Namespace,
) -> None:
    recorded = [take for take in takes if (recordings / f"{take.key}.wav").exists()]
    if not recorded:
        raise SystemExit(f"No recordings in {recordings}; run 'record' first.")
    gap = _frames_for(arguments.gap_ms)
    tail = _frames_for(arguments.tail_ms)
    # A recognizer whose audio begins in the middle of speech can miss a short
    # command entirely; silence before the cut gives it a start to hear.
    silence = bytes(round(arguments.silence_ms / 1000 / _FRAME_SECONDS) * _FRAME_BYTES)
    wake_word = settings.wake_word
    label = arguments.label or (
        f"{wake_word.wake_word}-{wake_word.sensitivity}-{arguments.language}"
        f"-gap{arguments.gap_ms}-tail{arguments.tail_ms}"
        f"-silence{arguments.silence_ms}"
    )
    scorer = _WakeWordScorer(wake_word)
    recordings_pcm = {
        take.key: _read_wav(recordings / f"{take.key}.wav") for take in recorded
    }
    analyses = {
        take.key: _analyze(recordings_pcm[take.key], scorer) for take in recorded
    }
    limit = asyncio.Semaphore(arguments.parallel)
    turn_detection = TurnDetection(eot_threshold=settings.turn_taking.end_confidence)

    async with Transcriber(
        model=settings.deepgram.stt_model,
        language=settings.deepgram.stt_languages,
        turn_detection=turn_detection,
    ) as transcriber:

        async def transcribe(pcm: bytes) -> tuple[str, ...]:
            async with limit:
                return await _transcribe(transcriber, pcm)

        async def evaluate(take: _Take) -> _Result:
            analysis = analyses[take.key]
            detection = analysis.detection
            heard: tuple[_Heard, ...] = ()
            if detection is not None:
                starts = _cut_starts(analysis, detection, scorer.sensitivity, gap, tail)
                pcm = recordings_pcm[take.key]
                # Cuts that start on the same frame send the same audio.
                distinct = sorted(set(starts.values()))
                transcripts = await asyncio.gather(
                    *(
                        transcribe(silence + pcm[start * _FRAME_BYTES :])
                        for start in distinct
                    )
                )
                turns_by_start = dict(zip(distinct, transcripts, strict=True))
                heard = tuple(
                    _Heard(
                        cut=cut,
                        start_frame=start - detection,
                        turns=turns_by_start[start],
                        outcome=_outcome(take.command, turns_by_start[start]),
                    )
                    for cut, start in starts.items()
                )
            timing = _pause_timing(take, analysis, gap)
            return _Result(
                key=take.key,
                style=take.style,
                command=take.command.text,
                score=None if detection is None else analysis.scores[detection],
                detection_lag_ms=None if timing is None else _ms(timing[0]),
                command_after_detection_ms=None if timing is None else _ms(timing[1]),
                heard=heard,
            )

        with _console.status(f"Replaying {len(recorded)} takes ..."):
            results = await asyncio.gather(*map(evaluate, recorded))

    _print_results(label, results)
    result_path = directory / "results" / f"{label}.json"
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(
        json.dumps(
            [asdict(result) for result in results], ensure_ascii=False, indent=2
        ),
        encoding="utf-8",
    )
    _console.print(f"\nSaved to {result_path}")


async def _transcribe(transcriber: Transcriber, pcm: bytes) -> tuple[str, ...]:
    playback = _Playback(pcm)
    live_audio = LiveAudio(playback.chunks(), sample_rate=_SAMPLE_RATE)
    async with transcriber.listen(live_audio) as stream:
        return tuple(
            [
                event.transcript.strip()
                async for event in stream
                if isinstance(event, events.TurnEnd)
            ]
        )


class _Playback:
    """A recording sent as fast as a microphone would capture it."""

    def __init__(self, pcm: bytes) -> None:
        silence_samples = int(_TRAILING_SILENCE_SECONDS * _SAMPLE_RATE)
        self._audio = pcm + bytes(silence_samples * _BYTES_PER_SAMPLE)

    async def chunks(self) -> AsyncIterator[bytes]:
        started = time.perf_counter()
        for index, offset in enumerate(
            range(0, len(self._audio), _FRAME_BYTES), start=1
        ):
            # A microphone hands over a chunk once its last sample is captured.
            await asyncio.sleep(
                index * _FRAME_SECONDS - (time.perf_counter() - started)
            )
            yield self._audio[offset : offset + _FRAME_BYTES]


def _outcome(command: _Command, turns: Sequence[str]) -> _Outcome:
    """Judge the transcript Cara would act on: the first turn's."""
    heard = _words(turns[0]) if turns else []
    if not heard:
        return _Outcome.NOTHING
    candidates = [_words(text) for text in (command.text, *command.alternatives)]
    if heard in candidates:
        return _Outcome.CLEAN
    if len(turns) > 1:
        return _Outcome.ENDED_EARLY
    reference = min(candidates, key=lambda words: _word_errors(words, heard))
    first = reference[0]
    if heard[0] == first:
        return _Outcome.MISHEARD
    if first in heard[1:3]:
        return _Outcome.WAKE_WORD
    return _Outcome.CUT


def _words(text: str) -> list[str]:
    text = text.lower().replace("ß", "ss")
    return re.sub(r"[^\w]+|_", " ", text).split()


def _word_errors(reference: Sequence[str], hypothesis: Sequence[str]) -> int:
    """Count the substitutions, insertions and deletions between two sentences."""
    previous = list(range(len(hypothesis) + 1))
    for row, expected in enumerate(reference, start=1):
        current = [row]
        for column, heard in enumerate(hypothesis, start=1):
            current.append(
                min(
                    previous[column] + 1,
                    current[column - 1] + 1,
                    previous[column - 1] + (expected != heard),
                )
            )
        previous = current
    return previous[-1]


def _print_results(label: str, results: Sequence[_Result]) -> None:
    table = Table(title=label, show_lines=True)
    table.add_column("Take")
    table.add_column("Woke", justify="right")
    for cut in _Cut:
        table.add_column(cut.value, overflow="fold")
    for result in results:
        if result.score is None:
            table.add_row(result.key, "[red]asleep[/red]", *("" for _ in _Cut))
            continue
        woke = f"{result.score:.2f}"
        if result.detection_lag_ms is not None:
            woke += f"\n[dim]{result.detection_lag_ms:+d} ms[/dim]"
        table.add_row(result.key, woke, *(_cell(heard) for heard in result.heard))
    _console.print(table)
    _console.print(
        "[dim]Woke: the score at detection and, for pause takes, how long after "
        "the end of the wake word it came. Each cut shows the frame it starts on, "
        "counted from the detection frame.[/dim]"
    )

    summary = Table(title="By cut")
    summary.add_column("Cut")
    for style in _Style:
        summary.add_column(f"Start kept, {style}", justify="right")
    for outcome in (_Outcome.WAKE_WORD, _Outcome.CUT, _Outcome.ENDED_EARLY):
        summary.add_column(outcome.value.capitalize(), justify="right")
    for cut in _Cut:
        heard = [
            (result.style, entry)
            for result in results
            for entry in result.heard
            if entry.cut == cut
        ]
        kept_by_style = []
        for style in _Style:
            of_style = [entry for entry_style, entry in heard if entry_style == style]
            kept = sum(entry.outcome in _START_KEPT for entry in of_style)
            kept_by_style.append(f"{kept}/{len(of_style)}")
        counts = [
            str(sum(entry.outcome == outcome for _, entry in heard))
            for outcome in (_Outcome.WAKE_WORD, _Outcome.CUT, _Outcome.ENDED_EARLY)
        ]
        summary.add_row(cut.value, *kept_by_style, *counts)
    _console.print(summary)

    lags = [r.detection_lag_ms for r in results if r.detection_lag_ms is not None]
    room = [
        r.command_after_detection_ms
        for r in results
        if r.command_after_detection_ms is not None
    ]
    if lags:
        _console.print(
            f"\nPause takes: the detection came {min(lags):+d} to {max(lags):+d} ms"
            f" after the end of the wake word (median"
            f" {round(statistics.median(lags)):+d} ms), and the command began"
            f" {min(room):+d} to {max(room):+d} ms after the detection."
        )


def _cell(heard: _Heard) -> str:
    start = f"[dim]{heard.start_frame:+d}[/dim]"
    if heard.outcome in _START_KEPT:
        mark = (
            "[green]✓[/green]"
            if heard.outcome == _Outcome.CLEAN
            else "[yellow]✓[/yellow]"
        )
        return f"{mark} {start}"
    transcript = " | ".join(heard.turns) or "(nothing)"
    return f"[red]{heard.outcome}[/red] {start}\n[dim]{transcript}[/dim]"


def _frames_for(milliseconds: int) -> int:
    return max(1, round(milliseconds / 1000 / _FRAME_SECONDS))


def _ms(frames: int) -> int:
    return round(frames * _FRAME_SECONDS * 1000)


def _write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as recording:
        recording.setnchannels(1)
        recording.setsampwidth(_BYTES_PER_SAMPLE)
        recording.setframerate(_SAMPLE_RATE)
        recording.writeframes(pcm)


def _read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as recording:
        if (
            recording.getnchannels() != 1
            or recording.getsampwidth() != _BYTES_PER_SAMPLE
            or recording.getframerate() != _SAMPLE_RATE
        ):
            raise SystemExit(f"{path} must be mono PCM16 at {_SAMPLE_RATE} Hz")
        return recording.readframes(recording.getnframes())


if __name__ == "__main__":
    main()
