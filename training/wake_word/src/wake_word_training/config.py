from dataclasses import dataclass, field
from pathlib import Path

import yaml

PROJECT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_DIR / "data"
SAMPLE_RATE = 16_000
WINDOW_SAMPLES = 2 * SAMPLE_RATE  # 2 s of audio -> exactly 16 embedding frames
FEATURE_FRAMES = 16
FEATURE_DIM = 96


@dataclass(frozen=True, slots=True)
class VoiceSpec:
    name: str
    family: str
    weight: float
    kinds: tuple[str, ...] = ("positive", "adversarial", "sentences")


@dataclass(frozen=True, slots=True)
class ClipCounts:
    max_positive_seconds: float
    positive: int
    adversarial: int
    sentences: int
    test_fraction: float


@dataclass(frozen=True, slots=True)
class FeatureSettings:
    positive_rounds: int
    negative_rounds: int
    recording_rounds: int
    noise_windows: int
    acav_rows: int


@dataclass(frozen=True, slots=True)
class TrainingSettings:
    steps: int
    batch_size: int
    learning_rate: float
    layer_dim: int
    max_negative_weight: float
    target_false_positives_per_hour: float


@dataclass(frozen=True, slots=True)
class Recipe:
    name: str
    positive: dict[str, tuple[str, ...]]
    adversarial: dict[str, tuple[str, ...]]
    sentences: dict[str, tuple[str, ...]]
    voices: tuple[VoiceSpec, ...]
    clips: ClipCounts
    features: FeatureSettings
    training: TrainingSettings
    workspace: "Workspace" = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "workspace", Workspace(self.name))


@dataclass(frozen=True, slots=True)
class Workspace:
    """Directory layout shared by all pipeline steps."""

    name: str

    @property
    def voices(self) -> Path:
        return DATA_DIR / "downloads" / "piper_voices"

    @property
    def impulse_responses(self) -> Path:
        return DATA_DIR / "downloads" / "impulse_responses"

    @property
    def acav_features(self) -> Path:
        return DATA_DIR / "downloads" / "acav100m_features.npy"

    @property
    def validation_features(self) -> Path:
        return DATA_DIR / "downloads" / "validation_set_features.npy"

    @property
    def background(self) -> Path:
        """Optional user-provided ambient audio (wav, any rate)."""
        return DATA_DIR / "background"

    @property
    def recordings(self) -> Path:
        return DATA_DIR / "recordings" / self.name

    @property
    def clips(self) -> Path:
        return DATA_DIR / "clips" / self.name

    @property
    def features(self) -> Path:
        return DATA_DIR / "features" / self.name

    @property
    def runs(self) -> Path:
        return PROJECT_DIR / "runs" / self.name


def load_recipe(path: Path) -> Recipe:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Recipe(
        name=raw["name"],
        positive=_phrases(raw["positive"]),
        adversarial=_phrases(raw["adversarial"]),
        sentences=_phrases(raw["sentences"]),
        voices=tuple(_voice(voice) for voice in raw["voices"]),
        clips=ClipCounts(**raw["clips"]),
        features=FeatureSettings(**raw["features"]),
        training=TrainingSettings(**raw["training"]),
    )


def _phrases(raw: dict[str, list[str]]) -> dict[str, tuple[str, ...]]:
    return {family: tuple(texts) for family, texts in raw.items()}


def _voice(raw: dict) -> VoiceSpec:
    kinds = raw.pop("kinds", None)
    voice = VoiceSpec(**raw)
    if kinds is None:
        return voice
    return VoiceSpec(voice.name, voice.family, voice.weight, tuple(kinds))
