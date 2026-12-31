import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from cara.automations import AutomationSettings
from cara.automations.heartbeat import HeartbeatSettings
from cara.conversations import ConversationSettings
from cara.devices.camera import CameraSettings
from cara.devices.nodes import NodeSettings
from cara.home.hue import BeatSyncSettings
from cara.home.presence import PresenceSettings, room_sensors
from cara.llms import LlmSettings
from cara.situation import RoomId, RoomLabel, RoomSettings
from cara.tasks.codex import CodexSettings
from cara.tracing import TracingSettings
from cara.voice.openai_live import OpenAILiveSettings, VoiceEffect
from cara.voice.wake_word import WakeWordSettings
from cara.workspace.memory import DreamingSettings
from cara.workspace.skills import SkillReviewSettings

from .audio import AudioSettings

logger = logging.getLogger(__name__)


class CaraSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    language: (
        Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")]
        | None
    ) = None
    llms: LlmSettings = Field(default_factory=LlmSettings)
    audio: AudioSettings = Field(default_factory=AudioSettings)
    wake_word: WakeWordSettings = Field(default_factory=WakeWordSettings)
    openai_live: OpenAILiveSettings = Field(default_factory=OpenAILiveSettings)
    voice_effect: VoiceEffect | None = None
    nodes: NodeSettings = Field(default_factory=NodeSettings)
    rooms: Mapping[RoomLabel, RoomSettings] = Field(default_factory=dict)
    hue_beatsync: BeatSyncSettings | None = None
    presence: PresenceSettings = Field(default_factory=PresenceSettings)
    conversation: ConversationSettings = Field(default_factory=ConversationSettings)
    integrations: Mapping[str, JsonValue] = Field(default_factory=dict)
    automations: AutomationSettings = Field(default_factory=AutomationSettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    codex: CodexSettings = Field(default_factory=CodexSettings)
    dreaming: DreamingSettings = Field(default_factory=DreamingSettings)
    skill_review: SkillReviewSettings = Field(default_factory=SkillReviewSettings)
    camera: CameraSettings | None = Field(default_factory=CameraSettings)
    tracing: TracingSettings = Field(default_factory=TracingSettings)

    @model_validator(mode="after")
    def _check_nodes(self) -> Self:
        unlisted = self.audio.node_names - self.nodes.tokens.keys()
        if unlisted:
            raise ValueError(
                f"nodes without a token in nodes.tokens: {', '.join(sorted(unlisted))}"
            )
        return self

    @model_validator(mode="after")
    def _check_cameras(self) -> Self:
        local = self.nodes.local_name
        configured: set[str] = set()
        if self.camera is not None:
            configured.add(self.camera.name)
            configured.update(self.camera.additional)
            if self.openai_live.video and local in self.nodes.tokens:
                raise ValueError(f"Local camera node {local!r} is also a remote node")
        assigned: set[str] = set()
        for room_id, room in self.rooms.items():
            if (
                room.default_camera is not None
                and room.default_camera not in room.cameras
            ):
                raise ValueError(f"default_camera must be in cameras for {room_id!r}")
            for source in room.cameras:
                node, _, name = source.rpartition(".")
                known = node in self.nodes.tokens or (
                    node == local and name in configured
                )
                if not known or not name:
                    raise ValueError(f"Unknown camera source {source!r}")
                if source in assigned:
                    raise ValueError(f"Camera {source!r} assigned more than once")
                assigned.add(source)
        return self

    @model_validator(mode="after")
    def _check_sensors(self) -> Self:
        assigned: dict[str, str] = {}
        for sensor in room_sensors(self.rooms):
            if sensor.device in assigned:
                raise ValueError(
                    f"Sensor {sensor.device!r} assigned more than once "
                    f"({assigned[sensor.device]} and {sensor.room})"
                )
            assigned[sensor.device] = sensor.room
        return self

    @model_validator(mode="after")
    def _check_rooms(self) -> Self:
        if not self.rooms:
            if len(self.audio.inputs) > 1:
                raise ValueError("multiple microphones require room assignments")
            return self
        outputs = {output.name for output in self.audio.outputs}
        assigned: set[str] = set()
        for room_id, room in self.rooms.items():
            _check_room_outputs(room_id, room, outputs)
            for microphone in room.microphones_by_output:
                if microphone not in self.audio.inputs:
                    raise ValueError(
                        f"unknown microphone {microphone!r} in room {room_id!r}"
                    )
                if microphone in assigned:
                    raise ValueError(
                        f"microphone {microphone!r} assigned more than once"
                    )
                assigned.add(microphone)
        missing = self.audio.inputs.keys() - assigned
        if missing:
            raise ValueError(
                f"microphones without a room: {', '.join(sorted(missing))}"
            )
        return self


def load_settings(path: Path) -> CaraSettings:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return CaraSettings()
    return parse_settings(content)


def parse_settings(content: str) -> CaraSettings:
    data = yaml.safe_load(content)
    if data is None:
        return CaraSettings()
    if isinstance(data, dict):
        retired = _RETIRED_SECTIONS & data.keys()
        for section in retired:
            del data[section]
        if retired:
            listed = ", ".join(sorted(retired))
            logger.warning("Ignoring retired sections in cara.yml: %s", listed)
    return CaraSettings.model_validate(data)


_RETIRED_SECTIONS = frozenset(
    {
        "acknowledgements",
        "commands",
        "deepgram",
        "fast_path",
        "openai_transcription",
        "threads",
        "turn_taking",
    }
)


def _check_room_outputs(room_id: RoomId, room: RoomSettings, outputs: set[str]) -> None:
    if room.microphones and room.speech_output is None:
        raise ValueError(f"room {room_id!r} with a microphone needs speech_output")
    beside = [microphone.speech_output for microphone in room.microphones]
    for output in (room.speech_output, room.music_output, *beside):
        if output is not None and output not in outputs:
            raise ValueError(f"unknown audio output {output!r} in room {room_id!r}")
