"""Try a trained model on the live microphone or on recorded files."""

import warnings
from pathlib import Path

import numpy as np
import sounddevice
from openwakeword.model import Model

from wake_word_training.augment import load_audio
from wake_word_training.config import SAMPLE_RATE

_CHUNK = 1280  # 80 ms, the frame size openWakeWord scores


def listen(model_path: Path, threshold: float, device: str | None) -> None:
    model = _load(model_path)
    name = model_path.stem
    print(f"Listening with {model_path.name} (threshold {threshold}). Ctrl+C to stop.")
    last_detection = 0.0
    frames = 0
    with sounddevice.InputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=_CHUNK,
        device=int(device) if device and device.isdigit() else device,
    ) as stream:
        try:
            while True:
                chunk, _ = stream.read(_CHUNK)
                frames += 1
                score = float(model.predict(chunk[:, 0])[name])
                now = frames * _CHUNK / SAMPLE_RATE
                if score >= threshold and now - last_detection > 1.5:
                    last_detection = now
                    print(f"\n*** DETECTED  score={score:.2f}  t={now:7.1f}s ***")
                elif score >= 0.1:
                    bar = "#" * int(score * 40)
                    print(f"  {score:.2f} {bar}")
        except KeyboardInterrupt:
            print()


def score_files(model_path: Path, paths: list[Path], threshold: float) -> None:
    model = _load(model_path)
    name = model_path.stem
    files = [file for path in paths for file in (sorted(path.rglob("*.wav")) if path.is_dir() else [path])]
    hits = 0
    for file in files:
        audio = load_audio(file)
        # Pad so the model sees the end of the clip settle, as in a live stream.
        padded = np.concatenate([np.zeros(SAMPLE_RATE), audio, np.zeros(SAMPLE_RATE)])
        pcm = np.clip(padded * 32767, -32768, 32767).astype(np.int16)
        model.reset()
        scores = [float(model.predict(pcm[i : i + _CHUNK])[name]) for i in range(0, pcm.size - _CHUNK, _CHUNK)]
        peak = max(scores) if scores else 0.0
        hits += peak >= threshold
        print(f"{peak:.3f} {'HIT ' if peak >= threshold else '    '} {file}")
    if files:
        print(f"\n{hits}/{len(files)} files at or above {threshold}")


def _load(model_path: Path) -> Model:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return Model(wakeword_model_paths=[str(model_path)])
