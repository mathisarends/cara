from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .protocol import ApprovalPolicy, ApprovalsReviewer, SandboxMode


class CodexSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    command: str = "codex"
    model: str | None = None
    workspaces: Mapping[str, Path] = Field(default_factory=dict)
    sandbox: SandboxMode = "workspace-write"
    approval_policy: ApprovalPolicy = "on-request"
    approvals_reviewer: ApprovalsReviewer = "auto_review"

    @field_validator("workspaces")
    @classmethod
    def _expand_home(cls, value: Mapping[str, Path]) -> Mapping[str, Path]:
        return {name: path.expanduser() for name, path in value.items()}
