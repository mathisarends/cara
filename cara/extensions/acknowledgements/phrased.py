import re
from contextlib import AbstractAsyncContextManager

from harnessed import Plugin, PluginScope
from harnessed.models import (
    GenerationSettings,
    Model,
    ModelRequest,
    StopReason,
    SystemMessage,
    UserMessage,
)
from harnessed.tracing import record, traced

from cara.llms.reasoning import REASONING_EFFORT_SETTING, SERVICE_TIER_SETTING
from cara.voice import (
    ACKNOWLEDGE,
    ACKNOWLEDGEMENT_RAW_TEXT,
    ACKNOWLEDGEMENT_VERDICT,
    reply_language_instruction,
)

_INSTRUCTIONS = (
    "You are Cara's voice while she works on a request. Cara uses her tools "
    "whenever the user asks her to do something, or asks how things are right "
    "now or about their own things: the home and its devices, music, weather, "
    "the time, reminders, alarms, their history and data, or her settings. "
    "That takes a moment, so say that you are on it, in three to five words "
    "that name what you do. Her answer follows a second or two later and "
    "waits until you have finished, so every further word holds it up: leave "
    "out places, times and other details of the request. Sound casual, the "
    "way people talk at home, not like written text, and write a number in "
    "words. For example, answer “Is "
    "it raining in Cologne today?” with “I'll check the rain.”, “Turn off the "
    "light in the hallway.” with “Turning the light off.” and “Play something "
    "calm.” with “Something calm, sure.” Never give a result, answer the request or ask "
    "a question; Cara does that. Return SKIP for greetings, thanks, goodbyes, "
    "small talk, jokes, general knowledge and opinions. Also return SKIP when "
    "the words only make sense as a reply to something Cara said before, such "
    "as a bare place name like “Freiburg.”, “Yes, please.” or “And the other "
    "one?”. Output only the spoken sentence or SKIP."
)
_STEERING_INSTRUCTIONS = (
    "The user just interrupted Cara with an update. Confirm in one short spoken "
    "sentence what you understood. Name the changed detail when it is clear. "
    "For an ambiguous reference, simply acknowledge hearing it. Do not invent "
    "context, answer the request, or claim it is complete. Output only the sentence."
)
_MAX_CHARACTERS = 160
# Some models run two replies together in unclassified text.
_PART_END = re.compile(r"\n|(?<=[.!?…])(?=[A-ZÄÖÜ])")


class SpokenAcknowledgements(Plugin):
    """Generate a short preamble from just this utterance, outside the agent thread."""

    def __init__(
        self,
        acknowledgement_model: Model,
        *,
        language: str | None = None,
        steering_only: bool = False,
        priority: bool = False,
    ) -> None:
        super().__init__()
        self._acknowledgement_model = acknowledgement_model
        self._steering_only = steering_only
        provider_options: dict[str, str] = {}
        if not steering_only:
            provider_options[REASONING_EFFORT_SETTING] = "none"
        if priority:
            # Faster tokens at a higher price; see AcknowledgementSettings.
            provider_options[SERVICE_TIER_SETTING] = "priority"
        self._settings = GenerationSettings(provider_options=provider_options)
        reply_language = reply_language_instruction(language)
        self._instructions = SystemMessage(f"{_INSTRUCTIONS} {reply_language}")
        self._steering_instructions = SystemMessage(
            f"{_STEERING_INSTRUCTIONS} {reply_language}"
        )

    async def setup(self, scope: PluginScope) -> None:
        # Keep the provider's HTTP connection pool warm between utterances.
        if isinstance(self._acknowledgement_model, AbstractAsyncContextManager):
            await scope.enter(self._acknowledgement_model)
        scope.provide(ACKNOWLEDGE, self._acknowledge)

    @traced
    async def _acknowledge(
        self, transcript: str, *, steering: bool = False
    ) -> str | None:
        if self._steering_only and not steering:
            return None
        instructions = self._steering_instructions if steering else self._instructions
        utterance = UserMessage(transcript)
        request = ModelRequest(
            messages=(instructions, utterance),
            settings=self._settings,
        )
        async with self._acknowledgement_model.stream(request) as stream:
            written = ""
            part_index = None
            async for chunk in stream:
                text = chunk.text
                if not text:
                    continue
                text_part = chunk.text_part
                index = text_part.index if text_part is not None else None
                if (
                    part_index is not None
                    and index is not None
                    and index != part_index
                    and written.strip()
                ):
                    return _spoken(written, f"{written}\n{text}")
                part_index = index
                written += text
                if text_part is None or text_part.purpose is None:
                    part = _first_part(written)
                    if part is not None:
                        return _spoken(part, written)
                if len(written.strip()) > _MAX_CHARACTERS:
                    _record_verdict(written, "too long")
                    return None
            response = stream.response()
        if response.stop_reason != StopReason.END:
            _record_verdict(written, f"stopped: {response.stop_reason}")
            return None
        return _spoken(written, written)


def _first_part(written: str) -> str | None:
    """The first part of what the model has written so far, once it is complete."""
    text = written.lstrip()
    part_end = _PART_END.search(text)
    if part_end is None:
        return None
    return text[: part_end.start()]


def _spoken(part: str, written: str) -> str | None:
    """The sentence to speak from the first part, or None when there is none."""
    sentence = part.strip()
    verdict = "usable"
    if not sentence or sentence.rstrip(".!?").casefold() == "skip":
        verdict = "skip"
    elif len(sentence) > _MAX_CHARACTERS:
        verdict = "too long"
    _record_verdict(written, verdict)
    if verdict != "usable":
        return None
    return sentence


def _record_verdict(text: str, verdict: str) -> None:
    """Note on the acknowledgement's span what the model wrote and what became of it.

    ``text`` ends where Cara stopped reading. The turn log copies both into the
    voice turn, so a silent or missing acknowledgement can be traced to its cause.
    """
    record(**{ACKNOWLEDGEMENT_RAW_TEXT: text, ACKNOWLEDGEMENT_VERDICT: verdict})
