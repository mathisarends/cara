"""Generate positive, adversarial and everyday-speech clips with Piper TTS."""

import json
import logging
import random
from collections import defaultdict
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import soundfile
import onnxruntime
from piper import PiperConfig, PiperVoice, SynthesisConfig
from piper.phonemize_espeak import ESPEAK_DATA_DIR
from scipy.signal import resample_poly
from tqdm import tqdm

from wake_word_training.config import SAMPLE_RATE, Recipe

logger = logging.getLogger(__name__)

CLIP_KINDS = ("positive", "adversarial", "sentences")
_JOBS_PER_TASK = 200


@dataclass(frozen=True, slots=True)
class _Job:
    voice: str
    speaker_id: int | None
    text: str
    length_scale: float
    noise_scale: float
    noise_w_scale: float
    destination: Path
    max_seconds: float | None


def synthesize_all(recipe: Recipe, workers: int, seed: int = 0) -> None:
    rng = random.Random(seed)
    voice_dir = recipe.workspace.voices
    speaker_counts = {voice.name: speaker_count(voice_dir, voice.name) for voice in recipe.voices}
    phrases_by_kind = {
        "positive": recipe.positive,
        "adversarial": recipe.adversarial,
        "sentences": recipe.sentences,
    }
    counts = {
        "positive": recipe.clips.positive,
        "adversarial": recipe.clips.adversarial,
        "sentences": recipe.clips.sentences,
    }
    jobs: list[_Job] = []
    for kind in CLIP_KINDS:
        phrases = phrases_by_kind[kind]
        voices = [
            voice for voice in recipe.voices if voice.family in phrases and kind in voice.kinds
        ]
        weights = [voice.weight for voice in voices]
        total = counts[kind]
        test_count = int(total * recipe.clips.test_fraction)
        for index in range(total):
            split = "test" if index < test_count else "train"
            destination = recipe.workspace.clips / kind / split / f"{index:06d}.wav"
            if destination.exists():
                continue
            voice = rng.choices(voices, weights)[0]
            speakers = speaker_counts[voice.name]
            jobs.append(
                _Job(
                    voice=voice.name,
                    speaker_id=rng.randrange(speakers) if speakers > 1 else None,
                    text=rng.choice(phrases[voice.family]),
                    length_scale=rng.uniform(0.75, 1.35),
                    noise_scale=rng.uniform(0.4, 0.9),
                    noise_w_scale=rng.uniform(0.5, 1.1),
                    destination=destination,
                    max_seconds=recipe.clips.max_positive_seconds if kind == "positive" else None,
                )
            )
    if not jobs:
        logger.info("All clips already exist")
        return
    logger.info("Synthesizing %d clips with %d workers", len(jobs), workers)
    tasks = _group_by_voice(jobs, rng)
    with Pool(workers, initializer=_init_worker, initargs=(voice_dir,)) as pool:
        with tqdm(total=len(jobs), desc="synthesize") as bar:
            for done in pool.imap_unordered(_run_task, tasks):
                bar.update(done)


def speaker_count(voice_dir: Path, name: str) -> int:
    config = json.loads((voice_dir / f"{name}.onnx.json").read_text(encoding="utf-8"))
    return int(config.get("num_speakers", 1))


def _group_by_voice(jobs: list[_Job], rng: random.Random) -> list[list[_Job]]:
    by_voice: dict[str, list[_Job]] = defaultdict(list)
    for job in jobs:
        by_voice[job.voice].append(job)
    tasks = [
        voice_jobs[start : start + _JOBS_PER_TASK]
        for voice_jobs in by_voice.values()
        for start in range(0, len(voice_jobs), _JOBS_PER_TASK)
    ]
    rng.shuffle(tasks)
    return tasks


_voice_dir: Path
_voices: dict[str, PiperVoice] = {}


def _init_worker(voice_dir: Path) -> None:
    global _voice_dir
    _voice_dir = voice_dir


_MAX_ATTEMPTS = 5


def _run_task(jobs: list[_Job]) -> int:
    for job in jobs:
        voice = _voices.get(job.voice)
        if voice is None:
            _voices.clear()  # keep memory bounded: one voice per worker
            voice = load_voice(_voice_dir / f"{job.voice}.onnx")
            _voices[job.voice] = voice
        rng = random.Random(str(job.destination))
        config = SynthesisConfig(
            speaker_id=job.speaker_id,
            length_scale=job.length_scale,
            noise_scale=job.noise_scale,
            noise_w_scale=job.noise_w_scale,
        )
        for _ in range(_MAX_ATTEMPTS):
            audio = synthesize_clip(voice, job.text, config)
            if audio is not None and (
                job.max_seconds is None or audio.size <= job.max_seconds * SAMPLE_RATE
            ):
                break
            # A glitch (babbling, long pauses): retry with calmer settings.
            config = SynthesisConfig(
                speaker_id=job.speaker_id,
                length_scale=rng.uniform(0.8, 1.1),
                noise_scale=rng.uniform(0.3, 0.6),
                noise_w_scale=rng.uniform(0.4, 0.8),
            )
        else:
            continue
        job.destination.parent.mkdir(parents=True, exist_ok=True)
        partial = job.destination.with_suffix(".part")
        soundfile.write(partial, audio, SAMPLE_RATE, subtype="PCM_16", format="WAV")
        partial.replace(job.destination)
        manifest = {
            "voice": job.voice,
            "speaker_id": job.speaker_id,
            "text": job.text,
            "seconds": round(audio.size / SAMPLE_RATE, 3),
        }
        job.destination.with_suffix(".json").write_text(json.dumps(manifest), encoding="utf-8")
    return len(jobs)


def synthesize_clip(voice: PiperVoice, text: str, config: SynthesisConfig) -> np.ndarray | None:
    chunks = [chunk.audio_float_array for chunk in voice.synthesize(text, config)]
    if not chunks:
        return None
    audio = _to_model_rate(np.concatenate(chunks), voice.config.sample_rate)
    return _trim_silence(audio)


def load_voice(model_path: Path) -> PiperVoice:
    """Load a voice with a small thread budget so parallel workers don't contend."""
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    config = json.loads(model_path.with_suffix(".onnx.json").read_text(encoding="utf-8"))
    return PiperVoice(
        config=PiperConfig.from_dict(config),
        session=onnxruntime.InferenceSession(
            str(model_path), sess_options=options, providers=["CPUExecutionProvider"]
        ),
        espeak_data_dir=ESPEAK_DATA_DIR,
        download_dir=model_path.parent,
    )


def _to_model_rate(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    if sample_rate == SAMPLE_RATE:
        return audio
    divisor = np.gcd(sample_rate, SAMPLE_RATE)
    return resample_poly(audio, SAMPLE_RATE // divisor, sample_rate // divisor).astype(np.float32)


def _trim_silence(audio: np.ndarray, threshold: float = 0.02, margin: int = 1600) -> np.ndarray:
    loud = np.flatnonzero(np.abs(audio) > threshold * np.max(np.abs(audio)))
    if loud.size == 0:
        return audio
    start = max(0, loud[0] - margin)
    end = min(audio.size, loud[-1] + margin)
    return audio[start:end]
