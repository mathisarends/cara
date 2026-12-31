import os
from typing import Self

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, model_validator


class MissingApiKeyError(ValueError):
    pass


class HueriseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    url: AnyHttpUrl
    api_key_env: str = Field(
        default="HUERISE_API_KEY", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$"
    )

    @model_validator(mode="after")
    def _check_url(self) -> Self:
        if (
            self.url.username
            or self.url.password
            or self.url.query
            or self.url.fragment
        ):
            raise ValueError("Use a base URL without credentials, query or fragment")
        return self

    @property
    def api_url(self) -> str:
        return f"{str(self.url).rstrip('/')}/api/v1"

    def authorization_headers(self) -> dict[str, str]:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise MissingApiKeyError(self.api_key_env)
        return {"Authorization": f"Bearer {key}"}
