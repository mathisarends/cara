from dataclasses import dataclass

from cara.voice.backend import TurnRef


@dataclass(frozen=True, slots=True)
class Ready:
    pass


@dataclass(frozen=True, slots=True)
class Capturing:
    turn: TurnRef
    speech_detected: bool = False
    follow_up: bool = False


@dataclass(frozen=True, slots=True)
class WaitingForAssistant:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class Playing:
    turn: TurnRef


type TurnState = Ready | Capturing | WaitingForAssistant | Playing
