import logging
from pathlib import Path

from harnessed import Plugin, PluginScope, hook

from cara.core.speech.ports import SPEAKER_RECOGNITION
from cara.core.voice.lifecycle import UserSpeechEnded
from cara.extensions.speakers.recognizer import LocalSpeakerRecognizer

logger = logging.getLogger(__name__)


class SpeakerIdentification(Plugin):
    def __init__(self, directory: Path) -> None:
        super().__init__()
        self._directory = directory

    async def setup(self, scope: PluginScope) -> None:
        recognizer = LocalSpeakerRecognizer(self._directory)
        scope.provide(SPEAKER_RECOGNITION, recognizer)

    @hook(UserSpeechEnded)
    def _report(self, event: UserSpeechEnded) -> None:
        if event.speaker is not None:
            logger.info(
                "Speaker for turn %s: %s",
                event.turn_id,
                event.speaker.name or "unknown",
            )
