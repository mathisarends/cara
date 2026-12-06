import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import pytest
from doubles import RecordingAudioOutput
from harnessed import Plugin, hook
from harnessed.kernel import Scope
from pydantic import BaseModel, Field

from cara import AgentStarted
from cara.audio import MusicControl, OutputCommands, SwitchableOutput, VolumeControl
from cara.commands import (
    COMMAND_RECOGNITION,
    CollectCommands,
    Command,
    CommandRecognition,
    CommandResult,
    NoArguments,
)
from cara.extensions.phrase_commands import PhraseCommands
from cara.situation import VOICE_ORIGIN, RoomRouting, RoomSettings, VoiceOrigin


class _MusicSpeaker(RecordingAudioOutput, VolumeControl, MusicControl):
    def __init__(self, name: str, volume: int = 40) -> None:
        super().__init__(name)
        self.volume = volume
        self.music: list[str] = []

    async def get_volume(self) -> int:
        return self.volume

    async def set_volume(self, volume: int) -> None:
        self.volume = volume

    async def pause_music(self) -> None:
        self.music.append("pause")

    async def resume_music(self) -> None:
        self.music.append("resume")

    async def next_track(self) -> None:
        self.music.append("next")

    async def previous_track(self) -> None:
        self.music.append("previous")


class _HeatingArguments(BaseModel):
    degrees: int


class _Heating(Plugin):
    """A command of an integration that Cara ships no phrases for."""

    def __init__(self, set_to: list[int]) -> None:
        super().__init__()
        self._set_to = set_to

    @hook(CollectCommands)
    def _register(self, event: CollectCommands) -> None:
        command = Command(
            "heating.set", "Set the heating.", _HeatingArguments, self._set
        )
        event.add(command)

    async def _set(self, arguments: _HeatingArguments) -> CommandResult:
        self._set_to.append(arguments.degrees)
        return CommandResult(
            f"Set the heating to {arguments.degrees} degrees.",
            {"degrees": arguments.degrees},
        )


@asynccontextmanager
async def _recognition(
    language: str, pack_extension: Path, *plugins: Plugin
) -> AsyncGenerator[CommandRecognition]:
    phrase_commands = PhraseCommands(language, pack_extension)
    async with asyncio.timeout(5), Scope() as scope:
        await scope.install([phrase_commands, *plugins], strict=True)
        yield scope[COMMAND_RECOGNITION]


@pytest.mark.parametrize(
    ("language", "utterance", "volume", "music"),
    [
        ("de", "Mach mal bitte lauter.", 50, []),
        ("de", "Leiser!", 30, []),
        ("de", "Dreh die Musik deutlich leiser", 20, []),
        ("de", "Lautstärke auf zwanzig Prozent.", 20, []),
        ("de", "Stell die Lautstärke auf 65%", 65, []),
        ("de", "Nächster Song", 40, ["next"]),
        ("de", "Cara, Musik aus!", 40, ["pause"]),
        ("de", "Spiel weiter.", 40, ["resume"]),
        ("en", "Turn it down a bit, please.", 30, []),
        ("en", "Set the volume to thirty percent", 30, []),
        ("en", "Skip this song.", 40, ["next"]),
        ("en", "Previous track", 40, ["previous"]),
    ],
)
def test_shipped_phrases_steer_volume_and_music_without_a_reply(
    tmp_path: Path, language: str, utterance: str, volume: int, music: list[str]
) -> None:
    async def run() -> None:
        speaker = _MusicSpeaker("wohnzimmer")
        switchable_output = SwitchableOutput([speaker], "wohnzimmer")
        output_commands = OutputCommands(switchable_output)
        pack_extension = tmp_path / "commands.yml"
        async with (
            switchable_output,
            _recognition(language, pack_extension, output_commands) as recognize,
        ):
            command = await recognize(utterance)
            assert command is not None
            outcome = await command.run()

        assert (speaker.volume, speaker.music) == (volume, music)
        assert "wohnzimmer" in outcome.summary
        assert outcome.spoken is None

    asyncio.run(run())


class _BrightnessChange(BaseModel):
    change: int


class _BrightnessLevel(BaseModel):
    brightness: Annotated[int, Field(ge=1, le=100)]


