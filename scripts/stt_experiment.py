"""Measure how well Cara's speech recognition understands spoken German.

Record the test sentences once, then replay the recordings through the
recognizer as often as needed, so that models and settings are compared on
the same audio:

    uv run --env-file .env python scripts/stt_experiment.py record
    uv run --env-file .env python scripts/stt_experiment.py evaluate

``evaluate --transcribe-turns gpt-transcribe`` writes each turn down again with
that OpenAI model, as ``openai_transcription`` in cara.yml does.

Recordings and results live in ~/.cara/experiments/stt-de unless --dir names
another directory.
"""

import argparse
import asyncio
import json
import re
import time
import wave
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, aclosing
from dataclasses import asdict, dataclass
from pathlib import Path

from pysilero_vad import SileroVoiceActivityDetector
from rich.console import Console
from rich.table import Table
from vocalbin import StreamingSpeechToText, events
from vocalbin.deepgram import Client
from vocalbin.openai import Client as OpenAIClient

from cara.audio import AudioFormat
from cara.extensions.local_audio import LocalMicrophone
from cara.extensions.openai_transcription import OpenAITurnTranscriber
from cara.settings import load_settings
from cara.speech import FinalTranscript, LikelyTranscript, TurnRecognition

_SAMPLE_RATE = 16_000
_BYTES_PER_SAMPLE = 2
# Cara's microphone delivers 80 ms of audio at a time.
_CHUNK_SAMPLES = 1_280
_CHUNK_SECONDS = _CHUNK_SAMPLES / _SAMPLE_RATE
# Silence sent after each recording, so the recognizer can end the turn.
_TRAILING_SILENCE_SECONDS = 4.0
_SPEECH_PROBABILITY = 0.5
# Consecutive windows of 32 ms that must carry speech for it to count.
_SPEECH_WINDOWS = 3
# Audio kept from before the key press that starts a take, and after the one
# that ends it.
_LEAD_IN_CHUNKS = 8
_LEAD_OUT_SECONDS = 0.5
# Speech this close to either end of a take was probably cut off.
_EDGE_SECONDS = 0.15
_FILLERS = frozenset({"äh", "ähm", "öhm", "hm", "hmm", "mhm"})

_console = Console()


@dataclass(frozen=True, slots=True)
class _Sentence:
    key: str
    category: str
    text: str
    # Other spellings that count as correct, such as digits for number words.
    alternatives: tuple[str, ...] = ()
    # How to say it, shown to the speaker while recording.
    hint: str = ""


