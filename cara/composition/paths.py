from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class CaraPaths:
    """Where Cara keeps her settings, stores and workspace files under one root."""

    root: Path

    @classmethod
    def in_home(cls) -> "CaraPaths":
        root = Path.home() / ".cara"
        return cls(root)

    @property
    def settings(self) -> Path:
        return self.root / "cara.yml"

    @property
    def threads(self) -> Path:
        return self.root / "threads.sqlite3"

    @property
    def automations(self) -> Path:
        return self.root / "automations.sqlite3"

    @property
    def listening(self) -> Path:
        return self.root / "listening.sqlite3"

    @property
    def heartbeat_checklist(self) -> Path:
        return self.root / "HEARTBEAT.md"

    @property
    def heartbeat_state(self) -> Path:
        return self.root / "heartbeat.json"

    @property
    def dreaming_state(self) -> Path:
        return self.root / "dreaming.json"

    @property
    def hue(self) -> Path:
        return self.root / "hue.yaml"

    @property
    def speakers(self) -> Path:
        return self.root / "speakers"

    @property
    def skills(self) -> Path:
        return self.root / "skills"

    @property
    def skill_versions(self) -> Path:
        return self.root / "skill-review" / "versions"

    @property
    def skill_review_positions(self) -> Path:
        return self.root / "skill-review" / "positions.json"

    @property
    def bundles(self) -> Path:
        return self.root / "bundles"

    @property
    def enabled_bundles(self) -> Path:
        return self.root / "bundles.yaml"
