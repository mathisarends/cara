import pytest

import cara.audio.local.portaudio as portaudio_module
from cara.audio.local.endpoints import Direction
from cara.audio.local.errors import AudioDeviceError
from cara.audio.local.name_search import find_device
from cara.audio.local.portaudio import PortAudio


class _PyAudio:
    def __init__(self) -> None:
        self.terminated = False

    def open(self, **options: object) -> object:
        return options["input_device_index"], options["output_device_index"]

    def terminate(self) -> None:
        self.terminated = True


def test_the_library_runs_from_the_first_stream_until_closed_and_starts_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backends: list[_PyAudio] = []

    def start() -> _PyAudio:
        backend = _PyAudio()
        backends.append(backend)
        return backend

    monkeypatch.setattr(portaudio_module.pyaudio, "PyAudio", start)
    port_audio = PortAudio()
    assert backends == []

    def opened(direction: Direction, device: int) -> object:
        return port_audio.open_stream(direction, device, rate=16_000, channels=1)

    assert opened(Direction.OUTPUT, 4) == (None, 4)
    assert opened(Direction.INPUT, 2) == (2, None)
    port_audio.close()
    port_audio.close()

    assert [backend.terminated for backend in backends] == [True]
    assert opened(Direction.OUTPUT, 4) == (None, 4)
    assert [backend.terminated for backend in backends] == [True, False]


_CONNECTED = {
    4: "Headphones (AirPods)",
    5: "Echo Cancelling Speakerphone (Jabra)",
    6: "Echo Cancelling Speakerphone (Yeti)",
    7: "Monitor",
    8: "Monitor (HDMI)",
}


@pytest.mark.parametrize(
    ("wanted", "index"),
    [("yeti", 6), ("Speakerphone (Jab", 5), ("Monitor", 7), ("airpods", 4)],
)
def test_part_of_a_name_selects_the_one_device_it_fits(wanted: str, index: int) -> None:
    assert find_device(_CONNECTED, wanted) == index


@pytest.mark.parametrize(
    ("wanted", "problem"),
    [
        ("Speakerphone", r"fits several.*Jabra.*Yeti"),
        ("Anker", r"No audio device matches 'Anker'.*AirPods"),
    ],
)
def test_an_unclear_name_reports_the_connected_devices(
    wanted: str, problem: str
) -> None:
    with pytest.raises(AudioDeviceError, match=problem):
        find_device(_CONNECTED, wanted)
