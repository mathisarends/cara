"""Record your own wake-word takes, near-miss speech and room background."""

import time
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice
import soundfile

from wake_word_training.config import SAMPLE_RATE, Workspace

_TAKE_SECONDS = 2.5
_TIPS = (
    "normal, close to the microphone",
    "quietly",
    "loudly, from across the room",
    "fast",
    "slowly",
    "as a question",
    "a bit bored / mumbled",
    "from 2-3 meters away",
    "while facing away from the microphone",
    "cheerfully",
)


def record_positive(workspace: Workspace, takes: int, device: str | None) -> None:
    target = workspace.recordings / "positive"
    target.mkdir(parents=True, exist_ok=True)
    print(f"Recording {takes} takes of the wake word into {target}")
    print("Say the wake word once after each 'Now!'. Vary distance, volume and speed.")
    input("Press Enter to start...")
    for take in range(1, takes + 1):
        tip = _TIPS[(take - 1) % len(_TIPS)]
        print(f"\n[{take}/{takes}] ({tip})  get ready...", end="", flush=True)
        time.sleep(0.8)
        print("  Now!", flush=True)
        audio = _record(_TAKE_SECONDS, device)
        level = float(np.max(np.abs(audio)))
        if level < 0.01:
            print("  (very quiet, is the right microphone selected?)")
        _save(target, audio)
    print("\nDone.")


def record_long(workspace: Workspace, kind: str, minutes: float, device: str | None) -> None:
    """Negative speech ('negative') or room background ('background')."""
    if kind == "background":
        target = workspace.background
        prompt = (
            "Leave the room as it usually sounds (TV, music, kitchen, people talking)."
        )
    else:
        target = workspace.recordings / "negative"
        prompt = (
            "Talk normally without saying the wake word: read something aloud, use names "
            "like Clara, Carla, Kara (without 'hey'), 'hey' plus other names, phone calls."
        )
    target.mkdir(parents=True, exist_ok=True)
    print(f"Recording {minutes:g} minutes into {target}\n{prompt}")
    input("Press Enter to start...")
    audio = _record(minutes * 60, device, show_progress=True)
    _save(target, audio, trim=False)
    print("Done.")


def list_devices() -> None:
    print(sounddevice.query_devices())


def _record(seconds: float, device: str | None, show_progress: bool = False) -> np.ndarray:
    frames = int(seconds * SAMPLE_RATE)
    audio = sounddevice.rec(frames, samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=_device(device))
    if show_progress:
        start = time.monotonic()
        while time.monotonic() - start < seconds:
            remaining = seconds - (time.monotonic() - start)
            print(f"\r  {remaining:5.0f}s left ", end="", flush=True)
            time.sleep(1)
        print()
    sounddevice.wait()
    return audio[:, 0]


def _device(device: str | None) -> int | str | None:
    if device is None:
        return None
    return int(device) if device.isdigit() else device


def _save(directory: Path, audio: np.ndarray, trim: bool = True) -> None:
    if trim:
        loud = np.flatnonzero(np.abs(audio) > 0.1 * max(float(np.max(np.abs(audio))), 1e-6))
        if loud.size:
            audio = audio[max(0, loud[0] - 2400) : loud[-1] + 2400]
    name = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".wav"
    soundfile.write(directory / name, audio, SAMPLE_RATE, subtype="PCM_16")
