from pydantic import BaseModel, ConfigDict


class GuardrailSettings(BaseModel):
    """Limits on what Cara may do on this device."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # The programs run_command may start; enabled bundles add the programs they
    # declare. None lets run_command start any program.
    allowed_programs: tuple[str, ...] | None = ("hueify", "sonos", "spogo")