_SENTENCES = (
    # Everyday commands: the baseline.
    _Sentence("cmd-1", "command", "Mach bitte das Licht im Arbeitszimmer an."),
    _Sentence("cmd-2", "command", "Wie wird das Wetter morgen in Hamburg?"),
    _Sentence(
        "cmd-3",
        "command",
        "Stell die Lautstärke auf dreißig Prozent.",
        ("Stell die Lautstärke auf 30 Prozent.",),
    ),
    # Numbers, times and dates.
    _Sentence(
        "num-1",
        "numbers",
        "Stell einen Wecker auf Viertel vor sieben.",
        ("Stell einen Wecker auf Viertel vor 7.", "Stell einen Wecker auf 6:45."),
    ),
    _Sentence(
        "num-2",
        "numbers",
        "Erinnere mich am dreiundzwanzigsten Dezember um halb neun an den Zahnarzttermin.",
        (
            "Erinnere mich am 23. Dezember um halb neun an den Zahnarzttermin.",
            "Erinnere mich am 23. Dezember um halb 9 an den Zahnarzttermin.",
        ),
    ),
    _Sentence(
        "num-3",
        "numbers",
        "Stell einen Timer auf zwölfeinhalb Minuten.",
        (
            "Stell einen Timer auf 12,5 Minuten.",
            "Stell einen Timer auf 12 1/2 Minuten.",
        ),
    ),
    _Sentence(
        "num-4",
        "numbers",
        "Was sind siebzehn Prozent von zweitausendvierhundertfünfzig Euro?",
        ("Was sind 17 Prozent von 2450 Euro?",),
    ),
    # Umlauts, long compounds and hard consonant clusters.
    _Sentence(
        "lex-1",
        "vocabulary",
        "Die Geschwindigkeitsbegrenzung auf der Autobahnbrücke wurde aufgehoben.",
    ),
    _Sentence(
        "lex-2",
        "vocabulary",
        "Ich hätte gern Rührei mit Röstzwiebeln und süßem Senf.",
    ),
    _Sentence(
        "lex-3",
        "vocabulary",
        "Das Bundesverfassungsgericht prüft die Grundsteuerreform.",
    ),
    _Sentence(
        "lex-4",
        "vocabulary",
        "Zwischen zwei Zwetschgenzweigen zwitschern zwei Schwalben.",
        ("Zwischen 2 Zwetschgenzweigen zwitschern 2 Schwalben.",),
    ),
    # English words, names and technical terms inside German sentences.
    _Sentence("mix-1", "mixed", "Spiel Bohemian Rhapsody von Queen auf Spotify."),
    _Sentence(
        "mix-2",
        "mixed",
        "Mach einen Pull Request für den Feature Branch und deploy das auf Staging.",
        (
            "Mach einen Pull Request für den Feature Branch und deploye das auf Staging.",
        ),
    ),
    _Sentence(
        "mix-3",
        "mixed",
        "Schalte die Sonos Era im Büro auf den Deep Focus Mix.",
    ),
    _Sentence(
        "mix-4",
        "mixed",
        "Frag Codex, ob der Refactoring Commit die Tests gebrochen hat.",
    ),
    _Sentence(
        "mix-5",
        "mixed",
        "Wie komme ich von Garmisch-Partenkirchen nach Castrop-Rauxel?",
    ),
    _Sentence(
        "mix-6",
        "mixed",
        "Spiel was von Herbert Grönemeyer oder AnnenMayKantereit.",
        ("Spiel was von Herbert Grönemeyer oder Annen May Kantereit.",),
    ),
    # Words that sound alike and only the context tells apart.
    _Sentence("amb-1", "homophones", "Seid ihr seit gestern wieder zu Hause?"),
    _Sentence("amb-2", "homophones", "Ich glaube, dass das das Problem ist."),
    _Sentence(
        "amb-3",
        "homophones",
        "Bei der Wahl ging es um mehr Schutz für den Wal im Meer.",
    ),
    # Colloquial speech.
    _Sentence(
        "col-1",
        "colloquial",
        "Kannste mal gucken, ob's morgen regnet?",
        (
            "Kannst du mal gucken, ob es morgen regnet?",
            "Kannste mal gucken, ob es morgen regnet?",
        ),
        hint="Schnell und beiläufig, so wie du wirklich redest.",
    ),
    _Sentence(
        "col-2",
        "colloquial",
        "Nee, lass mal, hab ich schon erledigt.",
        (
            "Ne, lass mal, hab ich schon erledigt.",
            "Nee, lass mal, habe ich schon erledigt.",
        ),
    ),
    _Sentence(
        "col-3",
        "colloquial",
        "Sag mal, haste 'ne Ahnung, wie spät's is?",
        (
            "Sag mal, hast du eine Ahnung, wie spät es ist?",
            "Sag mal, hast du ne Ahnung, wie spät es ist?",
            "Sag mal, haste ne Ahnung, wie spät es ist?",
        ),
        hint="Verschliffen sprechen, nicht überdeutlich.",
    ),
    # Very short utterances.
    _Sentence("short-1", "short", "Ja."),
    _Sentence("short-2", "short", "Nein, danke."),
    _Sentence("short-3", "short", "Stopp.", ("Stop.",)),
    _Sentence("short-4", "short", "Lauter."),
    # Pauses and corrections: the recognizer must wait for the whole sentence.
    _Sentence(
        "turn-1",
        "turn-taking",
        "Erinnere mich morgen daran, … den Müll rauszubringen.",
        hint="Bei „…“ zwei Sekunden Pause, als würdest du nachdenken.",
    ),
    _Sentence(
        "turn-2",
        "turn-taking",
        "Stell den Timer auf zehn, nein, auf zwölf Minuten.",
        ("Stell den Timer auf 10, nein, auf 12 Minuten.",),
        hint="Die Korrektur natürlich sprechen, mit kurzem Stocken vor „nein“.",
    ),
    _Sentence(
        "turn-3",
        "turn-taking",
        "Ich brauche, ähm, eine Playlist zum … Konzentrieren.",
        hint="Mit „ähm“ und einer Sekunde Pause vor dem letzten Wort.",
    ),
    _Sentence(
        "turn-4",
        "turn-taking",
        "Mach das Licht an und … stell die Heizung auf einundzwanzig Grad.",
        ("Mach das Licht an und stell die Heizung auf 21 Grad.",),
        hint="Nach „und“ anderthalb Sekunden Pause.",
    ),
    _Sentence(
        "turn-5",
        "turn-taking",
        "Kannst du mir bitte für morgen früh eine Erinnerung einrichten, dass ich"
        " vor dem Meeting um zehn noch die Präsentation durchgehe und danach den"
        " Bericht an das Team schicke?",
        (
            "Kannst du mir bitte für morgen früh eine Erinnerung einrichten, dass ich"
            " vor dem Meeting um 10 noch die Präsentation durchgehe und danach den"
            " Bericht an das Team schicke?",
        ),
        hint="Normales Tempo, in der Mitte einmal Luft holen.",
    ),
    # The same sentences under harder conditions.
    _Sentence(
        "cond-1",
        "conditions",
        "Mach bitte das Licht im Arbeitszimmer an.",
        hint="Leise, fast geflüstert.",
    ),
    _Sentence(
        "cond-2",
        "conditions",
        "Wie wird das Wetter morgen in Hamburg?",
        hint="Aus etwa drei Metern Entfernung, vom Mikrofon abgewandt.",
    ),
    _Sentence(
        "cond-3",
        "conditions",
        "Mach einen Pull Request für den Feature Branch und deploy das auf Staging.",
        (
            "Mach einen Pull Request für den Feature Branch und deploye das auf Staging.",
        ),
        hint="So schnell du kannst.",
    ),
)


