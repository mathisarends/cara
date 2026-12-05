import asyncio
import hashlib
import logging
import re
import wave
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from pathlib import Path

import numpy as np

from cara.audio import AudioFormat
from cara.speech import SpeechSynthesis, VoiceEffect

logger = logging.getLogger(__name__)

# Speech that ships with Cara, in one folder per voice named like voice_name.
RECORDINGS_DIR = Path(__file__).parent / "recordings"

_NON_WORD = re.compile(r"\W+")
# Enough of the text's hash to tell apart phrases that differ only in punctuation.
_HASH_LENGTH = 8
# Loudness is measured in windows this long; quieter ones count as silence.
_WINDOW_SECONDS = 0.01
# About -40 dBFS: well below speech, above the noise floor of synthesis.
_SILENCE_RMS = 330.0
# Kept around the speech, so neither its onset nor its fading end is cut.
_LEAD_SECONDS = 0.03
_TAIL_SECONDS = 0.12


def voice_name(tts_model: str, voice_effect: VoiceEffect | None) -> str:
    """Name what synthesized speech sounds like, for the folder of its clips."""
    if voice_effect is None:
        return tts_model
    return f"{tts_model}-{voice_effect}"


class ClipLibrary:
    """The speech of each phrase, synthesized once and kept on disk.

    A folder holds one WAV file per phrase, named after its text, and belongs
    to one voice: speech made by another voice or effect must go elsewhere.
    Speech found in a ``recorded`` folder, such as the recordings that ship
    with Cara, is used as it is; the rest is synthesized into ``store``.
    """

    def __init__(
        self, phrases: Sequence[str], store: Path, *, recorded: Sequence[Path] = ()
    ) -> None:
        self._phrases = phrases
        self._store = store
        self._recorded = recorded
        self._audio: dict[str, bytes] = {}

    def audio(self, phrase: str) -> bytes | None:
        """The speech of ``phrase``; None until it is ready."""
        return self._audio.get(phrase)

    async def render(self, synthesizer: SpeechSynthesis) -> None:
        """Load each phrase's speech from disk, synthesizing what is missing.

        Phrases become available one by one. One that fails is left out, so
        Cara synthesizes it with the answer instead.
        """
        audio_format = synthesizer.output_format
        folders = (*self._recorded, self._store)
        for phrase in self._phrases:
            name = _file_name(phrase)
            try:
                pcm = await asyncio.to_thread(_found_clip, folders, name, audio_format)
                if pcm is None:
                    pcm = await _synthesized(synthesizer, phrase)
                    path = self._store / name
                    await asyncio.to_thread(_write_clip, path, audio_format, pcm)
            except Exception:  # noqa: BLE001 -- any failure leaves just this clip out
                logger.warning("Could not prepare the clip %r", phrase, exc_info=True)
                continue
            self._audio[phrase] = pcm

    def remove_others(self) -> list[Path]:
        """Delete the clips in ``store`` that belong to none of the phrases."""
        kept = {_file_name(phrase) for phrase in self._phrases}
        removed = [path for path in self._store.glob("*.wav") if path.name not in kept]
        for path in removed:
            path.unlink()
        return removed


def _file_name(phrase: str) -> str:
    slug = _NON_WORD.sub("-", phrase.casefold()).strip("-")
    digest = hashlib.sha256(phrase.encode()).hexdigest()[:_HASH_LENGTH]
    return f"{slug}-{digest}.wav"


def _found_clip(
    folders: Sequence[Path], name: str, audio_format: AudioFormat
) -> bytes | None:
    """The PCM of the first usable clip called ``name`` in ``folders``."""
    for folder in folders:
        pcm = _read_clip(folder / name, audio_format)
        if pcm is not None:
            return pcm
    return None


def _read_clip(path: Path, audio_format: AudioFormat) -> bytes | None:
    """The clip's PCM, or None when it is missing or in another format."""
    if not path.is_file():
        return None
    with wave.open(str(path), "rb") as clip:
        if (
            clip.getframerate() != audio_format.sample_rate
            or clip.getnchannels() != audio_format.channels
            or clip.getsampwidth() != audio_format.sample_width
        ):
            return None
        return clip.readframes(clip.getnframes())


def _write_clip(path: Path, audio_format: AudioFormat, pcm: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written aside first, so a crash never leaves a cut-off clip behind.
    partial = path.with_suffix(".partial")
    with wave.open(str(partial), "wb") as clip:
        clip.setnchannels(audio_format.channels)
        clip.setsampwidth(audio_format.sample_width)
        clip.setframerate(audio_format.sample_rate)
        clip.writeframes(pcm)
    partial.replace(path)


async def _synthesized(synthesizer: SpeechSynthesis, phrase: str) -> bytes:
    pcm = bytearray()
    speech = synthesizer.synthesize(_only(phrase))
    async with aclosing(speech):
        async for chunk in speech:
            pcm.extend(chunk)
    spoken = _trimmed(bytes(pcm), synthesizer.output_format)
    if not spoken:
        raise ValueError("Synthesis returned no audible speech")
    return spoken


def _trimmed(pcm: bytes, audio_format: AudioFormat) -> bytes:
    """Mono PCM16 speech without the silence around it, keeping a short margin.

    Deepgram's Flux voices start a stream with up to two seconds of silence,
    which would hold the answer back for nothing.
    """
    frame_bytes = audio_format.channels * audio_format.sample_width
    samples = np.frombuffer(pcm[: len(pcm) - len(pcm) % frame_bytes], dtype=np.int16)
    window = max(1, round(audio_format.sample_rate * _WINDOW_SECONDS))
    windows = len(samples) // window
    if not windows:
        return b""
    framed = samples[: windows * window].astype(np.float64).reshape(windows, window)
    loudness = np.sqrt((framed**2).mean(axis=1))
    audible = np.flatnonzero(loudness > _SILENCE_RMS)
    if not audible.size:
        return b""
    lead = round(_LEAD_SECONDS / _WINDOW_SECONDS)
    tail = round(_TAIL_SECONDS / _WINDOW_SECONDS)
    first = max(0, audible[0] - lead) * window
    last = min(len(samples), (audible[-1] + 1 + tail) * window)
    return samples[first:last].tobytes()


async def _only(phrase: str) -> AsyncGenerator[str]:
    yield phrase
