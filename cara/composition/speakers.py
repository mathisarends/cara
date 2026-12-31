from harnessed import Agent

from cara.extras import Extra, require_extra
from cara.settings import CaraSettings
from cara.situation import Clock, Situation
from cara.voice.identity import VoiceProfile
from cara.voice.openai_live import GuestAccess
from cara.voice.wording import Language, SpokenReplies
from cara.weather import Weather

from .workspace import ConversationWorkspace


def guest_access(
    workspace: ConversationWorkspace, settings: CaraSettings
) -> GuestAccess | None:
    if settings.voice_id is None:
        return None
    require_extra(Extra.VOICE_ID, "voice_id")
    from cara.voice.identity import OwnerPasskey, WeSpeaker

    directory = workspace.root / "voice-id"
    profile = VoiceProfile.load(directory)
    encoder = WeSpeaker(directory)
    identify = profile.verifier(settings.voice_id, encoder.encode)
    language = settings.language
    guest_agent = Agent(
        model=workspace.model,
        instructions=(
            "Answer as a guest assistant. Use identify_speaker for recognition. "
            "Never infer a person's name. Only call verify_owner when explicitly "
            "asked to authenticate. Report verification only on tool success."
        ),
        plugins=[
            SpokenReplies(),
            Language(language),
            Clock(Situation()),
            Weather(language),
        ],
    )
    verify_passkey = None
    if settings.voice_id.passkey:
        owner_passkey = OwnerPasskey(directory)
        verify_passkey = owner_passkey.verify
    return GuestAccess(guest_agent, identify, verify_passkey=verify_passkey)
