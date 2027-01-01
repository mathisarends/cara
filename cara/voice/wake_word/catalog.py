from enum import StrEnum
from pathlib import Path

import openwakeword

_OWN_MODELS = Path(__file__).parent / "resources"
_OPENWAKEWORD_MODELS = Path(openwakeword.__file__).parent / "resources" / "models"


class WakeWord(StrEnum):
    # smelt: ignore[layout/forbidden-docstring] -- the switch_wake_word schema carries it.
    """The wake words Cara can listen for, by the name cara.yml uses."""

    HEY_MYCROFT = "hey_mycroft"
    HEY_JARVIS = "hey_jarvis"
    ALEXA = "alexa"
    HEY_MARVIN = "hey_marvin"
    HEY_CARA = "hey_cara"
    HEY_ARGUS = "hey_argus"
    OK_JARVIS = "ok_jarvis"
    HEY_FRIDAY = "hey_friday"
    ALFRED = "alfred"
    MR_ANDERSON = "mr_anderson"

    @property
    def phrase(self) -> str:
        return _PHRASES[self]

    @property
    def model_path(self) -> Path:
        if self in _SHIPPED_WITH_OPENWAKEWORD:
            return _OPENWAKEWORD_MODELS / f"{self.value}_v0.1.onnx"
        return _OWN_MODELS / f"{self.value}.onnx"


_PHRASES = {
    WakeWord.HEY_MYCROFT: "hey mycroft",
    WakeWord.HEY_JARVIS: "hey jarvis",
    WakeWord.ALEXA: "alexa",
    WakeWord.HEY_MARVIN: "hey marvin",
    WakeWord.HEY_CARA: "hey cara",
    WakeWord.HEY_ARGUS: "hey argus",
    WakeWord.OK_JARVIS: "okay jarvis",
    WakeWord.HEY_FRIDAY: "hey friday",
    WakeWord.ALFRED: "alfred",
    WakeWord.MR_ANDERSON: "mister anderson",
}
_SHIPPED_WITH_OPENWAKEWORD = frozenset(
    {
        WakeWord.HEY_MYCROFT,
        WakeWord.HEY_JARVIS,
        WakeWord.ALEXA,
        WakeWord.HEY_MARVIN,
    }
)
