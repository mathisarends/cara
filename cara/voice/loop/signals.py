from dataclasses import dataclass

from cara.voice.activation import Activation
from cara.voice.backend import BackendEvent, TurnRef
from cara.voice.hooks import BargeInSignal

from .playback import PlaybackSignal


@dataclass(frozen=True, slots=True)
class ActivationReceived:
    activation: Activation


@dataclass(frozen=True, slots=True)
class BackendEventReceived:
    event: BackendEvent


@dataclass(frozen=True, slots=True)
class BargeInDetected:
    signal: BargeInSignal


@dataclass(frozen=True, slots=True)
class InputUploadFailed:
    turn: TurnRef
    error: Exception


@dataclass(frozen=True, slots=True)
class ListenerMoved:
    room_id: str


@dataclass(frozen=True, slots=True)
class StopRequested:
    error: Exception | None = None


type Signal = (
    ActivationReceived
    | BackendEventReceived
    | BargeInDetected
    | InputUploadFailed
    | ListenerMoved
    | PlaybackSignal
    | StopRequested
)
