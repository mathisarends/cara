import asyncio

import pytest
from doubles import RecordingAudioOutput, settle
from harnessed.testing import mount_plugin
from harnessed.tools import ToolError

from cara.audio import OutputSwitching, SwitchableOutput, VolumeControl


class _VolumeOutput(RecordingAudioOutput, VolumeControl):
    def __init__(self, name: str, volume: int) -> None:
        super().__init__(name)
        self.volume = volume

    async def get_volume(self) -> int:
        return self.volume

    async def set_volume(self, volume: int) -> None:
        self.volume = volume


def test_a_switch_lets_current_playback_finish_and_moves_the_next_one():
    desk = RecordingAudioOutput("desk")
    living_room = RecordingAudioOutput("living-room")

    async def run() -> None:
        switchable_output = SwitchableOutput((desk, living_room), "desk")
        async with switchable_output:
            assert (desk.connect_calls, living_room.connect_calls) == (1, 0)
            await switchable_output.start(sample_rate=16_000, channels=1)
            await switchable_output.select("living-room")
            await switchable_output.play_chunk(b"first")

            await switchable_output.start(sample_rate=16_000, channels=1)
            await switchable_output.play_chunk(b"second")

            assert desk.chunks == [b"first"]
            assert desk.stop_calls == 1
            assert living_room.chunks == [b"second"]
        assert (desk.disconnect_calls, living_room.disconnect_calls) == (1, 1)

    asyncio.run(run())


def test_a_move_takes_the_unplayed_rest_of_the_speech_to_the_next_speaker():
    desk = RecordingAudioOutput("desk")
    living_room = RecordingAudioOutput("living-room")
    first, second, third, fourth = (bytes([value, 0]) * 16_000 for value in range(4))
    now = 0.0

    async def run() -> None:
        nonlocal now
        switchable_output = SwitchableOutput(
            (desk, living_room), "desk", clock=lambda: now
        )
        async with switchable_output:
            await switchable_output.start(sample_rate=16_000, channels=1)
            for second_of_speech in (first, second, third):
                await switchable_output.play_chunk(second_of_speech)
            await settle()
            now = 2.5
            await switchable_output.move("living-room")
            await switchable_output.play_chunk(fourth)
            await switchable_output.finish_response()

        assert desk.stop_calls == 1
        assert living_room.start_formats == [(16_000, 1)]
        assert b"".join(living_room.chunks) == second[16_000:] + third + fourth
        assert (desk.finish_calls, living_room.finish_calls) == (0, 1)

    asyncio.run(run())


def test_a_move_ends_the_wait_for_a_speaker_that_is_still_playing_out():
    desk = _SlowlyFinishingOutput("desk")
    living_room = RecordingAudioOutput("living-room")

    async def run() -> None:
        switchable_output = SwitchableOutput((desk, living_room), "desk")
        async with switchable_output:
            await switchable_output.start(sample_rate=16_000, channels=1)
            await switchable_output.play_chunk(b"speech")
            finishing = asyncio.create_task(switchable_output.finish_response())
            await settle()
            await switchable_output.move("living-room")
            async with asyncio.timeout(1):
                await finishing

        assert living_room.chunks == [b"speech"]
        assert living_room.finish_calls == 1

    asyncio.run(run())


class _SlowlyFinishingOutput(RecordingAudioOutput):
    async def finish_response(self) -> None:
        await asyncio.Event().wait()


def test_a_speaker_that_fails_to_connect_keeps_the_selection():
    desk = RecordingAudioOutput("desk")
    sonos = RecordingAudioOutput("sonos")
    sonos.connect_error = ConnectionError("unreachable")

    async def run() -> None:
        switchable_output = SwitchableOutput((desk, sonos), "desk")
        async with switchable_output:
            with pytest.raises(KeyError):
                await switchable_output.select("kitchen")
            with pytest.raises(ConnectionError):
                await switchable_output.select("sonos")
            assert switchable_output.selected.name == "desk"

            sonos.connect_error = None
            await switchable_output.select("sonos")
            assert switchable_output.selected.name == "sonos"
        assert sonos.disconnect_calls == 1

    asyncio.run(run())


def test_listening_ducks_the_music_output_beside_another_speech_output():
    speakerphone = RecordingAudioOutput("space")
    sonos = RecordingAudioOutput("sonos")

    async def run() -> None:
        switchable_output = SwitchableOutput((speakerphone, sonos), "space")
        async with switchable_output:
            await switchable_output.select("space", "sonos")
            async with switchable_output.duck_while_listening():
                assert (speakerphone.ducked, sonos.ducked) == (True, True)
            assert (speakerphone.ducked, sonos.ducked) == (False, False)

    asyncio.run(run())


def test_an_unreachable_music_output_does_not_keep_the_user_from_being_heard():
    speakerphone = RecordingAudioOutput("space")
    sonos = RecordingAudioOutput("sonos")
    sonos.connect_error = ConnectionError("unreachable")

    async def run() -> None:
        switchable_output = SwitchableOutput((speakerphone, sonos), "space")
        async with switchable_output:
            await switchable_output.select("space", "sonos")
            async with switchable_output.duck_while_listening():
                assert (speakerphone.ducked, sonos.ducked) == (True, False)

    asyncio.run(run())


def test_volume_changes_are_relative_or_absolute_and_stay_in_range():
    speaker = _VolumeOutput("speaker", volume=85)
    plain = RecordingAudioOutput("plain")

    async def run() -> None:
        switchable_output = SwitchableOutput((speaker, plain), "speaker")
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
