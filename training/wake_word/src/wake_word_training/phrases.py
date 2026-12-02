"""Per-phrase check: how often does each wake word / near miss fire when spoken cleanly?"""

import json
import random
import warnings
from pathlib import Path

import numpy as np
from openwakeword.model import Model
from piper import SynthesisConfig

from wake_word_training.config import SAMPLE_RATE, Recipe
from wake_word_training.synthesize import load_voice, speaker_count, synthesize_clip

_CHUNK = 1280


def check_phrases(recipe: Recipe, model_path: Path, threshold: float, takes: int, seed: int = 0) -> None:
    rng = random.Random(seed)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = Model(wakeword_model_paths=[str(model_path)])
    voice_dir = recipe.workspace.voices
    voices = {}
    results = []
    for kind, phrases_by_family in (("positive", recipe.positive), ("adversarial", recipe.adversarial)):
        for family, phrases in phrases_by_family.items():
            family_voices = [v for v in recipe.voices if v.family == family and kind in v.kinds]
            if not family_voices:
                continue
            for phrase in phrases:
                hits = 0
                for take in range(takes):
                    spec = family_voices[take % len(family_voices)]
                    voice = voices.get(spec.name)
                    if voice is None:
                        voice = voices[spec.name] = load_voice(voice_dir / f"{spec.name}.onnx")
                    speakers = speaker_count(voice_dir, spec.name)
                    config = SynthesisConfig(speaker_id=rng.randrange(speakers) if speakers > 1 else None)
                    audio = synthesize_clip(voice, phrase, config)
                    hits += audio is not None and _peak(model, model_path.stem, audio) >= threshold
                results.append({"kind": kind, "family": family, "phrase": phrase, "fires": hits / takes})
    for kind in ("positive", "adversarial"):
        print(f"\n{kind} (share of {takes} clean takes that fire at {threshold})")
        for row in sorted((r for r in results if r["kind"] == kind), key=lambda r: -r["fires"]):
            print(f"  {row['fires']:4.0%}  {row['family']}  {row['phrase']}")
    report = model_path.with_name("phrases.json")
    report.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")


def _peak(model: Model, name: str, audio: np.ndarray) -> float:
    padding = np.zeros(SAMPLE_RATE, dtype=np.float32)
    padded = np.concatenate([padding, audio, padding])
    pcm = np.clip(padded * 32767, -32768, 32767).astype(np.int16)
    model.reset()
    return max(
        float(model.predict(pcm[start : start + _CHUNK])[name])
        for start in range(0, pcm.size - _CHUNK, _CHUNK)
    )
