import pytest

import cara.audio.local.portaudio as portaudio_module
from cara.audio.local.portaudio import PortAudio


class _PyAudio:
    started = 0

    def __init__(self) -> None:
        type(self).started += 1
        self.terminated = False

    def open(self, **options: object) -> object:
        return options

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

    assert port_audio.open_stream(output_device_index=4) == {"output_device_index": 4}
    assert port_audio.open_stream(input_device_index=2) == {"input_device_index": 2}
    port_audio.close()
    port_audio.close()

    assert [backend.terminated for backend in backends] == [True]
    assert port_audio.open_stream(output_device_index=4) == {"output_device_index": 4}
    assert [backend.terminated for backend in backends] == [True, False]
