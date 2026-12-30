from enum import StrEnum
from pathlib import Path
from typing import override

from harnessed import Plugin, PluginScope, hook

from cara.audio import AudioPlayback
from cara.voice.lifecycle import ListeningTimeoutWarning, VoiceOpening, WakeWordDetected

DEFAULT_SOUNDS_DIR = Path(__file__).parent / "sounds"


class Earcon(StrEnum):
    WAKE = "wake"
    LISTENING = "listening"
    SUCCESS = "success"
    ERROR = "error"
    SLEEP = "sleep"


class TimeoutSound(StrEnum):
    KIESEL_FEIN = "kiesel_fein"
    VELVET = "velvet"
    WOOD = "wood"
    GLASS = "glass"


class Earcons(Plugin):
    def __init__(
        self,
        *,
        sounds_dir: Path | None = None,
        timeout_sound: TimeoutSound | None = TimeoutSound.KIESEL_FEIN,
    ) -> None:
        super().__init__()
        self._sounds_dir = DEFAULT_SOUNDS_DIR if sounds_dir is None else sounds_dir
        self._playback: AudioPlayback | None = None
        self._wake_sound: bytes
        self._timeout_sound = timeout_sound
        self._warning_audio: bytes | None = None

    @override
    async def setup(self, scope: PluginScope) -> None:
        self._wake_sound = self._load(Earcon.WAKE)
        if self._timeout_sound is not None:
            self._warning_audio = self._load(self._timeout_sound)

    def _load(self, sound: Earcon | TimeoutSound) -> bytes:
        path = self._sounds_dir / f"{sound}.wav"
        if not path.is_file():
            path = DEFAULT_SOUNDS_DIR / path.name
        return path.read_bytes()

    @hook(VoiceOpening)
    def _open(self, event: VoiceOpening) -> None:
        self._playback = event.playback

    @hook(WakeWordDetected)
    async def _wake(self, _event: WakeWordDetected) -> None:
        if self._playback is not None:
            await self._playback.play(self._wake_sound)

    @hook(ListeningTimeoutWarning)
    async def _warn(self, _event: ListeningTimeoutWarning) -> None:
        if self._playback is not None and self._warning_audio is not None:
            await self._playback.play(self._warning_audio)
