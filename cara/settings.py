from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .extensions.acknowledgement_clips import (
    ClipPhrases,
    packaged_languages,
    packaged_phrases,
)
from .extensions.automations import AutomationSettings
from .extensions.camera import CameraSettings
from .extensions.codex import CodexSettings
from .extensions.deepgram import DeepgramSettings
from .extensions.listening_history import ListeningSettings
from .extensions.local_audio import LocalOutputSettings
from .extensions.memory import DreamingSettings
from .extensions.nodes import NodeSettings, NodeSpeakerSettings
from .extensions.skills import SkillReviewSettings
from .extensions.sonos import SonosSettings
from .extensions.thread_continuation import ThreadContinuationSettings
from .extensions.tracing import TracingSettings
from .extensions.voice_recordings import VoiceRecordingSettings
from .extensions.wake_word import WakeWordSettings
from .llms import LlmSettings
from .situation import RoomLabel, RoomSettings
from .speech import VoiceEffect
from .threads import ThreadSettings
from .voice import TurnTakingSettings

type AnyAudioOutputSettings = Annotated[
    LocalOutputSettings | SonosSettings | NodeSpeakerSettings,
    Field(discriminator="type"),
]
type BargeInStrategy = Literal["speech", "wake_word"]
# How Cara acknowledges a request: phrased has a model write a sentence for it,
# clips has a model sort it and plays a stock phrase synthesized ahead of time.
type AcknowledgementStyle = Literal["phrased", "clips"]
# A microphone of this host by PortAudio input device index, null for the
# host default, or "node" for the microphone of the node with the same name.
type MicrophoneSource = (
    Annotated[int, Field(ge=0, strict=True)] | Literal["node"] | None
)


class AcknowledgementSettings(BaseModel):
    """What Cara says while she works on a request, before her answer.

    ``model`` is a listed model that accepts the reasoning effort none.
    ``phrases`` replaces the stock phrases of the clips style, which otherwise
    come with Cara for her reply language. Without a ``style``, Cara plays
    clips wherever she has phrases and phrases a sentence elsewhere.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    style: AcknowledgementStyle | None = None
    model: str = "gpt-6-luna"
    phrases: ClipPhrases | None = None

    def style_for(self, language: str | None) -> AcknowledgementStyle:
        """The style Cara acknowledges with when she replies in ``language``."""
        if self.style is not None:
            return self.style
        if self.phrases is not None or packaged_phrases(language) is not None:
            return "clips"
        return "phrased"

    @model_validator(mode="after")
    def _check_phrases(self) -> Self:
        if self.phrases is not None and self.style == "phrased":
            raise ValueError("acknowledgement phrases need the clips style")
        return self


class AudioSettings(BaseModel):
    """The outputs Cara can speak through and the one she starts with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str = "local"
    inputs: Annotated[
        dict[RoomLabel, MicrophoneSource],
        Field(min_length=1),
    ] = Field(default_factory=lambda: {"local": None})
    outputs: Annotated[tuple[AnyAudioOutputSettings, ...], Field(min_length=1)] = (
        LocalOutputSettings(),
    )
    # What interrupts Cara while she speaks. Speech needs a microphone whose
    # echo of her own voice can be cancelled; the wake word works with any.
    barge_in: BargeInStrategy = "speech"

    @property
    def music_devices(self) -> dict[str, str]:
        """How Cara finds each output when she plays music on it, by name."""
        return {output.name: output.music_device for output in self.outputs}

    @property
    def node_names(self) -> set[str]:
        """The nodes whose microphone or speaker Cara uses."""
        microphones = {name for name, source in self.inputs.items() if source == "node"}
        speakers = {
            output.name
            for output in self.outputs
            if isinstance(output, NodeSpeakerSettings)
        }
        return microphones | speakers

    @model_validator(mode="after")
    def _check_names(self) -> Self:
        local_inputs = [source for source in self.inputs.values() if source != "node"]
        if len(set(local_inputs)) != len(local_inputs):
            raise ValueError("audio input device indices must be unique")
        names = [output.name for output in self.outputs]
        duplicates = {name for name in names if names.count(name) > 1}
        if duplicates:
            listed = ", ".join(sorted(duplicates))
            raise ValueError(f"output names must be unique: {listed}")
        if self.default not in names:
            raise ValueError(
                f"default {self.default!r} is not a listed output: {', '.join(names)}"
            )
        return self


