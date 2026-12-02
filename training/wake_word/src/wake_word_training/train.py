"""Train the wake-word classifier on embedding windows and export it as ONNX."""

import json
import logging
import random
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import torch
from torch import nn

from wake_word_training.config import FEATURE_DIM, FEATURE_FRAMES, Recipe

logger = logging.getLogger(__name__)

_EVAL_EVERY = 1000
_MINE_EVERY = 2000
_MINE_SAMPLE = 300_000
_MINE_SCORE = 0.05
_MAX_HARD_POOL = 50_000
# openWakeWord scores every 80 ms; a cooldown keeps one utterance from
# counting as several false activations.
_FRAME_SECONDS = 0.08
_COOLDOWN_FRAMES = 19
_THRESHOLD = 0.5


class WakeWordClassifier(nn.Module):
    """Same shape as openWakeWord's DNN head: flattened 16x96 embeddings -> score."""

    def __init__(self, layer_dim: int, dropout: float = 0.3) -> None:
        super().__init__()
        self.layers = nn.Sequential(
            nn.Flatten(),
            nn.Linear(FEATURE_FRAMES * FEATURE_DIM, layer_dim),
            nn.LayerNorm(layer_dim),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(layer_dim, layer_dim),
            nn.LayerNorm(layer_dim),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(layer_dim, layer_dim),
            nn.LayerNorm(layer_dim),
            nn.ReLU(),
            nn.Linear(layer_dim, 1),
            nn.Sigmoid(),
        )

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        return self.layers(features)


@dataclass(frozen=True, slots=True)
class Evaluation:
    step: int
    synthetic_recall: float
    recorded_recall: float | None
    recorded_clean_recall: float | None
    adversarial_false_accept_rate: float
    sentence_false_accept_rate: float
    recorded_negative_false_accept_rate: float | None
    false_positives_per_hour: float


class _Sampler:
    """Draws class-balanced batches from in-memory and memory-mapped feature sets."""

    def __init__(self, sources: dict[str, tuple[np.ndarray, float, int]], rng: np.random.Generator) -> None:
        self._sources = sources
        self._rng = rng

    def replace(self, name: str, features: np.ndarray) -> None:
        _, share, label = self._sources[name]
        self._sources[name] = (features, share, label)

    def batch(self, batch_size: int) -> tuple[torch.Tensor, torch.Tensor]:
        sources = [source for source in self._sources.values() if len(source[0])]
        total_share = sum(share for _, share, _ in sources)
        features, labels = [], []
        for source, share, label in sources:
            count = max(1, int(batch_size * share / total_share))
            indexes = np.sort(self._rng.integers(0, len(source), count))
            features.append(np.asarray(source[indexes], dtype=np.float32))
            labels.append(np.full(count, label, dtype=np.float32))
        return torch.from_numpy(np.concatenate(features)), torch.from_numpy(np.concatenate(labels))


