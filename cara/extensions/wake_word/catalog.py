from enum import StrEnum
from pathlib import Path

from wakewordkit import CustomWakeWord
from wakewordkit import WakeWord as BuiltinWakeWord

_RESOURCES = Path(__file__).parent / "resources"


class WakeWord(StrEnum):
    """The wake words Cara can listen for, by the name cara.yml uses."""

    HEY_MYCROFT = "hey_mycroft"
    HEY_JARVIS = "hey_jarvis"
    ALEXA = "alexa"
    HEY_MARVIN = "hey_marvin"
    # Models in resources/, see the README there.
    HEY_CARA = "hey_cara"
    OK_JARVIS = "ok_jarvis"
    HEY_FRIDAY = "hey_friday"
    ALFRED = "alfred"
    MR_ANDERSON = "mr_anderson"

    @property
    def phrase(self) -> str:
        """What the user says to wake Cara."""
        return _PHRASES[self]

    @property
    def model(self) -> BuiltinWakeWord | CustomWakeWord:
        """The detection model, built into wakewordkit or shipped with Cara."""
        builtin = _BUILTIN_MODELS.get(self)
        if builtin is not None:
            return builtin
        model_path = _RESOURCES / f"{self.value}.onnx"
        return CustomWakeWord(name=self.value, model=model_path)


_PHRASES = {
    WakeWord.HEY_MYCROFT: "hey mycroft",
    WakeWord.HEY_JARVIS: "hey jarvis",
    WakeWord.ALEXA: "alexa",
    WakeWord.HEY_MARVIN: "hey marvin",
    WakeWord.HEY_CARA: "hey cara",
    WakeWord.OK_JARVIS: "okay jarvis",
    WakeWord.HEY_FRIDAY: "hey friday",
    WakeWord.ALFRED: "alfred",
    WakeWord.MR_ANDERSON: "mister anderson",
}
_BUILTIN_MODELS = {
    WakeWord.HEY_MYCROFT: BuiltinWakeWord.HEY_MYCROFT,
    WakeWord.HEY_JARVIS: BuiltinWakeWord.HEY_JARVIS,
    WakeWord.ALEXA: BuiltinWakeWord.ALEXA,
    WakeWord.HEY_MARVIN: BuiltinWakeWord.HEY_MARVIN,
}
