from abc import ABC, abstractmethod
from collections.abc import Callable
from time import monotonic, sleep

from .endpoints import Direction, default_endpoint, endpoint_name
from .portaudio import DeviceSelection, selected_device_name

_CHECK_INTERVAL_SECONDS = 1.0
_HANDOVER_SECONDS = 2.0
_HANDOVER_POLL_SECONDS = 0.1


class Hardware(ABC):
    @abstractmethod
    def device_id(self) -> str | None:
        """Identify the device a new stream would use, if that can change."""

    @abstractmethod
    def device_name(self) -> str | None: ...


class SelectedDevice(Hardware):
    def __init__(self, direction: Direction, device: int | str) -> None:
        self._direction = direction
        self._device = device

    def device_id(self) -> None:
        return None

    def device_name(self) -> str | None:
        return selected_device_name(self._direction, self._device)


class SystemDefault(Hardware):
    def __init__(self, direction: Direction) -> None:
        self._direction = direction

    def device_id(self) -> str | None:
        return default_endpoint(self._direction)

    def device_name(self) -> str | None:
        endpoint = self.device_id()
        return endpoint_name(endpoint) if endpoint is not None else None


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


def track_hardware(direction: Direction, device: DeviceSelection) -> HardwareTracker:
    if device is None:
        return HardwareTracker(SystemDefault(direction))
    return HardwareTracker(SelectedDevice(direction, device))
