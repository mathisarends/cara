import asyncio
import random
from contextlib import AbstractAsyncContextManager
from enum import StrEnum
from pathlib import Path

from harnessed import Plugin, PluginScope, observes
from harnessed.models import Model
from harnessed.tracing import record, traced

from cara.llms import classify
from cara.speech import SPEECH_SYNTHESIS, PrerenderedPhrase
from cara.voice import ACKNOWLEDGE, ACKNOWLEDGEMENT_RAW_TEXT, ACKNOWLEDGEMENT_VERDICT

from .clips import RECORDINGS_DIR, ClipLibrary
from .phrases import ClipKind, ClipPhrases

_INSTRUCTIONS = (
    "You sort what the user just said to Cara, a voice assistant at home, so "
    "that she can say a short stock phrase while she works on it. Answer action "
    "when the user asks Cara to do or change something: the lights and other "
    "devices, playing music, timers, alarms, reminders, notes or her settings, "
    "such as “Turn off the light in the hallway.” or “Play something calm.”. "
    "Answer lookup when the user asks how things are right now or about their "
    "own things, which Cara has to look up with her tools: the weather, the "
    "time, the state of the home, their calendar, history and data, or "
    "something to search for, such as “Is it raining in Cologne today?” or "
    "“What did I listen to last night?”. Answer skip for greetings, thanks, goodbyes, "
    "small talk, jokes, general knowledge and opinions. Also answer skip when "
    "the words only make sense as a reply to something Cara said before, such "
    "as a bare place name like “Freiburg.”, “Yes, please.” or “And the other one?”."
)


class _Request(StrEnum):
    """What the classification model makes of an utterance."""

    ACTION = "action"
    LOOKUP = "lookup"
    SKIP = "skip"


_CLIP_KINDS = {_Request.ACTION: ClipKind.ACTION, _Request.LOOKUP: ClipKind.LOOKUP}
# Recorded as the acknowledgement's verdict when the model answered something else.
_UNCLEAR = "unclear"


class AcknowledgementClips(Plugin):
    """Acknowledge a request with a stock phrase whose speech was made ahead of time.

    A quick model only sorts the utterance into a kind of request, and Cara
    plays one of that kind's phrases at once, without waiting for synthesis.
    A correction needs no model at all.

    ``voice`` names the voice the phrases are spoken in, as ``voice_name``
    makes it. Its recordings that ship with Cara play as they are; any other
    phrase is synthesized once into ``cache_dir``. Until a phrase's speech is
    ready, and where nothing synthesizes speech, such as the text chat, the
    phrase is handed on as text.
    """

    _synthesis = observes(SPEECH_SYNTHESIS)

    def __init__(
        self,
        classification_model: Model,
        phrases: ClipPhrases,
        cache_dir: Path,
        *,
        voice: str,
    ) -> None:
        super().__init__()
        self._classification_model = classification_model
        self._phrases = phrases
        self._cache_dir = cache_dir
        self._voice = voice

    async def setup(self, scope: PluginScope) -> None:
        # Keep the provider's HTTP connection pool warm between utterances.
        if isinstance(self._classification_model, AbstractAsyncContextManager):
            await scope.enter(self._classification_model)
        self._last_phrase: str | None = None
        all_phrases = self._phrases.all()
        store = self._cache_dir / self._voice
        recorded = RECORDINGS_DIR / self._voice
        self._clip_library = ClipLibrary(all_phrases, store, recorded=(recorded,))
        self._rendering: asyncio.Task[None] | None = None
        if self._synthesis is not None:
            rendering = self._clip_library.render(self._synthesis)
            self._rendering = asyncio.create_task(rendering)
            scope.effect(self._stop_rendering)
        scope.provide(ACKNOWLEDGE, self._acknowledge)

    async def _stop_rendering(self) -> None:
        if self._rendering is not None:
            self._rendering.cancel()
            await asyncio.gather(self._rendering, return_exceptions=True)

    @traced
    async def _acknowledge(
        self, transcript: str, *, steering: bool = False
    ) -> str | None:
        if steering:
            kind = ClipKind.CORRECTION
            record(**{ACKNOWLEDGEMENT_VERDICT: kind})
        else:
            kind = await self._classified(transcript)
        if kind is None:
            return None
        phrase = self._pick(kind)
        audio = self._clip_library.audio(phrase)
        if audio is None:
            return phrase
        return PrerenderedPhrase(phrase, audio)

    async def _classified(self, transcript: str) -> ClipKind | None:
        """The kind of clip the request calls for; None for none at all."""
        classification = await classify(
            self._classification_model, _INSTRUCTIONS, transcript, _Request
        )
        label = classification.label
        # The turn log keeps both, so a silent acknowledgement can be traced.
        record(
            **{
                ACKNOWLEDGEMENT_RAW_TEXT: classification.written,
                ACKNOWLEDGEMENT_VERDICT: _UNCLEAR if label is None else label,
            }
        )
        if label is None:
            return None
        return _CLIP_KINDS.get(label)

    def _pick(self, kind: ClipKind) -> str:
        """One of the kind's phrases, never the one said last when there is another."""
        phrases = self._phrases.of(kind)
        fresh = [phrase for phrase in phrases if phrase != self._last_phrase]
        phrase = random.choice(fresh or phrases)  # noqa: S311 -- variety, not security
        self._last_phrase = phrase
        return phrase