@dataclass(frozen=True, slots=True)
class _Result:
    key: str
    category: str
    reference: str
    transcript: str
    word_errors: int
    reference_words: int
    # Turns the recognizer ended; more than one means it cut the sentence apart.
    turns: int
    # Seconds between the last spoken sound and the end of the last turn.
    end_delay_seconds: float | None
    # Seconds between the first spoken sound and the first recognized words.
    first_words_delay_seconds: float | None
    languages: tuple[str, ...]

    @property
    def word_error_rate(self) -> float:
        return self.word_errors / self.reference_words


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Measure how well Cara's speech recognition understands German."
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path.home() / ".cara" / "experiments" / "stt-de",
        help="where recordings and results are kept",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser("record", help="record the test sentences")
    record.add_argument("keys", nargs="*", help="sentences to record, e.g. turn-1")
    record.add_argument(
        "--redo", action="store_true", help="record again what is already recorded"
    )
    record.add_argument(
        "--device", type=int, help="PortAudio input index; default: Cara's microphone"
    )

    evaluate = commands.add_parser("evaluate", help="replay the recordings")
    evaluate.add_argument("keys", nargs="*", help="sentences to evaluate")
    evaluate.add_argument("--label", help="name of the result file")
    evaluate.add_argument("--model", default="flux-general-multi")
    evaluate.add_argument(
        "--language", default="de", help="language hint; 'none' detects freely"
    )
    evaluate.add_argument(
        "--end-confidence", type=float, help="default: turn_taking in cara.yml"
    )
    evaluate.add_argument(
        "--transcribe-turns",
        metavar="MODEL",
        help="write each turn down again with this OpenAI model, e.g. gpt-transcribe",
    )
    evaluate.add_argument("--parallel", type=int, default=4)

    arguments = parser.parse_args()
    sentences = _selected(arguments.keys)
    match arguments.command:
        case "record":
            asyncio.run(
                _record(arguments.dir, sentences, arguments.redo, arguments.device)
            )
        case "evaluate":
            asyncio.run(_evaluate(arguments.dir, sentences, arguments))


def _selected(keys: Sequence[str]) -> tuple[_Sentence, ...]:
    if not keys:
        return _SENTENCES
    known = {sentence.key for sentence in _SENTENCES}
    if unknown := [key for key in keys if key not in known]:
        raise SystemExit(f"Unknown sentences: {', '.join(unknown)}")
    return tuple(sentence for sentence in _SENTENCES if sentence.key in keys)


