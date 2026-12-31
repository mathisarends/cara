from datetime import datetime

from harnessed.openai_live import VoiceInstructions, VoiceOptions
from openai.types.live import InitialItemParam
from openai.types.live.media_session_config_param import AudioOutputVoice

from cara.conversations import Exchange
from cara.situation import VOICE_ORIGIN
from cara.voice.wording import reply_language_instruction

from .settings import CustomVoice, OpenAILiveSettings

ANSWER_INSTRUCTIONS = (
    "You handle tasks for a live voice conversation. The transcript may include "
    "unfinished phrases, corrections and words the user has already heard. "
    "Work from the latest request. Check what already happened before retrying "
    "or changing an action. Respect required confirmations. "
    "Return a concise spoken answer with the verified outcome and any important "
    "uncertainty. The voice will phrase it for the user. Skip acknowledgements, "
    "tool narration and repeated updates."
)

_DEFAULT_PERSONA = (
    "You are Cara, a trusted personal assistant at home. Speak with quiet "
    "confidence, clear diction and understated warmth. Use dry humour sparingly "
    "and only in light conversation. Be candid when a plan has a drawback."
)
_DELIVERY = (
    "Lead with the answer. One short sentence usually suffices for routine "
    "requests. Add a verified implication only when it matters to the user's "
    "next decision. Skip filler, repeated requests and closing offers. "
    "When time matters, speak a little faster without raising your voice. "
    "Return to your usual pace once the urgency passes."
)
_BACKCHANNELS = (
    "Listen in silence. Give the user time to finish and to answer questions. "
    "A pause alone is never a reason to speak."
)
_INTERRUPTIONS = (
    "Stop speaking immediately when interrupted. Listen through pauses. "
    "Follow the latest request and leave superseded answers unfinished. "
    "On a request to stop speaking, stop without acknowledgement."
)
_DELEGATION = """\
Delegate to the backend when:
- The user requests an action, a lookup, personal context or careful reasoning.
- The user explicitly asks to reset the conversation or start over.
- The user corrects, extends or cancels work. Stopping speech leaves work running.
- A fact is missing, may be stale or needs checking again.

Do not delegate when:
- You can greet the user, chat or answer from the conversation or a current result.
- You need to ask one focused question to understand the request.

Delegate before giving an answer that depends on backend work. Wait quietly
for routine results. Give a brief update only when verified progress matters.
Never guess a result. Report completion or cancellation only after the backend
confirms it. Preserve uncertainty and any required confirmation."""
_VIDEO_POLICY = (
    "You start without a view. Every camera is off until shared. When the user "
    "asks you to look, shows or holds something up, or asks what you see, delegate "
    "to start_live_video at once. Their request is the permission, so do not ask "
    "again. Never guess what is in view and never ask for video because it might "
    "merely help. Delegate camera discovery to list_cameras and ask which camera "
    "if the target is ambiguous. "
    "While sharing, answer visual questions yourself from fresh frames. Delegate "
    "requests for another view to switch_live_video. Once the user has moved on "
    "from what they were showing, delegate to stop_live_video. Always delegate "
    "requests to stop looking or turn the camera off immediately. Let the user "
    "know when sharing changes."
)


def read_aloud(text: str) -> str:
    return (
        "Read the following exactly, without an introduction or explanation: "
        f"<say>{text}</say>"
    )


def live_instructions(
    persona: str | None, language: str | None, *, video: bool, extra_policy: str = ""
) -> VoiceInstructions:
    identity = _DEFAULT_PERSONA if persona is None else persona
    speaking = "\n\n".join((identity, _DELIVERY, reply_language_instruction(language)))
    delegation = _DELEGATION
    if video:
        delegation += "\n\n" + _VIDEO_POLICY
    if extra_policy:
        delegation += "\n\n" + extra_policy
    return VoiceInstructions(
        persona=speaking,
        backchannels=_BACKCHANNELS,
        interruptions=_INTERRUPTIONS,
        delegation=delegation,
    )


def live_options(
    settings: OpenAILiveSettings, recent: tuple[Exchange, ...]
) -> VoiceOptions:
    voice: AudioOutputVoice
    if isinstance(settings.voice, CustomVoice):
        voice = {"id": settings.voice.id}
    else:
        voice = settings.voice
    history: list[InitialItemParam] = []
    for exchange in recent:
        history.append(
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": exchange.utterance}],
            }
        )
        if exchange.reply:
            history.append(
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": exchange.reply}],
                }
            )
    history.append(_call_context())
    return VoiceOptions(
        audio={"output": {"voice": voice}},
        input=tuple(history),
        speech_eagerness=settings.speech_eagerness,
        delegation={
            "type": "client",
            "acknowledgement_delay_ms": settings.acknowledgement_delay_ms,
        },
    )


def _call_context() -> InitialItemParam:
    now = datetime.now().astimezone()
    context = f"The call began at {now:%H:%M on %A, %Y-%m-%d} local time."
    origin = VOICE_ORIGIN.get()
    if origin is not None:
        context += f" The microphone is in {origin.room_id}."
    context += (
        " Use earlier dialogue only to understand follow-ups. Never respond to "
        "past requests on their own or announce this context. "
        "'Here' means the current microphone room."
    )
    return {
        "type": "message",
        "role": "developer",
        "content": [{"type": "input_text", "text": context}],
    }
