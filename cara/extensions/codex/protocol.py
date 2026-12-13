# Wire models narrow a field of their base, such as `type` to one literal, so a
# discriminated union can pick them. The models are frozen, so this is sound.
# pyright: reportIncompatibleVariableOverride=false

from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    JsonValue,
    Tag,
    TypeAdapter,
)
from pydantic.alias_generators import to_camel

# The subset of the Codex app-server protocol that Cara speaks. Codex spells
# fields in camelCase; the models use snake_case and ignore fields Cara does
# not read, so a newer Codex keeps working.

type RequestId = int | str
type SandboxMode = Literal["read-only", "workspace-write", "danger-full-access"]
type ApprovalPolicy = Literal["untrusted", "on-request", "never"]
type ApprovalsReviewer = Literal["auto_review", "user"]
type Decision = Literal["accept", "decline"]


class _Wire(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        frozen=True,
    )


# Requests Cara sends, each with its method.


class ClientRequest(_Wire):
    METHOD: ClassVar[str]


class ClientInfo(_Wire):
    name: str
    title: str
    version: str


class Capabilities(_Wire):
    # Dynamic tools such as ask_user are part of the experimental API.
    experimental_api: bool


class Initialize(ClientRequest):
    METHOD = "initialize"

    client_info: ClientInfo
    capabilities: Capabilities


class DynamicTool(_Wire):
    """A tool that Codex calls through Cara with ``item/tool/call``."""

    type: Literal["function"] = "function"
    name: str
    description: str
    input_schema: dict[str, JsonValue]


class ThreadOptions(ClientRequest):
    cwd: str
    sandbox: SandboxMode
    approval_policy: ApprovalPolicy
    approvals_reviewer: ApprovalsReviewer
    model: str | None = None


class ThreadStart(ThreadOptions):
    METHOD = "thread/start"

    developer_instructions: str
    dynamic_tools: tuple[DynamicTool, ...] = ()


class ThreadResume(ThreadOptions):
    METHOD = "thread/resume"

    thread_id: str


class TextInput(_Wire):
    type: Literal["text"] = "text"
    text: str
    text_elements: tuple[JsonValue, ...] = Field(default=(), alias="text_elements")


class TurnStart(ClientRequest):
    METHOD = "turn/start"

    thread_id: str
    input: tuple[TextInput, ...]


class TurnSteer(ClientRequest):
    METHOD = "turn/steer"

    thread_id: str
    input: tuple[TextInput, ...]
    expected_turn_id: str


class TurnInterrupt(ClientRequest):
    METHOD = "turn/interrupt"

    thread_id: str
    turn_id: str


# What Codex answers to Cara's requests.


class Acknowledged(_Wire):
    """A result that Cara does not read."""


class ThreadReference(_Wire):
    id: str


class ThreadOpened(_Wire):
    thread: ThreadReference


class TurnReference(_Wire):
    id: str


class TurnOpened(_Wire):
    turn: TurnReference


# Items of a thread, told apart by their type.


class AgentMessage(_Wire):
    type: Literal["agentMessage"]
    text: str = ""


class CommandAction(_Wire):
    """A step Codex parsed out of a command; ``command`` is the step alone."""

    type: str
    command: str = ""


class ReadAction(CommandAction):
    type: Literal["read"]
    name: str


class ListFilesAction(CommandAction):
    type: Literal["listFiles"]
    path: str | None = None


class SearchAction(CommandAction):
    type: Literal["search"]
    query: str | None = None


class CommandExecution(_Wire):
    type: Literal["commandExecution"]
    command: str = ""
    command_actions: tuple[
        Annotated[
            Annotated[ReadAction, Tag("read")]
            | Annotated[ListFilesAction, Tag("listFiles")]
            | Annotated[SearchAction, Tag("search")]
            | Annotated[CommandAction, Tag("other")],
            Discriminator(lambda value: _tag(value, "type", _ACTION_TYPES)),
        ],
        ...,
    ] = ()


class FileUpdate(_Wire):
    path: str


class FileChange(_Wire):
    type: Literal["fileChange"]
    changes: tuple[FileUpdate, ...] = ()


class WebSearch(_Wire):
    type: Literal["webSearch"]
    query: str | None = None


class McpToolCall(_Wire):
    type: Literal["mcpToolCall"]
    server: str
    tool: str


class DynamicToolCall(_Wire):
    type: Literal["dynamicToolCall"]
    tool: str


class OtherItem(_Wire):
    type: str


type ThreadItem = Annotated[
    Annotated[AgentMessage, Tag("agentMessage")]
    | Annotated[CommandExecution, Tag("commandExecution")]
    | Annotated[FileChange, Tag("fileChange")]
    | Annotated[WebSearch, Tag("webSearch")]
    | Annotated[McpToolCall, Tag("mcpToolCall")]
    | Annotated[DynamicToolCall, Tag("dynamicToolCall")]
    | Annotated[OtherItem, Tag("other")],
    Discriminator(lambda value: _tag(value, "type", _ITEM_TYPES)),
]


# Notifications about a thread.


class ThreadParams(_Wire):
    thread_id: str


class ThreadNotification(_Wire):
    """A notification that the listener of its thread receives."""

    params: ThreadParams


class ItemParams(ThreadParams):
    item: ThreadItem


class ItemStarted(ThreadNotification):
    method: Literal["item/started"]
    params: ItemParams


class ItemCompleted(ThreadNotification):
    method: Literal["item/completed"]
    params: ItemParams


class DeltaParams(ThreadParams):
    delta: str


class AgentMessageDelta(ThreadNotification):
    method: Literal["item/agentMessage/delta"]
    params: DeltaParams


class TurnError(_Wire):
    message: str


