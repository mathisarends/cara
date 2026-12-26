from pathlib import Path

from harnessed import Plugin, PluginScope

from cara.speech import SPEAKER_RECOGNITION

from .recognizer import LocalSpeakerRecognizer


class SpeakerIdentification(Plugin):
    def __init__(self, directory: Path) -> None:
        super().__init__()
        self._directory = directory

    async def setup(self, scope: PluginScope) -> None:
        recognizer = LocalSpeakerRecognizer(self._directory)
        scope.provide(SPEAKER_RECOGNITION, recognizer)