def train(recipe: Recipe, seed: int = 0) -> Path:
    torch.manual_seed(seed)
    random.seed(seed)
    rng = np.random.default_rng(seed)
    workspace = recipe.workspace
    settings = recipe.training
    sets = _load_feature_sets(workspace.features)
    acav = np.load(workspace.acav_features, mmap_mode="r")
    validation = np.load(workspace.validation_features).astype(np.float32)

    positives = _concat(sets, "positive_train", "recorded_positive_train")
    hard_negatives = _concat(sets, "adversarial_train", "recorded_negative_train")
    # Mostly negatives, as in openWakeWord: false activations come from the long
    # tail of ordinary audio, so the model has to see a lot of it.
    sampler = _Sampler(
        {
            "positive": (positives, 0.15, 1),
            "near_miss": (hard_negatives, 0.22, 0),
            "sentences": (sets["sentences_train"], 0.05, 0),
            "noise": (sets["noise_train"], 0.03, 0),
            "acav": (acav, 0.40, 0),
            "mined": (np.empty((0, FEATURE_FRAMES, FEATURE_DIM), np.float16), 0.15, 0),
        },
        rng,
    )
    mined = np.empty((0, FEATURE_FRAMES, FEATURE_DIM), np.float16)
    logger.info(
        "Training on %d positive, %d hard negative, %d sentence windows plus %d ACAV windows",
        len(positives),
        len(hard_negatives),
        len(sets["sentences_train"]),
        len(acav),
    )

    model = WakeWordClassifier(settings.layer_dim)
    optimizer = torch.optim.AdamW(model.parameters(), lr=settings.learning_rate, weight_decay=1e-3)
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer, max_lr=settings.learning_rate, total_steps=settings.steps, pct_start=0.1
    )
    run_dir = workspace.runs
    run_dir.mkdir(parents=True, exist_ok=True)
    history: list[Evaluation] = []
    best: tuple[tuple[float, float], dict] | None = None

    for step in range(1, settings.steps + 1):
        model.train()
        features, labels = sampler.batch(settings.batch_size)
        scores = model(features).squeeze(1)
        # Negatives weigh more as training goes on, pushing false activations down
        # once the positives are learned (openWakeWord ramps the same way).
        ramp = min(1.0, step / (0.5 * settings.steps))
        negative_weight = 1.0 + (settings.max_negative_weight - 1.0) * ramp
        weights = torch.where(labels > 0.5, 1.0, negative_weight)
        loss = nn.functional.binary_cross_entropy(scores, labels, weight=weights)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        scheduler.step()

        if step % _MINE_EVERY == 0:
            mined = _mine_hard_negatives(model, acav, mined, rng)
            sampler.replace("mined", mined)

        if step % _EVAL_EVERY == 0 or step == settings.steps:
            evaluation = _evaluate(model, sets, validation, step)
            history.append(evaluation)
            logger.info(
                "step %d loss %.4f | recall synth %.3f rec %s | false accepts adv %.3f sent %.3f rec %s | fp/h %.2f",
                step,
                loss.item(),
                evaluation.synthetic_recall,
                _fmt(evaluation.recorded_recall),
                evaluation.adversarial_false_accept_rate,
                evaluation.sentence_false_accept_rate,
                _fmt(evaluation.recorded_negative_false_accept_rate),
                evaluation.false_positives_per_hour,
            )
            if step >= settings.steps // 3:
                key = _selection_key(evaluation, settings.target_false_positives_per_hour)
                if best is None or key > best[0]:
                    best = (key, {name: value.clone() for name, value in model.state_dict().items()})

    assert best is not None
    model.load_state_dict(best[1])
    chosen = _evaluate(model, sets, validation, step=-1)
    model_path = run_dir / f"{recipe.name}.onnx"
    _export_onnx(model, model_path)
    report = {
        "model": str(model_path),
        "selected": asdict(chosen),
        "history": [asdict(evaluation) for evaluation in history],
    }
    (run_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    logger.info("Selected checkpoint: %s", asdict(chosen))
    logger.info("Exported %s", model_path)
    return model_path


@torch.no_grad()
def _mine_hard_negatives(
    model: WakeWordClassifier, acav: np.ndarray, mined: np.ndarray, rng: np.random.Generator
) -> np.ndarray:
    """Collect ACAV windows the model currently scores too high and train on them more."""
    model.eval()
    indexes = np.sort(rng.choice(len(acav), size=min(_MINE_SAMPLE, len(acav)), replace=False))
    sample = acav[indexes]
    scores = _predict(model, sample)
    hard = sample[scores >= _MINE_SCORE]
    pool = np.concatenate([mined, hard.astype(np.float16)])
    if len(pool) > _MAX_HARD_POOL:
        pool = pool[rng.choice(len(pool), _MAX_HARD_POOL, replace=False)]
    logger.info("Mined %d hard negatives (pool %d)", len(hard), len(pool))
    return pool


def _selection_key(evaluation: Evaluation, target_fp_per_hour: float) -> tuple[float, float]:
    """Prefer checkpoints within the false-positive budget, then the best recall."""
    recall = (
        evaluation.recorded_recall
        if evaluation.recorded_recall is not None
        else evaluation.synthetic_recall
    )
    within_budget = evaluation.false_positives_per_hour <= target_fp_per_hour
    penalty = evaluation.adversarial_false_accept_rate
    if within_budget:
        return (1.0, recall - penalty)
    return (0.0, -evaluation.false_positives_per_hour)


@torch.no_grad()
def _evaluate(
    model: WakeWordClassifier, sets: dict[str, np.ndarray], validation: np.ndarray, step: int
) -> Evaluation:
    model.eval()

    def rate(name: str) -> float | None:
        features = sets.get(name)
        if features is None or len(features) == 0:
            return None
        return float(np.mean(_predict(model, features) >= _THRESHOLD))

    return Evaluation(
        step=step,
        synthetic_recall=rate("positive_test") or 0.0,
        recorded_recall=rate("recorded_positive_test"),
        recorded_clean_recall=rate("recorded_positive_test_clean"),
        adversarial_false_accept_rate=rate("adversarial_test") or 0.0,
        sentence_false_accept_rate=rate("sentences_test") or 0.0,
        recorded_negative_false_accept_rate=rate("recorded_negative_test"),
        false_positives_per_hour=_false_positives_per_hour(model, validation),
    )


def _false_positives_per_hour(model: WakeWordClassifier, stream: np.ndarray) -> float:
    """Slide over ~11 h of continuous embeddings and count distinct activations."""
    windows = np.lib.stride_tricks.sliding_window_view(stream, FEATURE_FRAMES, axis=0)
    windows = windows.transpose(0, 2, 1)  # (n, frames, dim)
    scores = _predict(model, windows)
    activations = 0
    cooldown_until = -1
    for index in np.flatnonzero(scores >= _THRESHOLD):
        if index > cooldown_until:
            activations += 1
            cooldown_until = index + _COOLDOWN_FRAMES
    hours = len(stream) * _FRAME_SECONDS / 3600
    return activations / hours


def _predict(model: WakeWordClassifier, features: np.ndarray, batch: int = 8192) -> np.ndarray:
    scores = []
    for start in range(0, len(features), batch):
        chunk = torch.from_numpy(np.ascontiguousarray(features[start : start + batch], dtype=np.float32))
        scores.append(model(chunk).squeeze(1).numpy())
    return np.concatenate(scores) if scores else np.empty(0)


def _export_onnx(model: WakeWordClassifier, path: Path) -> None:
    model.eval()
    example = torch.zeros(1, FEATURE_FRAMES, FEATURE_DIM)
    torch.onnx.export(
        model,
        (example,),
        str(path),
        input_names=["input"],
        output_names=["score"],
        dynamic_axes={"input": {0: "batch"}, "score": {0: "batch"}},
        opset_version=13,
        dynamo=False,
    )


def _load_feature_sets(directory: Path) -> dict[str, np.ndarray]:
    return {path.stem: np.load(path) for path in sorted(directory.glob("*.npy"))}


def _concat(sets: dict[str, np.ndarray], *names: str) -> np.ndarray:
    parts = [sets[name] for name in names if name in sets and len(sets[name])]
    return np.concatenate(parts) if parts else np.empty((0, FEATURE_FRAMES, FEATURE_DIM), np.float16)


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}"