class Turn(_Wire):
    id: str
    status: Literal["completed", "interrupted", "failed", "inProgress"]
    error: TurnError | None = None


class TurnParams(ThreadParams):
    turn: Turn


class TurnCompleted(ThreadNotification):
    method: Literal["turn/completed"]
    params: TurnParams


class OtherNotification(_Wire):
    method: str


# Requests Codex sends to the listener of a thread, and Cara's answers.


class ThreadRequest(_Wire):
    """A request that the listener of its thread answers."""

    id: RequestId
    method: str
    params: ThreadParams


class ToolCallParams(ThreadParams):
    tool: str
    arguments: JsonValue = None


class ToolCallRequest(ThreadRequest):
    method: Literal["item/tool/call"]
    params: ToolCallParams


class ApprovalParams(ThreadParams):
    reason: str | None = None


class CommandApprovalParams(ApprovalParams):
    command: str | None = None


class CommandApprovalRequest(ThreadRequest):
    method: Literal["item/commandExecution/requestApproval"]
    params: CommandApprovalParams


class FileChangeApprovalRequest(ThreadRequest):
    method: Literal["item/fileChange/requestApproval"]
    params: ApprovalParams


class PermissionsParams(ApprovalParams):
    permissions: dict[str, JsonValue] = Field(default_factory=dict)


class PermissionsApprovalRequest(ThreadRequest):
    method: Literal["item/permissions/requestApproval"]
    params: PermissionsParams


class UserQuestion(_Wire):
    id: str
    question: str


class UserInputParams(ThreadParams):
    questions: tuple[UserQuestion, ...] = ()


class UserInputRequest(ThreadRequest):
    method: Literal["item/tool/requestUserInput"]
    params: UserInputParams


class ElicitationRequest(ThreadRequest):
    method: Literal["mcpServer/elicitation/request"]


class OtherRequest(_Wire):
    id: RequestId
    method: str


class InputText(_Wire):
    type: Literal["inputText"] = "inputText"
    text: str


class ToolCallResult(_Wire):
    content_items: tuple[InputText, ...]
    success: bool


class ApprovalDecision(_Wire):
    decision: Decision


class PermissionsGrant(_Wire):
    permissions: dict[str, JsonValue]
    scope: Literal["turn"] = "turn"


class UserAnswer(_Wire):
    answers: tuple[str, ...]


class UserInputAnswers(_Wire):
    answers: dict[str, UserAnswer]


class ElicitationDecline(_Wire):
    action: Literal["decline"] = "decline"
    content: None = None
    meta: None = Field(default=None, alias="_meta")


# Responses to Cara's requests.


class RpcError(_Wire):
    code: int
    message: str


class Response(_Wire):
    id: int
    result: dict[str, JsonValue] | None = None


class ErrorResponse(_Wire):
    id: int
    error: RpcError


type IncomingMessage = Annotated[
    Annotated[Response, Tag("response")]
    | Annotated[ErrorResponse, Tag("error")]
    | Annotated[ItemStarted, Tag("item/started")]
    | Annotated[ItemCompleted, Tag("item/completed")]
    | Annotated[AgentMessageDelta, Tag("item/agentMessage/delta")]
    | Annotated[TurnCompleted, Tag("turn/completed")]
    | Annotated[OtherNotification, Tag("notification")]
    | Annotated[ToolCallRequest, Tag("item/tool/call")]
    | Annotated[CommandApprovalRequest, Tag("item/commandExecution/requestApproval")]
    | Annotated[FileChangeApprovalRequest, Tag("item/fileChange/requestApproval")]
    | Annotated[PermissionsApprovalRequest, Tag("item/permissions/requestApproval")]
    | Annotated[UserInputRequest, Tag("item/tool/requestUserInput")]
    | Annotated[ElicitationRequest, Tag("mcpServer/elicitation/request")]
    | Annotated[OtherRequest, Tag("request")],
    Discriminator(lambda value: _message_kind(value)),
]


# Messages Cara writes, around the requests and answers above.


class OutgoingRequest(_Wire):
    id: int
    method: str
    params: dict[str, JsonValue]


class OutgoingNotification(_Wire):
    method: str


class Reply(_Wire):
    id: RequestId
    result: dict[str, JsonValue]


class ErrorReply(_Wire):
    id: RequestId
    error: RpcError


def read_message(line: bytes) -> IncomingMessage:
    """Parse one line from Codex; raises ``pydantic.ValidationError`` if it does not fit."""
    return _INCOMING.validate_json(line)


_ITEM_TYPES = frozenset(
    {
        "agentMessage",
        "commandExecution",
        "fileChange",
        "webSearch",
        "mcpToolCall",
        "dynamicToolCall",
    }
)
_ACTION_TYPES = frozenset({"read", "listFiles", "search"})
_NOTIFICATIONS = frozenset(
    {"item/started", "item/completed", "item/agentMessage/delta", "turn/completed"}
)
_REQUESTS = frozenset(
    {
        "item/tool/call",
        "item/commandExecution/requestApproval",
        "item/fileChange/requestApproval",
        "item/permissions/requestApproval",
        "item/tool/requestUserInput",
        "mcpServer/elicitation/request",
    }
)


def _message_kind(value: Any) -> str:
    # JSON-RPC tells its messages apart by the members they have.
    match value:
        case {"method": str(method), "id": _}:
            return method if method in _REQUESTS else "request"
        case {"method": str(method)}:
            return method if method in _NOTIFICATIONS else "notification"
        case {"error": _}:
            return "error"
        case _:
            return "response"


def _tag(value: Any, field: str, known: frozenset[str]) -> str:
    match value:
        case {**members} if members.get(field) in known:
            return members[field]
        case _:
            return "other"


_INCOMING: TypeAdapter[IncomingMessage] = TypeAdapter(IncomingMessage)
