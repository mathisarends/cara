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
from harnessed.tracing import traced

from cara.llms.reasoning import REASONING_EFFORT_SETTING
from cara.voice import ACKNOWLEDGE, reply_language_instruction

_INSTRUCTIONS = (
    "You are Cara's voice while she works on a request. If a lookup, check, "
    "or action will take time, acknowledge it in one short sentence. "
    "Mention a specific detail. For example, when replying in German, answer "
    "“Regnet es heute in Köln?” with “Ich schau nach dem Regen in Köln.” "
    "Do not give results or claim the work is already done. For small talk, "
    "questions that can be answered immediately, or an unclear reference, "
    "return SKIP. Output only the spoken sentence or SKIP."
)
_STEERING_INSTRUCTIONS = (
    "The user just interrupted Cara with an update. Confirm in one short spoken "
    "sentence what you understood. Name the changed detail when it is clear. "
    "For an ambiguous reference, simply acknowledge hearing it. Do not invent "
    "context, answer the request, or claim it is complete. Output only the sentence."
)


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
            length = 0
            async for chunk in stream:
                length += len(chunk.text)
                if length > 160:
                    return None
            response = stream.response()
        # Luna can append the silence marker to an otherwise complete sentence.
        sentence = response.message.text.strip().removesuffix("SKIP").rstrip()
        if response.stop_reason != StopReason.END:
            return None
        if (
            not sentence
            or "\n" in sentence
            or sentence.rstrip(".!?").casefold() == "skip"
        ):
            return None
        return sentence