class _Lights(Plugin):
    """The light commands as the Hue integration registers them."""

    def __init__(self, calls: list[tuple[str, int | None]]) -> None:
        super().__init__()
        self._calls = calls

    @hook(CollectCommands)
    def _register(self, event: CollectCommands) -> None:
        commands = (
            Command("light.on", "On.", NoArguments, self._turn_on),
            Command("light.off", "Off.", NoArguments, self._turn_off),
            Command("light.change", "Change.", _BrightnessChange, self._change),
            Command("light.set", "Set.", _BrightnessLevel, self._set),
        )
        for command in commands:
            event.add(command)

    async def _turn_on(self, arguments: NoArguments) -> CommandResult:
        self._calls.append(("on", None))
        return CommandResult("Switched on the lights.")

    async def _turn_off(self, arguments: NoArguments) -> CommandResult:
        self._calls.append(("off", None))
        return CommandResult("Switched off the lights.")

    async def _change(self, arguments: _BrightnessChange) -> CommandResult:
        self._calls.append(("change", arguments.change))
        brightness = 50 + arguments.change
        return CommandResult("Changed the lights.", {"brightness": brightness})

    async def _set(self, arguments: _BrightnessLevel) -> CommandResult:
        self._calls.append(("set", arguments.brightness))
        return CommandResult("Set the lights.", {"brightness": arguments.brightness})


@pytest.mark.parametrize(
    ("language", "utterance", "call"),
    [
        ("de", "Licht an.", ("on", None)),
        ("de", "Mach mal das Licht aus", ("off", None)),
        ("de", "Schalte die Lampen ein", ("on", None)),
        ("de", "Lichter ausschalten!", ("off", None)),
        ("de", "Heller", ("change", 10)),
        ("de", "Mach es ein bisschen dunkler.", ("change", -10)),
        ("de", "Das Licht viel heller", ("change", 20)),
        ("de", "Dimm das Licht", ("change", -10)),
        ("de", "Licht auf dreißig Prozent", ("set", 30)),
        ("de", "Stell die Helligkeit auf 80%", ("set", 80)),
        ("en", "Lights on.", ("on", None)),
        ("en", "Turn off the lights, please", ("off", None)),
        ("en", "Switch the lamp on", ("on", None)),
        ("en", "Lights out", ("off", None)),
        ("en", "Brighter", ("change", 10)),
        ("en", "Make it a lot dimmer.", ("change", -20)),
        ("en", "Turn the lights down a bit", ("change", -10)),
        ("en", "Set the lights to fifty percent", ("set", 50)),
        ("en", "Brightness 20%", ("set", 20)),
        # Zero brightness is switching off, and Cara says so.
        ("en", "Set the lights to zero percent", ("off", None)),
        ("de", "Helligkeit auf 0", ("off", None)),
    ],
)
def test_shipped_phrases_switch_and_dim_the_lights(
    tmp_path: Path, language: str, utterance: str, call: tuple[str, int | None]
) -> None:
    async def run() -> None:
        calls: list[tuple[str, int | None]] = []
        speaker = _MusicSpeaker("wohnzimmer")
        switchable_output = SwitchableOutput([speaker], "wohnzimmer")
        output_commands = OutputCommands(switchable_output)
        lights = _Lights(calls)
        pack_extension = tmp_path / "commands.yml"
        async with (
            switchable_output,
            _recognition(
                language, pack_extension, output_commands, lights
            ) as recognize,
        ):
            command = await recognize(utterance)
            assert command is not None
            outcome = await command.run()

        assert calls == [call]
        # Every light command confirms itself aloud, without the model.
        assert outcome.spoken is not None
        # The music output is left alone.
        assert (speaker.volume, speaker.music) == (40, [])

    asyncio.run(run())


@pytest.mark.parametrize(
    "utterance",
    [
        # A command inside a longer request is the model's to understand.
        "Mach lauter, wenn der Timer abläuft.",
        "Mach nicht lauter.",
        # Said like the command, but no volume the command accepts.
        "Lautstärke auf 250",
        "Lautstärke auf 3.5",
        "Wie laut ist es gerade?",
        "",
    ],
)
def test_only_a_whole_utterance_with_valid_values_is_a_command(
    tmp_path: Path, utterance: str
) -> None:
    async def run() -> None:
        speaker = _MusicSpeaker("wohnzimmer")
        switchable_output = SwitchableOutput([speaker], "wohnzimmer")
        output_commands = OutputCommands(switchable_output)
        pack_extension = tmp_path / "commands.yml"
        async with _recognition("de", pack_extension, output_commands) as recognize:
            assert await recognize(utterance) is None

    asyncio.run(run())


