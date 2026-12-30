import sys
from abc import ABC, abstractmethod
from collections.abc import Callable
from enum import Enum, auto
from time import monotonic, sleep
from typing import Any

from .portaudio import port_audio_name

if sys.platform == "win32":
    from _ctypes import COMError

    import comtypes
    from pycaw.constants import EDataFlow, ERole
    from pycaw.pycaw import AudioUtilities

_CHECK_INTERVAL_SECONDS = 1.0
_HANDOVER_SECONDS = 2.0
_HANDOVER_POLL_SECONDS = 0.1


class Direction(Enum):
    INPUT = auto()
    OUTPUT = auto()


class Hardware(ABC):
    @abstractmethod
    def device_id(self) -> str | None:
        """Identify the device a new stream would use, if that can change."""

    @abstractmethod
    def device_name(self) -> str | None: ...


class PinnedDevice(Hardware):
    def __init__(self, index: int) -> None:
        self._index = index

    def device_id(self) -> None:
        return None

    def device_name(self) -> str | None:
        return port_audio_name(self._index)


class SystemDefault(Hardware):
    def __init__(self, direction: Direction) -> None:
        self._direction = direction
        self._named_id: str | None = None
        self._name: str | None = None

    def device_id(self) -> str | None:
        if sys.platform != "win32":
            return None
        comtypes.CoInitialize()
        is_input = self._direction is Direction.INPUT
        flow = EDataFlow.eCapture if is_input else EDataFlow.eRender
        enumerator: Any = AudioUtilities.GetDeviceEnumerator()
        try:
            endpoint = enumerator.GetDefaultAudioEndpoint(
                flow.value, ERole.eConsole.value
            )
            return endpoint.GetId()
        except COMError:
            return None

    def device_name(self) -> str | None:
        device_id = self.device_id()
        if device_id != self._named_id:
            self._name = _friendly_name(device_id) if device_id is not None else None
            self._named_id = device_id
        return self._name


class HardwareTracker:
    def __init__(
        self,
        hardware: Hardware,
        *,
        check_interval_seconds: float = _CHECK_INTERVAL_SECONDS,
    ) -> None:
        self._hardware = hardware
        self._check_interval_seconds = check_interval_seconds
        self._opened_id: str | None = None
        self._checked_at = 0.0

    def device_name(self) -> str | None:
        return self._hardware.device_name()

    def open[T](self, open_stream: Callable[[], T]) -> T:
        device_id = self._current_id()
        stream = open_stream()
        self._opened_id = device_id
        return stream

    def has_moved_since_last_check(self) -> bool:
        if monotonic() - self._checked_at < self._check_interval_seconds:
            return False
        return self.has_moved()

    def wait_until_moved(self) -> bool:
        if self._opened_id is None:
            return False
        deadline = monotonic() + _HANDOVER_SECONDS
        while not self.has_moved():
            if monotonic() >= deadline:
                return False
            sleep(_HANDOVER_POLL_SECONDS)
        return True

    def has_moved(self) -> bool:
        current = self._current_id()
        return current is not None and current != self._opened_id

    def _current_id(self) -> str | None:
        self._checked_at = monotonic()
        return self._hardware.device_id()


def track_hardware(index: int | None, direction: Direction) -> HardwareTracker:
    hardware = SystemDefault(direction) if index is None else PinnedDevice(index)
    return HardwareTracker(hardware)


def _friendly_name(device_id: str) -> str | None:
    if sys.platform != "win32":
        return None
    enumerator: Any = AudioUtilities.GetDeviceEnumerator()
    try:
        endpoint = enumerator.GetDevice(device_id)
    except COMError:
        return None
    device = AudioUtilities.CreateDevice(endpoint)
    return device.FriendlyName if device is not None else None
