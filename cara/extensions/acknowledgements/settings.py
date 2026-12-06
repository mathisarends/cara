from pydantic import BaseModel, ConfigDict


class AcknowledgementSettings(BaseModel):
    """What Cara says while she works on a request, before her answer.

    A quick model writes a short sentence for each request. ``model`` is a
    listed model that accepts the reasoning effort none.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = "gpt-6-luna"
