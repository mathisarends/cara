from pydantic import BaseModel, ConfigDict

from cara.llms import ServiceTier


class AcknowledgementSettings(BaseModel):
    """What Cara says while she works on a request, before her answer.

    A quick model writes a short sentence for each request. ``model`` is a
    listed model that accepts the reasoning effort none.

    ``service_tier`` is the OpenAI service tier of its requests, independent of
    the ones under ``llms``, and needs an ``openai:`` model. A faster tier helps
    here: an acknowledgement that is not ready before the answer begins stays
    unsaid.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = "gpt-6-luna"
    service_tier: ServiceTier | None = None
