from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class VoiceRecordingSettings(BaseModel):
    """Where Cara keeps what she heard and said, to review recognition and microphones.

    Any S3-compatible store works, such as MinIO or SeaweedFS. Recording is off
    while ``endpoint`` is unset. The access key and secret key come from the
    ``RECORDINGS_S3_ACCESS_KEY`` and ``RECORDINGS_S3_SECRET_KEY`` environment
    variables. Cara creates the bucket if it does not exist.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Host and port of the S3 API, such as localhost:9000.
    endpoint: str | None = None
    bucket: Annotated[str, Field(min_length=3, max_length=63)] = "cara-recordings"
    # Use HTTPS; a store on the local network usually speaks plain HTTP.
    secure: bool = False
    region: str | None = None
    # Where links in traces fetch a recording's audio, such as SeaweedFS's
    # filer at http://localhost:8888/buckets/cara-recordings, which serves
    # files without signed requests. Unset, they point at the S3 endpoint.
    audio_url: str | None = None
