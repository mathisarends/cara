import asyncio
import logging
import os

from harnessed import Plugin, PluginScope

from cara.voice import VOICE_RECORDER, VoiceRecording

from .archive import RecordingArchive, object_key
from .conversation import ConversationMix
from .settings import VoiceRecordingSettings

logger = logging.getLogger(__name__)

_ACCESS_KEY_VARIABLE = "RECORDINGS_S3_ACCESS_KEY"
_SECRET_KEY_VARIABLE = "RECORDINGS_S3_SECRET_KEY"
_MAX_PENDING_RECORDINGS = 64
_SHUTDOWN_UPLOAD_SECONDS = 10.0
_CONNECT_TIMEOUT_SECONDS = 5.0
_READ_TIMEOUT_SECONDS = 30.0
_UPLOAD_RETRIES = 2


class VoiceRecordings(Plugin, provides=VOICE_RECORDER):
    def __init__(self, settings: VoiceRecordingSettings) -> None:
        super().__init__()
        if settings.endpoint is None:
            raise ValueError("Voice recordings need an S3 endpoint")
        self._settings = settings
        self._endpoint = settings.endpoint
        self._bucket_url = _bucket_url(settings)
        self._pending: asyncio.Queue[VoiceRecording | None] = asyncio.Queue(
            maxsize=_MAX_PENDING_RECORDINGS
        )
        self._conversation_mix = ConversationMix()

    async def setup(self, scope: PluginScope) -> None:
        import urllib3  # noqa: PLC0415 -- needs the recordings extra
        from minio import Minio  # noqa: PLC0415 -- needs the recordings extra

        timeout = urllib3.Timeout(
            connect=_CONNECT_TIMEOUT_SECONDS, read=_READ_TIMEOUT_SECONDS
        )
        retries = urllib3.Retry(
            total=_UPLOAD_RETRIES,
            backoff_factor=0.5,
            status_forcelist=(500, 502, 503, 504),
        )
        http_client = urllib3.PoolManager(timeout=timeout, retries=retries)
        s3_client = Minio(
            self._endpoint,
            access_key=_environment_variable(_ACCESS_KEY_VARIABLE),
            secret_key=_environment_variable(_SECRET_KEY_VARIABLE),
            secure=self._settings.secure,
            region=self._settings.region,
            http_client=http_client,
        )
        archive = RecordingArchive(s3_client, self._settings.bucket)
        logger.info(
            "Recording voice turns to bucket %s at %s",
            self._settings.bucket,
            self._endpoint,
        )
        uploads = asyncio.create_task(self._upload(archive), name="voice-recordings")
        scope.effect(lambda: self._finish_uploads(uploads))

    def record(self, recording: VoiceRecording) -> str | None:
        try:
            self._pending.put_nowait(recording)
        except asyncio.QueueFull:
            logger.warning(
                "Dropping the %s recording of turn %s: the store is not keeping up",
                recording.role,
                recording.turn_id,
            )
            return None
        key = object_key(recording)
        return f"{self._bucket_url}/{key}.wav"

    async def _upload(self, archive: RecordingArchive) -> None:
        bucket_ready = False
        while (recording := await self._pending.get()) is not None:
            try:
                if not bucket_ready:
                    await asyncio.to_thread(archive.ensure_bucket)
                    bucket_ready = True
                key = await asyncio.to_thread(archive.store, recording)
                conversation_audio = await asyncio.to_thread(
                    self._conversation_mix.add, recording
                )
                await asyncio.to_thread(
                    archive.store_conversation, recording, conversation_audio
                )
            except Exception:
                logger.exception(
                    "Could not store the %s recording of turn %s",
                    recording.role,
                    recording.turn_id,
                )
                continue
            logger.debug("Stored voice recording %s", key)

    async def _finish_uploads(self, uploads: asyncio.Task[None]) -> None:
        await self._pending.put(None)
        try:
            await asyncio.wait_for(uploads, _SHUTDOWN_UPLOAD_SECONDS)
        except TimeoutError:
            logger.warning("Stopped uploading voice recordings before all were stored")


def _bucket_url(settings: VoiceRecordingSettings) -> str:
    if settings.audio_url is not None:
        return settings.audio_url.rstrip("/")
    scheme = "https" if settings.secure else "http"
    return f"{scheme}://{settings.endpoint}/{settings.bucket}"


def _environment_variable(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"Voice recordings need the {name} environment variable")
    return value
