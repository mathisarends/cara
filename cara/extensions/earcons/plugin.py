from enum import StrEnum
from pathlib import Path

from harnessed import Plugin, PluginScope, hook

from cara.audio import AudioPlayback
from cara.voice.lifecycle.events import (
    AssistantTurnStarted,
    SessionStopped,
    VoiceConversationEnded,
    VoiceOpening,
    WakeWordDetected,
)

DEFAULT_SOUNDS_DIR = Path(__file__).parent / "sounds"


class Earcon(StrEnum):
    WAKE = "wake"
    LISTENING = "listening"
    SUCCESS = "success"
    ERROR = "error"
    SLEEP = "sleep"


class Earcons(Plugin):
    """Adds earcons to the agent lifecycle through the integration API."""

    def __init__(self, *, sounds_dir: Path | None = None) -> None:
        super().__init__()
        self._sounds_dir = DEFAULT_SOUNDS_DIR if sounds_dir is None else sounds_dir
        self._playback: AudioPlayback | None = None
        self._earcons: dict[Earcon, bytes] = {}

    async def setup(self, scope: PluginScope) -> None:
        self._earcons = {
            earcon: (self._sounds_dir / f"{earcon}.wav").read_bytes()
            for earcon in Earcon
        }

    @hook(VoiceOpening)
    def _open(self, event: VoiceOpening) -> None:
        self._playback = event.playback

    @hook(WakeWordDetected)
    async def _wake(self, event: WakeWordDetected) -> None:
        if self._playback is not None:
            await self._playback.play(self._earcons[Earcon.WAKE])

    @hook(AssistantTurnStarted)
    async def _respond(self, event: AssistantTurnStarted) -> None:
        if self._playback is not None:
            await self._playback.play(self._earcons[Earcon.SUCCESS])

    @hook(VoiceConversationEnded, SessionStopped)
    async def _sleep(self, event: VoiceConversationEnded | SessionStopped) -> None:
        if self._playback is not None:
            await self._playback.play(self._earcons[Earcon.SLEEP])
