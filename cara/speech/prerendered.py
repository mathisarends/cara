from typing import Self


class PrerenderedPhrase(str):
    """A phrase whose speech was synthesized ahead of time.

    It reads as its text everywhere, so transcripts and timelines keep working,
    but synthesis plays ``audio`` instead of speaking the text again. ``audio``
    is raw PCM in the synthesizer's output format, made by that synthesizer.
    """

    audio: bytes

    def __new__(cls, text: str, audio: bytes) -> Self:
        phrase = super().__new__(cls, text)
        phrase.audio = audio
        return phrase

    def followed_by(self, text: str) -> "PrerenderedPhrase":
        """The same speech, with ``text`` appended to what it reads as."""
        return PrerenderedPhrase(str(self) + text, self.audio)