async def _record(
    directory: Path,
    sentences: Sequence[_Sentence],
    redo: bool,
    device_index: int | None,
) -> None:
    recordings = directory / "recordings"
    recordings.mkdir(parents=True, exist_ok=True)
    if device_index is None:
        device_index = _cara_microphone()
    _console.print(
        f"Recording from PortAudio input {device_index} into {recordings}.\n"
        "Read each sentence the way you would say it to Cara.\n"
    )
    microphone = LocalMicrophone(device_index, sample_rate=_SAMPLE_RATE)
    await microphone.start()
    recorder = _Recorder(microphone)
    capturing = asyncio.create_task(recorder.capture())
    try:
        for number, sentence in enumerate(sentences, start=1):
            path = recordings / f"{sentence.key}.wav"
            if path.exists() and not redo:
                continue
            _console.rule(f"{number}/{len(sentences)}  {sentence.key}")
            _console.print(f"\n  [bold]{sentence.text}[/bold]")
            if sentence.hint:
                _console.print(f"  [yellow]{sentence.hint}[/yellow]")
            pcm = await _record_take(recorder)
            _write_wav(path, pcm)
    finally:
        recorder.stop()
        await capturing
        await microphone.stop()
    _console.print("\nAll sentences are recorded.")


def _cara_microphone() -> int | None:
    settings = load_settings(Path.home() / ".cara" / "cara.yml")
    for source in settings.audio.inputs.values():
        if source != "node":
            return source
    return None


