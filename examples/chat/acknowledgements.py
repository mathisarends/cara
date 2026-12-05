"""Score Cara's spoken acknowledgements against utterances with a known right answer.

Run it after changing an acknowledgement prompt, with the style and model that
``acknowledgements`` sets in ``~/.cara/cara.yml``:

    uv run --env-file .env python examples/chat/acknowledgements.py --samples 3

``--style clips`` scores the clips style instead of the configured one.

Requests that need a tool should get a short sentence; greetings, small talk,
general knowledge and bare replies should get none. A phrased acknowledgement
that asks a question, or writes digits for numbers the user said in words,
also counts as wrong.
"""

import argparse
import asyncio
import re
import statistics
import tempfile
import time
from pathlib import Path

from harnessed import Plugin
from harnessed.kernel import Scope

from cara.extensions.acknowledgement_clips import (
    AcknowledgementClips,
    packaged_phrases,
)
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.llms import SwitchableModel
from cara.settings import AcknowledgementStyle, CaraSettings, load_settings
from cara.voice import ACKNOWLEDGE, Acknowledge

ACKNOWLEDGED = (
    "Mach das Licht im Flur aus.",
    "Stell die Musik leiser.",
    "Spiel was Ruhiges.",
    "Mach Musik von Radiohead an.",
    "Dimm das Licht im Schlafzimmer.",
    "Merk dir, dass ich vegetarisch esse.",
    "Welche Lampen sind gerade an?",
    "Wie wird das Wetter heute?",
    "Wie wird das Wetter morgen?",
    "Was läuft gerade auf dem Sonos?",
    "Wie spät ist es gerade in Tokio?",
    "Was hab ich gestern Abend gehört?",
    "Erinner mich in 20 Minuten an die Wäsche.",
    "Lösch die Erinnerung mit der Wäsche.",
    "Weck mich morgen um sieben.",
    "Stell mir einen Wecker für morgen um vier Uhr zwanzig.",
)
SILENT = (
    "Guten Morgen, Cara.",
    "Gute Nacht, Cara.",
    "Danke dir.",
    "Bis später!",
    "Okay.",
    "Wie geht's dir?",
    "Erzähl mir einen kurzen Witz.",
    "Was ist die Hauptstadt von Frankreich?",
    "Was ist ein Schwarzes Loch?",
    "Freiburg.",
    "Hamburg.",
    "Ja, gerne.",
    "Nein, lass mal.",
    "Und das andere?",
)


async def main(samples: int, style: AcknowledgementStyle | None) -> None:
    settings = load_settings(Path.home() / ".cara" / "cara.yml")
    if settings.acknowledgements is None:
        raise SystemExit("cara.yml turns acknowledgements off.")
    name = settings.acknowledgements.model
    style = style or settings.acknowledgements.style_for(settings.language)
    # Nothing synthesizes speech here, so the clips stay text and nothing is saved.
    with tempfile.TemporaryDirectory() as clips_dir:
        acknowledgements = _acknowledgements(settings, style, Path(clips_dir))
        results = await _score(acknowledgements, samples)
    _report(results, f"{name} · {style}")


def _acknowledgements(
    settings: CaraSettings, style: AcknowledgementStyle, clips_dir: Path
) -> Plugin:
    switchable_model = SwitchableModel(settings.llms.models, settings.llms.default)
    acknowledgements = settings.acknowledgements
    if acknowledgements is None:
        raise SystemExit("cara.yml turns acknowledgements off.")
    acknowledgement_model = switchable_model.model_for(acknowledgements.model)
    if style == "phrased":
        return SpokenAcknowledgements(acknowledgement_model, language=settings.language)
    phrases = acknowledgements.phrases or packaged_phrases(settings.language)
    if phrases is None:
        raise SystemExit("No acknowledgement phrases for the reply language.")
    return AcknowledgementClips(
        acknowledgement_model, phrases, clips_dir, voice="text-only"
    )


async def _score(
    acknowledgements: Plugin, samples: int
) -> list[tuple[str, str | None, float]]:
    async with Scope() as scope:
        await scope.install([acknowledgements], strict=True)
        acknowledge = scope.get(ACKNOWLEDGE)
        # A few at a time, so the provider does not throttle the run.
        gate = asyncio.Semaphore(8)
        utterances = [*ACKNOWLEDGED, *SILENT]
        runs = [
            _timed(acknowledge, utterance, gate)
            for utterance in utterances
            for _ in range(samples)
        ]
        return await asyncio.gather(*runs)


def _report(results: list[tuple[str, str | None, float]], configuration: str) -> None:
    utterances = [*ACKNOWLEDGED, *SILENT]
    correct = 0
    by_utterance: dict[str, list[str | None]] = {}
    for utterance, sentence, _ in results:
        by_utterance.setdefault(utterance, []).append(sentence)
        expected = utterance in ACKNOWLEDGED
        correct += (sentence is not None) == expected and not _flawed(
            utterance, sentence
        )
    for utterance in utterances:
        label = "ack " if utterance in ACKNOWLEDGED else "skip"
        sentences = " | ".join(s or "-" for s in by_utterance[utterance])
        print(f"{label} {utterance:<44} {sentences}")
    seconds = [elapsed for *_, elapsed in results]
    median = statistics.median(seconds)
    slowest = max(seconds)
    print(
        f"\n{correct}/{len(results)} right · median {median:.2f} s · "
        f"slowest {slowest:.2f} s · {configuration}"
    )


def _flawed(utterance: str, sentence: str | None) -> bool:
    if sentence is None:
        return False
    asks = sentence.endswith("?")
    digits = _DIGIT.search(sentence) is not None and _DIGIT.search(utterance) is None
    return asks or digits


_DIGIT = re.compile(r"\d")


async def _timed(
    acknowledge: Acknowledge, utterance: str, gate: asyncio.Semaphore
) -> tuple[str, str | None, float]:
    async with gate:
        started = time.monotonic()
        sentence = await acknowledge(utterance)
        return utterance, sentence, time.monotonic() - started


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--style", choices=["phrased", "clips"], default=None)
    arguments = parser.parse_args()
    asyncio.run(main(arguments.samples, arguments.style))
