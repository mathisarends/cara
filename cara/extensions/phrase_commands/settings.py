from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints


class PhraseCommandSettings(BaseModel):
    """Frequent requests that Cara carries out directly, without her model.

    ``language`` is the language the user gives them in, as a two-letter code.
    It selects the phrase pack, independent of the language Cara replies in.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    language: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")
    ]
