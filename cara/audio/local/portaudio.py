import sys
import threading
from typing import TypedDict, Unpack

if sys.platform == "win32" and sys.version_info >= (3, 14):
    import pyaudiowpatch as pyaudio
else:
    import pyaudio

_MME_NAME_LIMIT = 31


class StreamOptions(TypedDict, total=False):
    rate: int
    channels: int
    format: int
    input: bool
    output: bool
    input_device_index: int | None
    output_device_index: int | None
    frames_per_buffer: int


class PortAudio:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._library: pyaudio.PyAudio | None = None

    def open_stream(self, **options: Unpack[StreamOptions]) -> pyaudio.Stream:
        with self._lock:
            if self._library is None:
                self._library = pyaudio.PyAudio()
            library = self._library
            if sys.platform == "win32":
                if options.get("input") and options.get("input_device_index") is None:
                    mapper = _sound_mapper(library, "maxInputChannels")
                    options["input_device_index"] = mapper
                if options.get("output") and options.get("output_device_index") is None:
                    mapper = _sound_mapper(library, "maxOutputChannels")
                    options["output_device_index"] = mapper
            return library.open(**options)

    def close(self) -> None:
        with self._lock:
            library, self._library = self._library, None
            if library is not None:
                library.terminate()


def port_audio_name(index: int) -> str | None:
    library = pyaudio.PyAudio()
    try:
        names = [
            str(library.get_device_info_by_index(device)["name"])
            for device in range(library.get_device_count())
        ]
    finally:
        library.terminate()
    if index >= len(names):
        return None
    return _untruncated(names[index], names)


def _untruncated(name: str, names: list[str]) -> str:
    if len(name) < _MME_NAME_LIMIT:
        return name
    longer = [other for other in names if other.startswith(name) and other != name]
    shortest = min(longer, key=len, default=name)
    is_unique = all(other.startswith(shortest) for other in longer)
    return shortest if is_unique else name


def _sound_mapper(library: pyaudio.PyAudio, channels: str) -> int | None:
    wave_api = library.get_host_api_info_by_type(pyaudio.paMME)
    for position in range(int(wave_api["deviceCount"])):
        device = library.get_device_info_by_host_api_device_index(
            int(wave_api["index"]), position
        )
        if int(device[channels]):
            return int(device["index"])
    return None
