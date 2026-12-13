import sys
import threading

if sys.platform == "win32" and sys.version_info >= (3, 14):
    import pyaudiowpatch as pyaudio
else:
    import pyaudio


class PortAudio:
    """The host's PortAudio library, running for as long as a device uses it.

    The library starts with the first stream a device opens and ``close``
    releases it. A stream opened afterwards starts it again, so a device can
    stop and start any number of times.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._library: pyaudio.PyAudio | None = None

    def open_stream(self, **kwargs: object) -> pyaudio.Stream:
        with self._lock:
            if self._library is None:
                self._library = pyaudio.PyAudio()
            return self._library.open(**kwargs)

    def close(self) -> None:
        with self._lock:
            library, self._library = self._library, None
            if library is not None:
                library.terminate()
