import logging
import threading
import time
from dataclasses import dataclass

from cara.extensions.camera.frames import Frame
from cara.extensions.camera.moments import Moment, MomentCollector
from cara.extensions.camera.webcam import (
    CameraStream,
    CameraUnavailableError,
    Webcam,
)

logger = logging.getLogger(__name__)

# One overview stays readable with six moments on it.
_MAX_MOMENTS = 6


class RecordingActiveError(RuntimeError):
    pass


class NoRecordingError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Recording:
    """What a finished recording kept: the moments that differ most."""

    seconds: float
    frame_count: int
    moments: tuple[Moment, ...]
    reached_limit: bool
    failure: str | None = None


class Recorder:
    """Record from the camera in the background while the conversation goes on.

    A recording keeps running across voice turns and sessions until it is
    stopped or ``max_seconds`` have passed, after which it waits to be collected.
    """

    def __init__(self, webcam: Webcam, max_seconds: float) -> None:
        self._webcam = webcam
        self._max_seconds = max_seconds
        self._lock = threading.Lock()
        self._take: _Take | None = None

    @property
    def max_seconds(self) -> float:
        return self._max_seconds

    def start(self) -> None:
        """Block until the camera runs, then record in a background thread."""
        with self._lock:
            if self._take is not None and self._take.running:
                raise RecordingActiveError(
                    f"A recording is running for {self._take.seconds():.0f} s already"
                )
            stream = self._webcam.open()
            take = _Take(stream, self._max_seconds)
            take.start()
            self._take = take

    def stop(self) -> Recording:
        """End the running recording, or collect one that reached its limit."""
        with self._lock:
            take, self._take = self._take, None
        if take is None:
            raise NoRecordingError("No recording is running")
        return take.finish()

    def last_frame(self) -> Frame | None:
        """The newest frame of the running recording, while the camera is busy."""
        take = self._take
        if take is None or not take.running:
            return None
        return take.last_frame()

    def close(self) -> None:
        """Stop a recording nobody collected, so the camera turns off."""
        with self._lock:
            take, self._take = self._take, None
        if take is not None:
            take.finish()


class _Take:
    """One recording's thread, which reads every frame the camera delivers."""

    def __init__(self, stream: CameraStream, max_seconds: float) -> None:
        self._stream = stream
        self._max_seconds = max_seconds
        self._collector = MomentCollector()
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._thread = threading.Thread(
            target=self._record, name="camera-recording", daemon=True
        )
        self._started_at = 0.0
        self._ended_at: float | None = None
        self._frame_count = 0
        self._failure: str | None = None

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def finish(self) -> Recording:
        self._stopping.set()
        self._thread.join()
        with self._lock:
            moments = self._collector.moments(_MAX_MOMENTS)
        return Recording(
            seconds=self.seconds(),
            frame_count=self._frame_count,
            moments=tuple(moments),
            reached_limit=self.seconds() >= self._max_seconds,
            failure=self._failure,
        )

    def seconds(self) -> float:
        ended_at = self._ended_at
        if ended_at is None:
            ended_at = time.monotonic()
        return ended_at - self._started_at

    def start(self) -> None:
        self._started_at = time.monotonic()
        self._thread.start()

    def last_frame(self) -> Frame | None:
        with self._lock:
            return self._collector.last_frame

    def _record(self) -> None:
        try:
            while not self._stopping.is_set():
                seconds = time.monotonic() - self._started_at
                if seconds >= self._max_seconds:
                    break
                frame = self._stream.read()
                with self._lock:
                    self._collector.offer(seconds, frame)
                self._frame_count += 1
        except CameraUnavailableError as error:
            logger.warning("The camera recording ended early: %s", error)
            self._failure = str(error)
        finally:
            self._ended_at = time.monotonic()
            self._stream.close()
