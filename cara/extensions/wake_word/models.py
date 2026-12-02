from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from wakewordkit import CustomWakeWord, WakeWord

# Trained with training/wake_word (see its README); German pronunciation "Kara".
HEY_CARA = CustomWakeWord(
    name="hey_cara",
    model=Path(__file__).parent / "resources" / "hey_cara.onnx",
)


class WakeWordSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    wake_word: WakeWord | CustomWakeWord = WakeWord.HEY_MYCROFT
    sensitivity: float = Field(default=0.5, ge=0.0, le=1.0)
    cooldown: float = Field(default=1.5, ge=0.0)
    max_echo_confidence: float = Field(default=0.5, gt=0.0, le=1.0)
    strip_from_command: bool = True
