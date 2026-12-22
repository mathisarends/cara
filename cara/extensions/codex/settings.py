from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .protocol import ApprovalPolicy, ApprovalsReviewer, SandboxMode


class CodexSettings(BaseModel):
    """How Cara's background tasks run on the Codex CLI.

    ``command`` starts the Codex CLI; it must be logged in. ``model`` overrides
    the model of the Codex configuration. ``workspaces`` names the git
    repositories a task may work in; each task works in a git worktree of its
    own on the branch ``cara/task-<ID>``, so the checkout stays as it is. A task
    without a workspace works in an empty folder. ``sandbox`` and
    ``approval_policy`` are Codex's own options. ``approvals_reviewer`` decides
    who answers Codex's approval requests: ``auto_review`` lets a Codex
    reviewer decide by risk, ``user`` has Cara ask the user aloud.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    command: str = "codex"
    model: str | None = None
    workspaces: dict[str, Path] = Field(
        default_factory=dict
    )  # smelt: ignore[pydantic/mutable-field-in-frozen-model] -- TaskDirectories copies the mapping; everything else only reads it.
    sandbox: SandboxMode = "workspace-write"
    approval_policy: ApprovalPolicy = "on-request"
    approvals_reviewer: ApprovalsReviewer = "auto_review"

    @field_validator("workspaces")
    @classmethod
    def _expand_home(cls, value: dict[str, Path]) -> dict[str, Path]:
        return {name: path.expanduser() for name, path in value.items()}
