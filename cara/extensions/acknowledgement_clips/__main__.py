"""Record the stock phrases that ship with Cara in one voice, into the repository.

    uv run --env-file .env python -m cara.extensions.acknowledgement_clips \\
        --tts-model flux-warren-en --voice-effect metallic --language en

Phrases already recorded in that voice are kept, unless ``--again`` records
them anew; recordings of phrases no longer listed are removed. Commit the
folder under ``recordings/`` that the run names.
"""

import argparse
import asyncio
import logging

from harnessed.kernel import Scope

from cara.extensions.deepgram import Deepgram
from cara.speech import SPEECH_SYNTHESIS, TextToSpeech, VoiceEffect

from .clips import RECORDINGS_DIR, ClipLibrary, voice_name
from .phrases import packaged_phrases


def _main() -> None:
    parser = argparse.ArgumentParser(
        description="Record Cara's stock acknowledgements in one voice."
    )
    parser.add_argument("--tts-model", required=True, help="The Deepgram voice.")
    parser.add_argument(
        "--voice-effect",
        choices=list(VoiceEffect),
        default=None,
        help="The effect laid over the voice, as voice_effect in cara.yml.",
    )
    parser.add_argument(
        "--language", required=True, help="The phrases' language, such as en."
    )
    parser.add_argument(
        "--again", action="store_true", help="Record every phrase anew."
    )
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    voice_effect = (
        None if arguments.voice_effect is None else VoiceEffect(arguments.voice_effect)
    )
    asyncio.run(
        _record(arguments.tts_model, voice_effect, arguments.language, arguments.again)
    )


async def _record(
    tts_model: str, voice_effect: VoiceEffect | None, language: str, again: bool
) -> None:
    phrases = packaged_phrases(language)
    if phrases is None:
        raise SystemExit(f"Cara has no stock phrases for {language!r}.")
    folder = RECORDINGS_DIR / voice_name(tts_model, voice_effect)
    if again:
        for path in folder.glob("*.wav"):
            path.unlink()
    all_phrases = phrases.all()
    clip_library = ClipLibrary(all_phrases, folder)
    deepgram = Deepgram(tts_model=tts_model)
    text_to_speech = TextToSpeech(voice_effect=voice_effect)
    async with Scope() as scope:
        await scope.install([deepgram, text_to_speech], strict=True)
        await clip_library.render(scope.get(SPEECH_SYNTHESIS))
    missing = [phrase for phrase in all_phrases if clip_library.audio(phrase) is None]
    for path in clip_library.remove_others():
        print(f"Removed {path.name}")
    print(f"{len(all_phrases) - len(missing)} phrases recorded in {folder}")
    if missing:
        raise SystemExit(f"Could not record: {', '.join(missing)}")


if __name__ == "__main__":
    _main()
