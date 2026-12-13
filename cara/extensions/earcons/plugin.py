from enum import StrEnum
from pathlib import Path

from harnessed import Plugin, PluginScope, hook

from cara.audio import AudioPlayback
from cara.voice.lifecycle import VoiceOpening, WakeWordDetected

DEFAULT_SOUNDS_DIR = Path(__file__).parent / "sounds"


class Earcon(StrEnum):
    WAKE = "wake"
    LISTENING = "listening"
    SUCCESS = "success"
    ERROR = "error"
    SLEEP = "sleep"


class Earcons(Plugin):
    """Acknowledge the wake word with a locally cached sound."""

    def __init__(self, *, sounds_dir: Path | None = None) -> None:
        super().__init__()
        self._sounds_dir = DEFAULT_SOUNDS_DIR if sounds_dir is None else sounds_dir
        self._playback: AudioPlayback | None = None
        self._wake_sound: bytes

    async def setup(self, scope: PluginScope) -> None:
        wake_file = f"{Earcon.WAKE}.wav"
        wake_path = self._sounds_dir / wake_file
        if not wake_path.is_file():
            wake_path = DEFAULT_SOUNDS_DIR / wake_file
        self._wake_sound = wake_path.read_bytes()

    @hook(VoiceOpening)
    def _open(self, event: VoiceOpening) -> None:
        self._playback = event.playback

    @hook(WakeWordDetected)
    async def _wake(self, event: WakeWordDetected) -> None:
        if self._playback is not None:
            await self._playback.play(self._wake_sound)
