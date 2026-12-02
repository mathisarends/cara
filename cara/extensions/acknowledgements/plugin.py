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

from cara.llms.reasoning import REASONING_EFFORT_SETTING
from cara.voice.acknowledgement import ACKNOWLEDGE

_INSTRUCTIONS = SystemMessage(
    "Du bist Caras Stimme, während Cara eine Anfrage bearbeitet. "
    "Wenn eine Suche, Prüfung oder Aktion etwas Zeit braucht, kündige sie "
    "in einem einzigen kurzen Satz in der Sprache der Anfrage an. Greife "
    "ein konkretes Detail auf. Beispiel: Auf „Regnet es heute in Köln?“ "
    "sagst du „Ich schau nach dem Regen in Köln.“ "
    "Gib keine Ergebnisse aus und behaupte nie, etwas bereits erledigt zu haben. "
    "Bei Smalltalk, direkt beantwortbaren Fragen oder unklarem Bezug antworte "
    "ausschließlich mit SKIP. Gib nur den gesprochenen Satz oder SKIP aus."
)
_SETTINGS = GenerationSettings(provider_options={REASONING_EFFORT_SETTING: "none"})


class SpokenAcknowledgements(Plugin):
    """Generate a short preamble from just this utterance, outside the agent thread."""

    def __init__(self, acknowledgement_model: Model) -> None:
        super().__init__()
        self._acknowledgement_model = acknowledgement_model

    async def setup(self, scope: PluginScope) -> None:
        # Keep the provider's HTTP connection pool warm between utterances.
        if isinstance(self._acknowledgement_model, AbstractAsyncContextManager):
            await scope.enter(self._acknowledgement_model)
        scope.provide(ACKNOWLEDGE, self._acknowledge)

    async def _acknowledge(self, transcript: str) -> str | None:
        utterance = UserMessage(transcript)
        request = ModelRequest(messages=(_INSTRUCTIONS, utterance), settings=_SETTINGS)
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
