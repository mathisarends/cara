import asyncio
import copy
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from harnessed import Agent, Plugin, tool
from harnessed.models import UserMessage
from harnessed.openai_live import Announcements, VoiceAgent
from openai import AsyncOpenAI

from cara.agent import Conversation
from cara.voice.identity import SpeechSample

from .media import LiveCall, MicrophoneTrack, connect
from .prompts import ANSWER_INSTRUCTIONS, live_instructions, live_options
from .settings import OpenAILiveSettings

logger = logging.getLogger(__name__)

_MATCH_WAIT_SECONDS = 0.5
_GUEST = (
    "This is a guest call. Delegate questions about who is speaking to "
    "identify_speaker. Never guess a name. A voice match is a tentative hint. "
    "Only delegate to verify_owner when the speaker explicitly asks to sign in "
    "or authenticate. Never ask for a PIN or password. Private history, memory, "
    "cameras and home controls stay unavailable even after verification."
)


class GuestAccess:
    def __init__(
        self,
        guest_agent: Agent,
        identify: Callable[[bytes], str | None],
        *,
        verify_passkey: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._guest_agent = guest_agent
        self._identify = identify
        self._verify_passkey = verify_passkey

    @asynccontextmanager
    async def open_call(
        self,
        microphone: MicrophoneTrack,
        *,
        openai: AsyncOpenAI,
        settings: OpenAILiveSettings,
        language: str | None,
    ) -> AsyncGenerator[LiveCall]:
        conversation = Conversation(self._guest_agent)
        check_voice = SpeakerCheck(self._identify, self._verify_passkey)
        audio_only = copy.replace(settings, video=False)
        instructions = live_instructions(
            None, language, video=False, extra_policy=_GUEST
        )
        async with conversation.session() as session, session.mount(check_voice):
            speaker = session.plugin(SpeakerCheck)
            microphone.on_packet = speaker.listen
            voice_agent = VoiceAgent(
                conversation,
                model=settings.model,
                instructions=instructions,
                answer_instructions=ANSWER_INSTRUCTIONS,
                announcements=Announcements(approval=""),
                provider_options=live_options(audio_only, ()),
                client=openai,
            )
            async with (
                connect(voice_agent, microphone, audio_only, session=session) as call,
                asyncio.TaskGroup() as group,
            ):
                check = group.create_task(speaker.report(call))
                try:
                    yield call
                finally:
                    check.cancel()


class SpeakerCheck(Plugin):
    def __init__(
        self,
        identify: Callable[[bytes], str | None],
        verify_passkey: Callable[[], Awaitable[bool]] | None,
    ) -> None:
        super().__init__()
        self._identify = identify
        self._verify_passkey = verify_passkey
        self._verified = False
        self._packets: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
        self._finished = asyncio.Event()
        self._name: str | None = None

    def listen(self, pcm: bytes) -> None:
        if self._finished.is_set():
            return
        if self._packets.full():
            self._finished.set()
        else:
            self._packets.put_nowait(pcm)

    async def report(self, call: LiveCall) -> None:
        try:
            name = await self._recognize()
            if self._finished.is_set():
                return
            self._name = name
            self._finished.set()
            if self._name is not None:
                notice = f"The voice may belong to {self._name}. This grants no access."
                message = UserMessage(notice)
                call.stream.session.observe(message, source="voice_id")
                await call.stream.live.instructions.append(notice)
        except Exception:
            logger.exception("Could not identify the speaker for this turn")
        finally:
            self._finished.set()

    async def _recognize(self) -> str | None:
        sample = await asyncio.to_thread(SpeechSample)
        while not self._finished.is_set():
            chunks = [await self._packets.get() for _ in range(8)]
            audio = b"".join(chunks)
            speech = await asyncio.to_thread(sample.add, audio)
            if speech is not None:
                return await asyncio.to_thread(self._identify, speech)
        return None

    @tool(
        description="Compare the current voice to the local profile for a name hint.",
        readonly=True,
    )
    async def identify_speaker(self) -> str:
        await self._wait_for_match()
        if self._verified:
            return f"The owner's passkey was verified for this request ({self._name})."
        if self._name is None:
            return "Unknown speaker. A longer sentence may help."
        return f"Possible voice match: {self._name}. Authentication is unconfirmed."

    @tool(
        description=(
            "Request a Windows passkey check only on an explicit request to "
            "authenticate. A name or recognition question uses identify_speaker."
        )
    )
    async def verify_owner(self) -> str:
        await self._wait_for_match()
        if self._name is None:
            return "No voice match. Try a longer sentence."
        if self._verified:
            return await self.identify_speaker()
        verify = self._verify_passkey
        if verify is None:
            return "Passkey verification is unavailable for this request."
        self._verify_passkey = None
        self._verified = await verify()
        if not self._verified:
            return "Passkey verification failed or was cancelled."
        return await self.identify_speaker()

    async def _wait_for_match(self) -> None:
        try:
            async with asyncio.timeout(_MATCH_WAIT_SECONDS):
                await self._finished.wait()
        except TimeoutError:
            return
