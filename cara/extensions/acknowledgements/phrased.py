from contextlib import AbstractAsyncContextManager

from harnessed import Plugin, PluginScope
from harnessed.models import (
    GenerationSettings,
    InputOrigin,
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
    "You write what Cara says the moment the user stops speaking, while she "
    "starts on the request. Cara gives the real answer herself a second or two "
    "later; your words only bridge that wait, and every extra word delays her."
    "\n\n"
    "Write one sentence when Cara will use her tools: the user asks her to do "
    "something, or asks how things are right now or about their own things, "
    "such as the home and its devices, music, weather, the time, reminders, "
    "alarms, their history and data, or her settings. In three to five casual "
    "spoken words, the way people talk at home, say what she is doing. Leave "
    "out places, times and other details, and write numbers as words. Never "
    "give a result, answer the request or ask a question."
    "\n\n"
    "Write SKIP instead when Cara needs no tool, as for greetings, thanks, "
    "goodbyes, small talk, jokes, stories, general knowledge and opinions; when "
    "the words only make sense as a reply to something Cara said before, such "
    "as “Freiburg.”, “Yes, please.” or “And the other one?”; and when the "
    "transcript is garbled or you are unsure what the user wants. If you would "
    "want to ask the user anything, write SKIP: Cara asks herself."
    "\n\n"
    "Your reply is spoken exactly as you write it, so it is your final answer: "
    "the one sentence or the single word SKIP, with no preamble, no comment and "
    "nothing after it."
    "\n\n"
    "Examples:\n"
    "“Is it raining in Cologne today?” → I'll check the rain.\n"
    "“Turn off the light in the hallway.” → Turning the light off.\n"
    "“Play something calm.” → Something calm, sure.\n"
    "“Thanks, that's all.” → SKIP"
)
_STEERING_INSTRUCTIONS = (
    "The user just interrupted Cara with an update. Confirm in one short spoken "
    "sentence what you understood. Name the changed detail when it is clear. "
    "For an ambiguous reference, simply acknowledge hearing it. Do not invent "
    "context, answer the request, or claim it is complete. Output only the sentence."
)
_SENTENCE_ENDS = (".", "!", "?", "…")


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
        utterance = UserMessage(transcript, origin=InputOrigin.USER)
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
                # Some models write the sentence as a preamble and once more
                # as their final answer, which starts a new text part.
                if (
                    part_index is not None
                    and index is not None
                    and index != part_index
                    and written.strip()
                ):
                    return _spoken(written, f"{written}\n{text}")
                part_index = index
                written += text
                # The model writes a single sentence. OpenAI ends the stream
                # about half a second after its last word, so Cara speaks the
                # sentence as soon as it is complete.
                if written.rstrip().endswith(_SENTENCE_ENDS):
                    return _spoken(written, written)
            response = stream.response()
        if response.stop_reason != StopReason.END:
            _record_verdict(written, f"stopped: {response.stop_reason}")
            return None
        return _spoken(written, written)


def _spoken(sentence: str, written: str) -> str | None:
    """The sentence to speak, or None when the model chose to say nothing."""
    sentence = sentence.strip()
    # A complete sentence and the silence marker can arrive in one chunk.
    before_skip = sentence.removesuffix("SKIP").rstrip()
    if before_skip.endswith(_SENTENCE_ENDS):
        sentence = before_skip
    verdict = "usable"
    if not sentence or sentence.rstrip(".!?").casefold() == "skip":
        verdict = "skip"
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
