from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from cara.audio import AudioFormat
from cara.devices import DeviceName

MICROPHONE_FORMAT = AudioFormat(sample_rate=16_000, channels=1)

_MAX_CONFIDENCE_BYTE = 255


class NodeCapability(StrEnum):
    MICROPHONE = "microphone"
    SPEAKER = "speaker"


class MessageType(StrEnum):
    HELLO = "hello"
    DEVICES_IN_USE = "devices.in_use"
    CAMERA_START = "camera.start"
    CAMERA_NEXT = "camera.next"
    CAMERA_STOP = "camera.stop"
    CAMERA_FRAME = "camera.frame"
    CAMERA_CLOSED = "camera.closed"
    SPEAKER_PLAYING = "speaker.playing"
    SPEAKER_FINISHED = "speaker.finished"
    SPEAKER_START = "speaker.start"
    SPEAKER_FINISH = "speaker.finish"
    SPEAKER_CLEAR = "speaker.clear"
    SPEAKER_VOLUME = "speaker.volume"


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Hello(_Message):
    """The first message of a node: which devices it brings."""

    type: Literal[MessageType.HELLO] = MessageType.HELLO
    capabilities: frozenset[NodeCapability]
    cameras: Mapping[DeviceName, Annotated[str, Field(max_length=200)]] = Field(
        default_factory=dict
    )


class DevicesInUse(_Message):
    """The hardware behind the node's audio, sent again whenever it changes."""

    type: Literal[MessageType.DEVICES_IN_USE] = MessageType.DEVICES_IN_USE
    microphone: str | None = None
    speaker: str | None = None


class CameraStart(_Message):
    type: Literal[MessageType.CAMERA_START] = MessageType.CAMERA_START
    stream: UUID
    camera: DeviceName


class CameraNext(_Message):
    type: Literal[MessageType.CAMERA_NEXT] = MessageType.CAMERA_NEXT
    stream: UUID


class CameraStop(_Message):
    type: Literal[MessageType.CAMERA_STOP] = MessageType.CAMERA_STOP
    stream: UUID


class CameraFrame(_Message):
    type: Literal[MessageType.CAMERA_FRAME] = MessageType.CAMERA_FRAME
    stream: UUID
    jpeg: str


class CameraClosed(_Message):
    type: Literal[MessageType.CAMERA_CLOSED] = MessageType.CAMERA_CLOSED
    stream: UUID


class SpeakerPlaying(_Message):
    """The first audio of ``stream`` reached the node's speaker."""

    type: Literal[MessageType.SPEAKER_PLAYING] = MessageType.SPEAKER_PLAYING
    stream: int


class SpeakerFinished(_Message):
    """The node's speaker played ``stream`` to its end."""

    type: Literal[MessageType.SPEAKER_FINISHED] = MessageType.SPEAKER_FINISHED
    stream: int


class SpeakerStart(_Message):
    """A response begins; the binary frames up to ``speaker.finish`` are its audio."""

    type: Literal[MessageType.SPEAKER_START] = MessageType.SPEAKER_START
    stream: int
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    volume: int = Field(ge=0, le=100)


class SpeakerFinish(_Message):
    """No more audio follows for ``stream``; play out what is buffered."""

    type: Literal[MessageType.SPEAKER_FINISH] = MessageType.SPEAKER_FINISH
    stream: int


class SpeakerClear(_Message):
    """Stop playing and drop what is buffered, as when the user interrupts."""

    type: Literal[MessageType.SPEAKER_CLEAR] = MessageType.SPEAKER_CLEAR


class SpeakerVolume(_Message):
    type: Literal[MessageType.SPEAKER_VOLUME] = MessageType.SPEAKER_VOLUME
    volume: int = Field(ge=0, le=100)


type NodeMessage = Annotated[
    Hello
    | DevicesInUse
    | SpeakerPlaying
    | SpeakerFinished
    | CameraFrame
    | CameraClosed,
    Field(discriminator="type"),
]
type HubMessage = Annotated[
    SpeakerStart
    | SpeakerFinish
    | SpeakerClear
    | SpeakerVolume
    | CameraStart
    | CameraNext
    | CameraStop,
    Field(discriminator="type"),
]

_NODE_MESSAGES_ADAPTER: TypeAdapter[NodeMessage] = TypeAdapter(NodeMessage)
_HUB_MESSAGES_ADAPTER: TypeAdapter[HubMessage] = TypeAdapter(HubMessage)


@dataclass(frozen=True, slots=True)
class MicrophoneFrame:
    pcm: bytes
    echo_confidence: float = 0.0


def parse_node_message(text: str) -> NodeMessage:
    return _NODE_MESSAGES_ADAPTER.validate_json(text)


def parse_hub_message(text: str) -> HubMessage:
    return _HUB_MESSAGES_ADAPTER.validate_json(text)


def encode_microphone_frame(frame: MicrophoneFrame) -> bytes:
    confidence = min(1.0, max(0.0, frame.echo_confidence))
    header = round(confidence * _MAX_CONFIDENCE_BYTE)
    return bytes((header,)) + frame.pcm


def decode_microphone_frame(data: bytes) -> MicrophoneFrame:
    if not data:
        raise ValueError("A microphone frame needs its echo confidence byte")
    return MicrophoneFrame(data[1:], data[0] / _MAX_CONFIDENCE_BYTE)
