"""Augment clips into 2 s windows and embed them with openWakeWord's frontend."""

import logging
import os
import random
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path

import numpy as np
import soundfile
from openwakeword.utils import AudioFeatures
from tqdm import tqdm

from wake_word_training.augment import Augmenter, load_audio, load_impulse_responses
from wake_word_training.config import SAMPLE_RATE, WINDOW_SAMPLES, Recipe, Workspace

logger = logging.getLogger(__name__)

_CHUNK = 256
_BABBLE_TRACKS = 300
# Every third recording is held out for testing.
_RECORDING_TEST_EVERY = 3


@dataclass(frozen=True, slots=True)
class _Window:
    """One window to render: `mode` is positive, negative, noise or clean."""

    mode: str
    path: Path | None = None
    offset: int = 0
    length: int | None = None


@dataclass(frozen=True, slots=True)
class _FeatureSet:
    name: str
    windows: list[_Window]


def build_features(recipe: Recipe, workers: int, seed: int = 0) -> None:
    workspace = recipe.workspace
    workspace.features.mkdir(parents=True, exist_ok=True)
    feature_sets = [
        feature_set
        for feature_set in _feature_sets(recipe)
        if feature_set.windows and not (workspace.features / f"{feature_set.name}.npy").exists()
    ]
    if not feature_sets:
        logger.info("All feature sets already exist")
        return
    featurizer = AudioFeatures(ncpu=workers)
    with Pool(workers, initializer=_init_worker, initargs=(workspace, seed)) as pool:
        for feature_set in feature_sets:
            chunks = [
                feature_set.windows[start : start + _CHUNK]
                for start in range(0, len(feature_set.windows), _CHUNK)
            ]
            embeddings = []
            with tqdm(total=len(feature_set.windows), desc=feature_set.name) as bar:
                for windows in pool.imap(_render_chunk, chunks):
                    embedded = featurizer.embed_clips(windows, batch_size=_CHUNK, ncpu=workers)
                    embeddings.append(embedded.astype(np.float16))
                    bar.update(len(windows))
            np.save(workspace.features / f"{feature_set.name}.npy", np.concatenate(embeddings))


def _feature_sets(recipe: Recipe) -> list[_FeatureSet]:
    clips = recipe.workspace.clips
    rounds = recipe.features
    feature_sets = []
    for kind, mode in (("positive", "positive"), ("adversarial", "negative"), ("sentences", "negative")):
        for split in ("train", "test"):
            paths = sorted((clips / kind / split).glob("*.wav"))
            repeat = (
                1
                if split == "test"
                else rounds.positive_rounds if kind == "positive" else rounds.negative_rounds
            )
            windows = [_Window(mode, path) for _ in range(repeat) for path in paths]
            feature_sets.append(_FeatureSet(f"{kind}_{split}", windows))
    feature_sets.append(
        _FeatureSet("noise_train", [_Window("noise")] * rounds.noise_windows)
    )
    feature_sets.extend(_recording_sets(recipe.workspace, rounds.recording_rounds))
    return feature_sets


def _recording_sets(workspace: Workspace, recording_rounds: int) -> list[_FeatureSet]:
    """Own recordings: positives are single takes, negatives may be long and get sliced."""
    positive = sorted((workspace.recordings / "positive").glob("*.wav"))
    negative = sorted((workspace.recordings / "negative").glob("*.wav"))
    positive_train, positive_test = _split(positive)
    negative_train, negative_test = _split(negative)
    negative_train_windows = _slices(negative_train)
    negative_test_windows = _slices(negative_test)
    return [
        _FeatureSet(
            "recorded_positive_train",
            [_Window("positive", path) for _ in range(recording_rounds) for path in positive_train],
        ),
        _FeatureSet(
            "recorded_positive_test",
            [_Window("positive", path) for _ in range(10) for path in positive_test],
        ),
        _FeatureSet("recorded_positive_test_clean", [_Window("clean", path) for path in positive_test]),
        _FeatureSet(
            "recorded_negative_train",
            [window for _ in range(max(1, recording_rounds // 10)) for window in negative_train_windows],
        ),
        _FeatureSet("recorded_negative_test", negative_test_windows),
    ]


def _split(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    test = paths[::_RECORDING_TEST_EVERY]
    train = [path for path in paths if path not in test]
    return train, test


def _slices(paths: list[Path]) -> list[_Window]:
    windows = []
    for path in paths:
        info = soundfile.info(path)
        frames = int(info.frames * SAMPLE_RATE / info.samplerate)
        hop = WINDOW_SAMPLES // 2
        for offset in range(0, max(1, frames - hop), hop):
            windows.append(_Window("negative", path, offset, WINDOW_SAMPLES))
    return windows


_augmenter: Augmenter
_audio_cache: dict[Path, np.ndarray] = {}


def _init_worker(workspace: Workspace, seed: int) -> None:
    global _augmenter
    rng = random.Random(seed * 1000 + os.getpid())
    backgrounds = [load_audio(path) for path in sorted(workspace.background.glob("*.wav"))]
    backgrounds.extend(_babble_tracks(workspace, rng))
    impulse_responses = load_impulse_responses(workspace.impulse_responses)
    _augmenter = Augmenter(impulse_responses, backgrounds, rng)


def _babble_tracks(workspace: Workspace, rng: random.Random) -> list[np.ndarray]:
    """Overlapping everyday sentences, like a TV or people talking nearby."""
    sentence_paths = sorted((workspace.clips / "sentences" / "train").glob("*.wav"))
    if not sentence_paths:
        return []
    tracks = []
    for _ in range(_BABBLE_TRACKS):
        track = np.zeros(WINDOW_SAMPLES, dtype=np.float32)
        for path in rng.sample(sentence_paths, min(len(sentence_paths), rng.randint(1, 4))):
            voice = load_audio(path)[:WINDOW_SAMPLES]
            start = rng.randint(0, WINDOW_SAMPLES - voice.size)
            track[start : start + voice.size] += voice * rng.uniform(0.3, 1.0)
        tracks.append(track)
    return tracks


def _render_chunk(windows: list[_Window]) -> np.ndarray:
    rendered = np.empty((len(windows), WINDOW_SAMPLES), dtype=np.int16)
    for index, window in enumerate(windows):
        rendered[index] = _render(window)
    return rendered


def _render(window: _Window) -> np.ndarray:
    if window.mode == "noise" or window.path is None:
        return _augmenter.noise_window()
    audio = _audio_cache.get(window.path)
    if audio is None:
        audio = load_audio(window.path)
        if len(_audio_cache) > 2000:
            _audio_cache.clear()
        _audio_cache[window.path] = audio
    if window.length is not None:
        audio = audio[window.offset : window.offset + window.length]
    match window.mode:
        case "positive":
            return _augmenter.positive_window(audio)
        case "negative":
            return _augmenter.negative_window(audio)
        case "clean":
            return _augmenter.clean_window(audio, positive=True)
        case _:
            raise ValueError(f"Unknown window mode: {window.mode}")
