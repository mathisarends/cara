from dataclasses import dataclass

from .spoken import TurnRef


@dataclass(frozen=True, slots=True)
class Ready:
    pass


@dataclass(frozen=True, slots=True)
class Capturing:
    """The user holds the floor and their audio streams to the backend."""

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
