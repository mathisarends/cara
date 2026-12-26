from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from cara.extensions.acknowledgements import AcknowledgementSettings
from cara.extensions.automations import AutomationSettings
from cara.extensions.camera import CameraSettings
from cara.extensions.codex import CodexSettings
from cara.extensions.deepgram import DeepgramSettings
from cara.extensions.heartbeat import HeartbeatSettings
from cara.extensions.hue import BeatSyncSettings
from cara.extensions.listening_history import ListeningSettings
from cara.extensions.memory import DreamingSettings
from cara.extensions.nodes import NodeSettings
from cara.extensions.openai_live import OpenAILiveSettings
from cara.extensions.openai_transcription import OpenAITranscriptionSettings
from cara.extensions.presence import PresenceSettings, room_sensors
from cara.extensions.skills import SkillReviewSettings
from cara.extensions.tracing import TracingSettings
from cara.extensions.voice_recordings import VoiceRecordingSettings
from cara.extensions.wake_word import WakeWordSettings
from cara.llms import LlmSettings
from cara.situation import RoomId, RoomLabel, RoomSettings
from cara.speech import VoiceEffect
from cara.threads import ThreadSettings
from cara.voice import CommandRule, TurnTakingSettings

from .audio import AudioSettings
from .fast_path import FastPathSettings


class CaraSettings(BaseModel):
    """Options a user sets in ``cara.yml``; every section has working defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    language: (
        Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")]
        | None
    ) = None
    llms: LlmSettings = Field(default_factory=LlmSettings)
    acknowledgements: AcknowledgementSettings | None = Field(
        default_factory=AcknowledgementSettings
    )
    audio: AudioSettings = Field(default_factory=AudioSettings)
    turn_taking: TurnTakingSettings = Field(default_factory=TurnTakingSettings)
    fast_path: FastPathSettings | None = Field(default_factory=FastPathSettings)
    wake_word: WakeWordSettings = Field(default_factory=WakeWordSettings)
    deepgram: DeepgramSettings = Field(default_factory=DeepgramSettings)
    openai_live: OpenAILiveSettings | None = None
    openai_transcription: OpenAITranscriptionSettings | None = None
    voice_effect: VoiceEffect | None = None
    nodes: NodeSettings = Field(default_factory=NodeSettings)
    rooms: Mapping[RoomLabel, RoomSettings] = Field(default_factory=dict)
    hue_beatsync: BeatSyncSettings | None = None
    presence: PresenceSettings = Field(default_factory=PresenceSettings)
    threads: ThreadSettings = Field(default_factory=ThreadSettings)
    automations: AutomationSettings = Field(default_factory=AutomationSettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    codex: CodexSettings = Field(default_factory=CodexSettings)
    dreaming: DreamingSettings = Field(default_factory=DreamingSettings)
    skill_review: SkillReviewSettings = Field(default_factory=SkillReviewSettings)
    camera: CameraSettings | None = Field(default_factory=CameraSettings)
    listening_history: ListeningSettings = Field(default_factory=ListeningSettings)
    voice_recordings: VoiceRecordingSettings = Field(
        default_factory=VoiceRecordingSettings
    )
    tracing: TracingSettings = Field(default_factory=TracingSettings)

    @property
    def command_rules(self) -> tuple[CommandRule, ...]:
        return self.fast_path.enabled_rules() if self.fast_path is not None else ()

    @model_validator(mode="after")
    def _check_voice_backend(self) -> Self:
        if self.openai_live is not None and self.openai_transcription is not None:
            raise ValueError("Choose either openai_live or openai_transcription")
        return self

    @model_validator(mode="after")
    def _check_command_rooms(self) -> Self:
        for rule in self.command_rules:
            if rule.room is not None and rule.room not in self.rooms:
                raise ValueError(f"Unknown fast_path room {rule.room!r}")
        return self

    @model_validator(mode="after")
    def _check_quick_models(self) -> Self:
        acknowledgements = self.acknowledgements
        if acknowledgements is None:
            return self
        self.llms.check_quick_model(
            acknowledgements.model, "acknowledgements", acknowledgements.service_tier
        )
        return self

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
            video = self.openai_live is not None and self.openai_live.video
            if video and local in self.nodes.tokens:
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
            for microphone in room.microphones:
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
        data.pop("commands", None)
    return CaraSettings.model_validate(data)


def _check_room_outputs(room_id: RoomId, room: RoomSettings, outputs: set[str]) -> None:
    if room.microphones and room.speech_output is None:
        raise ValueError(f"room {room_id!r} with a microphone needs speech_output")
    for output in (room.speech_output, room.music_output):
        if output is not None and output not in outputs:
            raise ValueError(f"unknown audio output {output!r} in room {room_id!r}")
