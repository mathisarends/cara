"""What a node and Cara's hub send each other over their one WebSocket.

Control messages are JSON text frames; audio travels in binary frames. A node
sends its microphone audio as frames of one echo confidence byte followed by
PCM in ``MICROPHONE_FORMAT``. The hub sends speech as bare PCM in the format
the preceding ``speaker.start`` named.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from cara.audio import AudioFormat

# What Cara's speech recognition takes, so no node has to describe its audio.
MICROPHONE_FORMAT = AudioFormat(sample_rate=16_000, channels=1)

_MAX_CONFIDENCE_BYTE = 255


class NodeCapability(StrEnum):
    MICROPHONE = "microphone"
    SPEAKER = "speaker"


class _Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Hello(_Message):
    """The first message of a node: which devices it brings."""

    type: Literal["hello"] = "hello"
    capabilities: frozenset[NodeCapability]


class SpeakerPlaying(_Message):
    """The first audio of ``stream`` reached the node's speaker."""

    type: Literal["speaker.playing"] = "speaker.playing"
    stream: int


class SpeakerFinished(_Message):
    """The node's speaker played ``stream`` to its end."""

    type: Literal["speaker.finished"] = "speaker.finished"
    stream: int


class SpeakerStart(_Message):
    """A response begins; the binary frames up to ``speaker.finish`` are its audio."""

    type: Literal["speaker.start"] = "speaker.start"
    stream: int
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    # Percent of the speaker's full volume.
    volume: int = Field(ge=0, le=100)


class SpeakerFinish(_Message):
    """No more audio follows for ``stream``; play out what is buffered."""

    type: Literal["speaker.finish"] = "speaker.finish"
    stream: int


class SpeakerClear(_Message):
    """Stop playing and drop what is buffered, as when the user interrupts."""

    type: Literal["speaker.clear"] = "speaker.clear"


class SpeakerVolume(_Message):
    type: Literal["speaker.volume"] = "speaker.volume"
    volume: int = Field(ge=0, le=100)


type NodeMessage = Annotated[
    Hello | SpeakerPlaying | SpeakerFinished, Field(discriminator="type")
]
type HubMessage = Annotated[
    SpeakerStart | SpeakerFinish | SpeakerClear | SpeakerVolume,
    Field(discriminator="type"),
]

_NODE_MESSAGES: TypeAdapter[NodeMessage] = TypeAdapter(NodeMessage)
_HUB_MESSAGES: TypeAdapter[HubMessage] = TypeAdapter(HubMessage)


@dataclass(frozen=True, slots=True)
class MicrophoneFrame:
    pcm: bytes
    # The share of the node's own playback in this audio, in 0..1.
    echo_confidence: float = 0.0


def parse_node_message(text: str) -> NodeMessage:
    """Read a message a node sent. Raises ``ValidationError`` for anything else."""
    return _NODE_MESSAGES.validate_json(text)


def parse_hub_message(text: str) -> HubMessage:
    """Read a message the hub sent. Raises ``ValidationError`` for anything else."""
    return _HUB_MESSAGES.validate_json(text)


def encode_microphone_frame(frame: MicrophoneFrame) -> bytes:
    confidence = min(1.0, max(0.0, frame.echo_confidence))
    header = round(confidence * _MAX_CONFIDENCE_BYTE)
    return bytes((header,)) + frame.pcm


def decode_microphone_frame(data: bytes) -> MicrophoneFrame:
    if not data:
        raise ValueError("A microphone frame needs its echo confidence byte")
    return MicrophoneFrame(data[1:], data[0] / _MAX_CONFIDENCE_BYTE)
