from datetime import timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class HistorySettings(BaseModel):
    """What Cara archives about the home while she runs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # How often Cara fetches the recently played tracks from Spotify. Spotify
    # only returns the last 50, so stay well below the time 50 tracks take.
    # ``None`` disables the listening history.
    spotify_poll_minutes: Annotated[float, Field(gt=0)] | None = 20.0
    # Record how the Hue lights in each room change.
    lights: bool = True

    @property
    def spotify_poll_interval(self) -> timedelta | None:
        if self.spotify_poll_minutes is None:
            return None
        return timedelta(minutes=self.spotify_poll_minutes)