class _Recorder:
    """Keeps the microphone open and cuts each take out of what it hears.

    A microphone that opens for every take loses the first words, so the
    capture runs for the whole session, as it does while Cara listens.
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


async def _record_take(recorder: _Recorder) -> bytes:
    """Record one sentence, again until it holds the whole sentence."""
    while True:
        await _ask("\nEnter, then speak.")
        # Speech that begins with the key press is already captured.
        start = recorder.position() - _LEAD_IN_CHUNKS
        await _ask("[red]● recording[/red] - Enter when you are done.")
        await asyncio.sleep(_LEAD_OUT_SECONDS)
        pcm = recorder.take(start, recorder.position())
        problem = _take_problem(pcm)
        if problem is None:
            answer = await _ask("[green]Complete.[/green] Enter keeps it, r repeats.")
            if answer.strip().lower() != "r":
                return pcm
        else:
            answer = await _ask(
                f"[red]{problem}[/red] Enter repeats, k keeps it anyway."
            )
            if answer.strip().lower() == "k":
                return pcm


def _take_problem(pcm: bytes) -> str | None:
    """Say why a take does not hold a whole sentence, or None if it does."""
    speech = _speech_bounds(pcm)
    if speech is None:
        return "No speech heard."
    duration = len(pcm) / (_SAMPLE_RATE * _BYTES_PER_SAMPLE)
    if speech[0] < _EDGE_SECONDS:
        return "You were already speaking when the recording began."
    if duration - speech[1] < _EDGE_SECONDS:
        return "You were still speaking when the recording ended."
    return None


async def _ask(prompt: str) -> str:
    return await asyncio.to_thread(_console.input, prompt + " ")


async def _evaluate(
    directory: Path, sentences: Sequence[_Sentence], arguments: argparse.Namespace
) -> None:
    recordings = directory / "recordings"
    recorded = [
        sentence
        for sentence in sentences
        if (recordings / f"{sentence.key}.wav").exists()
    ]
    if not recorded:
        raise SystemExit(f"No recordings in {recordings}; run 'record' first.")

    settings = load_settings(Path.home() / ".cara" / "cara.yml")
    end_confidence = arguments.end_confidence or settings.turn_taking.end_confidence
    language_hints = None if arguments.language == "none" else [arguments.language]
    transcription_model = arguments.transcribe_turns
    label = arguments.label or (
        f"{arguments.model}-{arguments.language}-eot{end_confidence}"
        + (f"-{transcription_model}" if transcription_model else "")
    )
    limit = asyncio.Semaphore(arguments.parallel)

    async with AsyncExitStack() as clients:
        deepgram_client = await clients.enter_async_context(Client())
        # Like Cara, start the second transcription once the turn has likely ended.
        likely_end_threshold = (
            settings.turn_taking.likely_end_confidence if transcription_model else None
        )
        streaming_stt = deepgram_client.streaming_stt(
            model=arguments.model,
            sample_rate=_SAMPLE_RATE,
            language_hints=language_hints,
            eot_threshold=end_confidence,
            eager_eot_threshold=likely_end_threshold,
        )
        turn_recognition = None
        if transcription_model:
            openai_client = await clients.enter_async_context(OpenAIClient())
            speech_to_text = openai_client.stt(
                model=transcription_model,
                language=None if arguments.language == "none" else arguments.language,
            )
            turn_transcriber = OpenAITurnTranscriber(
                speech_to_text, settings.deepgram.stt_keyterms
            )
            turn_recognition = TurnRecognition(
                streaming_stt, AudioFormat(), turn_transcriber
            )

        async def evaluate(sentence: _Sentence) -> _Result:
            async with limit:
                pcm = _read_wav(recordings / f"{sentence.key}.wav")
                speech = _speech_bounds(pcm)
                playback = _Playback(pcm)
                if turn_recognition is None:
                    turn_events = await _streamed_turns(streaming_stt, playback)
                else:
                    turn_events = await _recognized_turn(turn_recognition, playback)
                return _result(sentence, speech, turn_events)

        with _console.status(f"Replaying {len(recorded)} recordings ..."):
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


async def _streamed_turns(
    streaming_stt: StreamingSpeechToText, playback: "_Playback"
) -> list[tuple[float, events.TurnEvent]]:
    async with streaming_stt.listen(playback.chunks()) as stream:
        return [
            (playback.position(), event)
            async for event in stream
            if isinstance(event, events.TurnEvent)
        ]


async def _recognized_turn(
    turn_recognition: TurnRecognition, playback: "_Playback"
) -> list[tuple[float, events.TurnEvent]]:
    """Follow one turn as Cara does, noting her transcripts as turn events."""
    turn_events: list[tuple[float, events.TurnEvent]] = []
    recognized = turn_recognition.recognize(playback.chunks())
    async with aclosing(recognized) as stream:
        async for event in stream:
            match event:
                case LikelyTranscript(text=text):
                    likely_end = events.TurnEagerEnd(transcript=text)
                    turn_events.append((playback.position(), likely_end))
                case FinalTranscript(text=text):
                    end = events.TurnEnd(transcript=text)
                    turn_events.append((playback.position(), end))
    return turn_events


class _Playback:
    """A recording sent as fast as a microphone would capture it."""

    def __init__(self, pcm: bytes) -> None:
        silence_samples = int(_TRAILING_SILENCE_SECONDS * _SAMPLE_RATE)
        self._audio = pcm + bytes(silence_samples * _BYTES_PER_SAMPLE)
        self._started: float | None = None

    def position(self) -> float:
        """Return how many seconds of the recording have played so far."""
        if self._started is None:
            return 0.0
        return time.perf_counter() - self._started

    async def chunks(self) -> AsyncIterator[bytes]:
        chunk_bytes = _CHUNK_SAMPLES * _BYTES_PER_SAMPLE
        self._started = time.perf_counter()
        for index, offset in enumerate(
            range(0, len(self._audio), chunk_bytes), start=1
        ):
            # A microphone hands over a chunk once its last sample is captured.
            await asyncio.sleep(index * _CHUNK_SECONDS - self.position())
            yield self._audio[offset : offset + chunk_bytes]


def _speech_bounds(pcm: bytes) -> tuple[float, float] | None:
    """Return when speech starts and ends in the recording, in seconds."""
    detector = SileroVoiceActivityDetector()
    window_bytes = detector.chunk_samples() * _BYTES_PER_SAMPLE
    window_seconds = detector.chunk_samples() / _SAMPLE_RATE
    spoken = [
        detector.process_chunk(pcm[offset : offset + window_bytes])
        >= _SPEECH_PROBABILITY
        for offset in range(0, len(pcm) - window_bytes + 1, window_bytes)
    ]
    # A key press or a click is over within a window or two; speech lasts.
    lasting: list[int] = []
    run: list[int] = []
    for index, is_speech in enumerate([*spoken, False]):
        if is_speech:
            run.append(index)
            continue
        if len(run) >= _SPEECH_WINDOWS:
            lasting.extend(run)
        run = []
    if not lasting:
        return None
    return lasting[0] * window_seconds, (lasting[-1] + 1) * window_seconds


def _result(
    sentence: _Sentence,
    speech: tuple[float, float] | None,
    turn_events: Sequence[tuple[float, events.TurnEvent]],
) -> _Result:
    ends = [
        (at, event) for at, event in turn_events if isinstance(event, events.TurnEnd)
    ]
    transcript = " ".join(event.transcript.strip() for _, event in ends).strip()
    word_errors, reference = min(
        (
            (_word_errors(_words(candidate), _words(transcript)), candidate)
            for candidate in (sentence.text, *sentence.alternatives)
        ),
        key=lambda scored: scored[0],
    )
    first_words_at = next(
        (at for at, event in turn_events if event.transcript.strip()), None
    )
    languages: list[str] = []
    for _, event in ends:
        # Only the multilingual Flux model reports the languages it heard.
        for language in event.model_dump().get("languages") or ():
            if language not in languages:
                languages.append(language)
    return _Result(
        key=sentence.key,
        category=sentence.category,
        reference=reference,
        transcript=transcript,
        word_errors=word_errors,
        reference_words=len(_words(reference)),
        turns=len(ends),
        end_delay_seconds=(
            round(ends[-1][0] - speech[1], 3) if ends and speech is not None else None
        ),
        first_words_delay_seconds=(
            round(first_words_at - speech[0], 3)
            if first_words_at is not None and speech is not None
            else None
        ),
        languages=tuple(languages),
    )


def _words(text: str) -> list[str]:
    """Reduce a sentence to the words that count as right or wrong."""
    text = text.lower().replace("%", " prozent ").replace("€", " euro ")
    text = text.replace("ß", "ss")
    # 2.450 and 2450 are the same number; 12,5 and 6:45 keep their separator.
    text = re.sub(r"(?<=\d)\.(?=\d{3}\b)", "", text)
    text = re.sub(r"(?<=\d)([,:])(?=\d)", r"<\1>", text)
    text = re.sub(r"[^\w<>,:]|_", " ", text)
    text = re.sub(r"(?<!<)[,:](?!>)", " ", text).replace("<", "").replace(">", "")
    return [word for word in text.split() if word not in _FILLERS]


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
    table.add_column("Sentence")
    table.add_column("Heard", overflow="fold")
    table.add_column("WER", justify="right")
    table.add_column("Turns", justify="right")
    table.add_column("End delay", justify="right")
    for result in results:
        correct = result.word_errors == 0
        heard = result.transcript or "[dim](nothing)[/dim]"
        if not correct:
            heard = f"[red]{heard}[/red]\n[dim]{result.reference}[/dim]"
        table.add_row(
            result.key,
            heard,
            "" if correct else f"{result.word_error_rate:.0%}",
            str(result.turns) if result.turns == 1 else f"[red]{result.turns}[/red]",
            _milliseconds(result.end_delay_seconds),
        )
    _console.print(table)

    summary = Table(title="By category")
    summary.add_column("Category")
    summary.add_column("Sentences", justify="right")
    summary.add_column("WER", justify="right")
    summary.add_column("All correct", justify="right")
    summary.add_column("One turn", justify="right")
    summary.add_column("Median end delay", justify="right")
    categories = dict.fromkeys(result.category for result in results)
    for category in (*categories, None):
        group = [
            result
            for result in results
            if category is None or result.category == category
        ]
        errors = sum(result.word_errors for result in group)
        words = sum(result.reference_words for result in group)
        delays = sorted(
            result.end_delay_seconds
            for result in group
            if result.end_delay_seconds is not None
        )
        summary.add_row(
            category or "[bold]all[/bold]",
            str(len(group)),
            f"{errors / words:.1%}",
            f"{sum(result.word_errors == 0 for result in group)}/{len(group)}",
            f"{sum(result.turns == 1 for result in group)}/{len(group)}",
            _milliseconds(delays[len(delays) // 2] if delays else None),
        )
    _console.print(summary)


def _milliseconds(seconds: float | None) -> str:
    return "" if seconds is None else f"{seconds * 1000:.0f} ms"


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
