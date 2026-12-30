import sys
import threading

from .endpoints import Direction, endpoint_name, wave_endpoints
from .errors import AudioDeviceError
from .name_search import find_device

if sys.platform == "win32" and sys.version_info >= (3, 14):
    import pyaudiowpatch as pyaudio
else:
    import pyaudio

type DeviceSelection = int | str | None


class PortAudio:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._library: pyaudio.PyAudio | None = None

    def open_stream(
        self,
        direction: Direction,
        device: DeviceSelection,
        *,
        rate: int,
        channels: int,
        frames_per_buffer: int = pyaudio.paFramesPerBufferUnspecified,
    ) -> pyaudio.Stream:
        with self._lock:
            if self._library is None:
                self._library = pyaudio.PyAudio()
            index = _device_index(self._library, direction, device)
            is_input = direction is Direction.INPUT
            return self._library.open(
                rate=rate,
                channels=channels,
                format=pyaudio.paInt16,
                input=is_input,
                output=not is_input,
                input_device_index=index if is_input else None,
                output_device_index=None if is_input else index,
                frames_per_buffer=frames_per_buffer,
            )

    def close(self) -> None:
        with self._lock:
            library, self._library = self._library, None
            if library is not None:
                library.terminate()


def selected_device_name(direction: Direction, device: int | str) -> str | None:
    library = pyaudio.PyAudio()
    try:
        names = _device_names(library, direction)
    finally:
        library.terminate()
    if isinstance(device, int):
        return names.get(device)
    try:
        return names[find_device(names, device)]
    except AudioDeviceError:
        return None


def _device_index(
    library: pyaudio.PyAudio, direction: Direction, device: DeviceSelection
) -> int | None:
    match device:
        case int():
            return device
        case str():
            names = _device_names(library, direction)
            return find_device(names, device)
        case None:
            if sys.platform != "win32":
                return None
            sound_mapper = _host_devices(library, direction)[:1]
            return sound_mapper[0] if sound_mapper else None


def _device_names(library: pyaudio.PyAudio, direction: Direction) -> dict[int, str]:
    indices = _host_devices(library, direction)
    if sys.platform == "win32":
        names = [endpoint_name(endpoint) for endpoint in wave_endpoints(direction)]
        named = zip(indices[1:], names, strict=False)
        return {index: name for index, name in named if name is not None}
    return {
        index: str(library.get_device_info_by_index(index)["name"]) for index in indices
    }


def _host_devices(library: pyaudio.PyAudio, direction: Direction) -> list[int]:
    is_input = direction is Direction.INPUT
    channels = "maxInputChannels" if is_input else "maxOutputChannels"
    host_api = library.get_default_host_api_info()
    host_index = int(host_api["index"])
    devices = [
        library.get_device_info_by_host_api_device_index(host_index, position)
        for position in range(int(host_api["deviceCount"]))
    ]
    return [int(device["index"]) for device in devices if int(device[channels])]
