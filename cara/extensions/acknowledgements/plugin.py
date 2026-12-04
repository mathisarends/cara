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

from cara.llms.reasoning import REASONING_EFFORT_SETTING
from cara.voice import ACKNOWLEDGE, reply_language_instruction

_INSTRUCTIONS = (
    "You are Cara's voice while she works on a request. Cara uses her tools "
    "whenever the user asks her to do something, or asks how things are right "
    "now or about their own things: the home and its devices, music, weather, "
    "the time, reminders, alarms, their history and data, or her settings. "
    "That takes a moment, so say in one short sentence that you are on it, "
    "with a detail from the user's words. For example, when replying in "
    "German, answer “Regnet es heute in Köln?” with “Ich schau nach dem Regen "
    "in Köln.”, “Mach das Licht aus.” with “Ich mach das Licht aus.” and "
    "“Spiel was Ruhiges.” with “Ich such dir was Ruhiges raus.” Never give a "
    "result, answer the request or ask a question; Cara does that. Return SKIP "
    "for greetings, thanks, goodbyes, small talk, jokes, general knowledge and "
    "opinions. Also return SKIP when the words only make sense as a reply to "
    "something Cara said before, such as a bare place name like “Münster.”, "
    "“Ja, gerne.” or “Und das andere?”. Output only the spoken sentence or SKIP."
)
_STEERING_INSTRUCTIONS = (
    "The user just interrupted Cara with an update. Confirm in one short spoken "
    "sentence what you understood. Name the changed detail when it is clear. "
    "For an ambiguous reference, simply acknowledge hearing it. Do not invent "
    "context, answer the request, or claim it is complete. Output only the sentence."
)
_MAX_CHARACTERS = 160
# On the acknowledgement's span: what the model wrote, and why it was or was not
# used, so a silent or late acknowledgement can be traced to its cause.
_RAW_TEXT = "cara.acknowledgement.raw_text"
_VERDICT = "cara.acknowledgement.verdict"
# Codex models can say their sentence first as a preamble and then again as
# their final answer. Both reach Cara as one text, at most a line break apart,
# so the final answer is the last line, from the last sentence end that a
# capital letter directly follows.
_PART_SEAM = re.compile(r"(?<=[.!?…])(?=[A-ZÄÖÜ])")


class SpokenAcknowledgements(Plugin):
    """Generate a short preamble from just this utterance, outside the agent thread."""

    def __init__(
        self,
        acknowledgement_model: Model,
        *,
        language: str | None = None,
        steering_only: bool = False,
    ) -> None:
        super().__init__()
        self._acknowledgement_model = acknowledgement_model
        self._steering_only = steering_only
        self._settings = GenerationSettings(
            provider_options={} if steering_only else {REASONING_EFFORT_SETTING: "none"}
        )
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
            written: list[str] = []
            async for chunk in stream:
                written.append(chunk.text)
                # Room for the sentence twice; see _PART_SEAM.
                if sum(map(len, written)) > 2 * _MAX_CHARACTERS:
                    record(**{_RAW_TEXT: "".join(written), _VERDICT: "too long"})
                    return None
            response = stream.response()
        text = response.message.text
        if response.stop_reason != StopReason.END:
            record(**{_RAW_TEXT: text, _VERDICT: f"stopped: {response.stop_reason}"})
            return None
        lines = text.strip().splitlines() or [""]
        # Luna can append the silence marker to an otherwise complete sentence.
        # It goes first, or its capital would look like the seam of a second part.
        last_line = lines[-1].strip().removesuffix("SKIP")
        sentence = _PART_SEAM.split(last_line)[-1].strip()
        verdict = "usable"
        if not sentence or sentence.rstrip(".!?").casefold() == "skip":
            verdict = "skip"
        elif len(sentence) > _MAX_CHARACTERS:
            verdict = "too long"
        record(**{_RAW_TEXT: text, _VERDICT: verdict})
        if verdict != "usable":
            return None
        return sentence
