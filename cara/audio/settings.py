from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class AudioOutputSettings(BaseModel):
    """The settings every output strategy shares.

    Each strategy subclasses this with a literal ``type`` that ``cara.yml``
    names, plus whatever it needs to reach its device.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # How the user and Cara refer to the output, such as "wohnzimmer".
    name: Annotated[str, Field(min_length=1)]
    description: str = ""

    @property
    def music_device(self) -> str:
        """How Cara finds this output when she plays music on it."""
        return f"Spotify Connect device named {self.name}"