class CaraSettings(BaseModel):
    """Options a user sets in ``cara.yml``; every section has working defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    language: (
        Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")]
        | None
    ) = None
    llms: LlmSettings = Field(default_factory=LlmSettings)
    # None acknowledges only corrections, with the model Cara runs on.
    acknowledgements: AcknowledgementSettings | None = Field(
        default_factory=AcknowledgementSettings
    )
    audio: AudioSettings = Field(default_factory=AudioSettings)
    turn_taking: TurnTakingSettings = Field(default_factory=TurnTakingSettings)
    wake_word: WakeWordSettings = Field(default_factory=WakeWordSettings)
    deepgram: DeepgramSettings = Field(default_factory=DeepgramSettings)
    # A sound laid over the synthesized voice; None leaves the voice plain.
    voice_effect: VoiceEffect | None = None
    nodes: NodeSettings = Field(default_factory=NodeSettings)
    rooms: dict[RoomLabel, RoomSettings] = Field(default_factory=dict)
    threads: ThreadSettings = Field(default_factory=ThreadSettings)
    # None leaves the choice of thread to the time limits in threads.
    thread_continuation: ThreadContinuationSettings | None = None
    automations: AutomationSettings = Field(default_factory=AutomationSettings)
    codex: CodexSettings = Field(default_factory=CodexSettings)
    dreaming: DreamingSettings = Field(default_factory=DreamingSettings)
    skill_review: SkillReviewSettings = Field(default_factory=SkillReviewSettings)
    camera: CameraSettings = Field(default_factory=CameraSettings)
    listening_history: ListeningSettings = Field(default_factory=ListeningSettings)
    voice_recordings: VoiceRecordingSettings = Field(
        default_factory=VoiceRecordingSettings
    )
    tracing: TracingSettings = Field(default_factory=TracingSettings)

    @model_validator(mode="after")
    def _check_quick_models(self) -> Self:
        acknowledgements = self.acknowledgements
        if acknowledgements is not None:
            self.llms.check_quick_model(acknowledgements.model, "acknowledgements")
            if (
                acknowledgements.style == "clips"
                and acknowledgements.phrases is None
                and packaged_phrases(self.language) is None
            ):
                languages = ", ".join(packaged_languages())
                raise ValueError(
                    "Cara has no stock phrases for the reply language "
                    f"{self.language!r}; set language to one of {languages}, "
                    "or list acknowledgements.phrases"
                )
        thread_continuation = self.thread_continuation
        if thread_continuation is not None:
            self.llms.check_quick_model(
                thread_continuation.model, "thread_continuation"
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
    def _check_rooms(self) -> Self:
        if not self.rooms:
            if len(self.audio.inputs) > 1:
                raise ValueError("multiple microphones require room assignments")
            return self
        assigned: set[str] = set()
        outputs = {output.name for output in self.audio.outputs}
        for room_id, room in self.rooms.items():
            if room.microphones and room.speech_output is None:
                raise ValueError(
                    f"room {room_id!r} with a microphone needs speech_output"
                )
            for output in (room.speech_output, room.music_output):
                if output is not None and output not in outputs:
                    raise ValueError(
                        f"unknown audio output {output!r} in room {room_id!r}"
                    )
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
    """Read and validate ``cara.yml``. A missing or empty file yields the defaults."""
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return CaraSettings()
    return parse_settings(content)


def parse_settings(content: str) -> CaraSettings:
    """Validate the text of ``cara.yml``. Empty text yields the defaults."""
    data = yaml.safe_load(content)
    if data is None:
        return CaraSettings()
    return CaraSettings.model_validate(data)
