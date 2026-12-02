import asyncio
from contextlib import AsyncExitStack

import pytest
from doubles import RecordingAudioOutput
from harnessed.testing import mount_plugin
from harnessed.tools import ToolError

from cara.audio import (
    AudioOutput,
    AudioOutputFactory,
    AudioOutputSettings,
    SwitchableOutput,
    VolumeControl,
)
from cara.audio.plugin import OutputSwitching


class _VolumeOutput(RecordingAudioOutput, VolumeControl):
    def __init__(self, volume: int) -> None:
        super().__init__()
        self.volume = volume

    async def get_volume(self) -> int:
        return self.volume

    async def set_volume(self, volume: int) -> None:
        self.volume = volume


class _OutputFactory(AudioOutputFactory):
    def __init__(self, name: str, output: AudioOutput | Exception) -> None:
        self._settings = AudioOutputSettings(name=name)
        self.output = output
        self.opened = 0
        self.closed = 0

    @property
    def settings(self) -> AudioOutputSettings:
        return self._settings

    async def open(self, resources: AsyncExitStack) -> AudioOutput:
        self.opened += 1
        resources.callback(self._close)
        if isinstance(self.output, Exception):
            raise self.output
        return self.output

    def _close(self) -> None:
        self.closed += 1


def test_a_switch_lets_current_playback_finish_and_moves_the_next_one():
    desk = RecordingAudioOutput()
    living_room = RecordingAudioOutput()
    desk_factory = _OutputFactory("desk", desk)
    living_room_factory = _OutputFactory("living-room", living_room)

    async def run() -> None:
        switchable_output = SwitchableOutput(
            (desk_factory, living_room_factory), "desk"
        )
        async with switchable_output:
            assert (desk_factory.opened, living_room_factory.opened) == (1, 0)
            await switchable_output.start(sample_rate=16_000, channels=1)
            await switchable_output.select("living-room")
            await switchable_output.play_chunk(b"first")

            await switchable_output.start(sample_rate=16_000, channels=1)
            await switchable_output.play_chunk(b"second")

            assert desk.chunks == [b"first"]
            assert desk.stop_calls == 1
            assert living_room.chunks == [b"second"]
        assert (desk_factory.closed, living_room_factory.closed) == (1, 1)

    asyncio.run(run())


def test_an_output_that_fails_to_open_keeps_the_selection():
    desk_factory = _OutputFactory("desk", RecordingAudioOutput())
    sonos_factory = _OutputFactory("sonos", ConnectionError("unreachable"))

    async def run() -> None:
        switchable_output = SwitchableOutput((desk_factory, sonos_factory), "desk")
        async with switchable_output:
            with pytest.raises(KeyError):
                await switchable_output.select("kitchen")
            with pytest.raises(ConnectionError):
                await switchable_output.select("sonos")
            assert switchable_output.selected.name == "desk"
            # What the failed open acquired is released, not kept until shutdown.
            assert sonos_factory.closed == 1

            sonos_factory.output = RecordingAudioOutput()
            await switchable_output.select("sonos")
            assert switchable_output.selected.name == "sonos"

    asyncio.run(run())


def test_volume_changes_are_relative_or_absolute_and_stay_in_range():
    speaker = _VolumeOutput(volume=85)
    speaker_factory = _OutputFactory("speaker", speaker)
    plain_factory = _OutputFactory("plain", RecordingAudioOutput())

    async def run() -> None:
        switchable_output = SwitchableOutput(
            (speaker_factory, plain_factory), "speaker"
        )
        output_switching = OutputSwitching(switchable_output)
        async with switchable_output, mount_plugin(output_switching) as plugin:
            louder = await plugin.set_output_volume(change=20)
            assert (louder.output, louder.volume, speaker.volume) == (
                "speaker",
                100,
                100,
            )
            quieter = await plugin.set_output_volume(volume=30)
            assert quieter.volume == speaker.volume == 30
            with pytest.raises(ToolError, match="no volume control"):
                await plugin.set_output_volume(change=-10, name="plain")
            with pytest.raises(ToolError, match="not both"):
                await plugin.set_output_volume(volume=10, change=10)

    asyncio.run(run())
