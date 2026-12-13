from pydantic import BaseModel, ConfigDict, Field


class TracingSettings(BaseModel):
    """Where Cara records her turns: every model call with its full context and every tool call.

    With ``endpoint`` set, traces go to an OTLP/HTTP collector such as Arize
    Phoenix. With ``turn_log`` on, each finished turn is also written as one
    JSON line below ``~/.cara/traces``, for agents and evals to read. Tracing
    is off while neither is set.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # OTLP/HTTP traces endpoint, such as http://localhost:6006/v1/traces for Phoenix.
    endpoint: str | None = None
    # The Phoenix project the traces appear in.
    project: str = Field(default="cara", min_length=1)
    turn_log: bool = False

    @property
    def enabled(self) -> bool:
        return self.endpoint is not None or self.turn_log