def test_commands_act_on_the_music_output_of_the_room_the_user_speaks_from() -> None:
    async def run() -> None:
        desk = RecordingAudioOutput("desk")
        sonos = _MusicSpeaker("sonos")
        switchable_output = SwitchableOutput([desk, sonos], "desk")
        rooms = {
            "living": RoomSettings(
                name="Living room", speech_output="desk", music_output="sonos"
            ),
            "office": RoomSettings(name="Office", speech_output="desk"),
        }
        room_routing = RoomRouting(
            rooms, default_output="desk", select_output=switchable_output.select
        )
        output_commands = OutputCommands(switchable_output, room_routing=room_routing)
        missing = Path("no-extension.yml")
        async with (
            switchable_output,
            _recognition("en", missing, output_commands) as recognize,
        ):
            louder = await recognize("louder")
            assert louder is not None
            token = VOICE_ORIGIN.set(VoiceOrigin("living"))
            try:
                await louder.run()
            finally:
                VOICE_ORIGIN.reset(token)
            assert sonos.volume == 50

            # The office plays music through the desk speaker, which has no volume.
            token = VOICE_ORIGIN.set(VoiceOrigin("office"))
            try:
                with pytest.raises(LookupError, match="desk has no volume control"):
                    await louder.run()
            finally:
                VOICE_ORIGIN.reset(token)

    asyncio.run(run())


def test_the_users_file_adds_commands_and_replaces_shipped_phrases(
    tmp_path: Path,
) -> None:
    pack_extension = tmp_path / "commands.de.yml"
    pack_extension.write_text(
        """
commands:
  heating.set:
    phrases: ["(stell )?(die )?heizung auf {degrees}( grad)?"]
    reply: "Die Heizung steht auf {degrees} Grad."
  volume.change:
    phrases:
      - phrase: mehr krach
        arguments: {change: 30}
""",
        encoding="utf-8",
    )

    async def run() -> None:
        set_to: list[int] = []
        heating = _Heating(set_to)
        speaker = _MusicSpeaker("wohnzimmer")
        switchable_output = SwitchableOutput([speaker], "wohnzimmer")
        output_commands = OutputCommands(switchable_output)
        async with (
            switchable_output,
            _recognition("de", pack_extension, heating, output_commands) as recognize,
        ):
            warmer = await recognize("Stell die Heizung bitte auf zwanzig Grad.")
            assert warmer is not None
            outcome = await warmer.run()
            assert set_to == [20]
            assert outcome.summary == "Set the heating to 20 degrees."
            assert outcome.spoken == "Die Heizung steht auf 20 Grad."

            # The list of the user's file replaces the shipped one.
            assert await recognize("lauter") is None
            noise = await recognize("Mehr Krach!")
            assert noise is not None
            await noise.run()
            assert speaker.volume == 70
            # Shipped commands the file does not name keep their phrases.
            assert await recognize("Nächster Song") is not None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("phrases", "problem"),
    [
        ('["heizung auf {celsius}"]', "does not take: celsius"),
        ("[heizung an]", "needs: degrees"),
        ('["heizung (auf {degrees}"]', "is not valid"),
    ],
)
def test_a_phrase_that_does_not_fit_its_command_stops_the_start(
    tmp_path: Path, phrases: str, problem: str
) -> None:
    pack_extension = tmp_path / "commands.de.yml"
    pack_extension.write_text(
        f"commands:\n  heating.set:\n    phrases: {phrases}\n", encoding="utf-8"
    )

    async def run() -> None:
        heating = _Heating([])
        phrase_commands = PhraseCommands("de", pack_extension)
        async with asyncio.timeout(5), Scope() as scope:
            await scope.install([phrase_commands, heating], strict=True)
            started = AgentStarted()
            with pytest.raises(ValueError, match=problem):
                await scope.dispatch(started)

    asyncio.run(run())
