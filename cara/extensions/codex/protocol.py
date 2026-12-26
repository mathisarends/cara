# pyright: reportIncompatibleVariableOverride=false

from collections.abc import Mapping
from enum import StrEnum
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


class InputType(StrEnum):
    TEXT = "text"
    TOOL_OUTPUT_TEXT = "inputText"


class ToolType(StrEnum):
    FUNCTION = "function"


class ItemType(StrEnum):
    AGENT_MESSAGE = "agentMessage"
    COMMAND_EXECUTION = "commandExecution"
    FILE_CHANGE = "fileChange"
    WEB_SEARCH = "webSearch"
    MCP_TOOL_CALL = "mcpToolCall"
    DYNAMIC_TOOL_CALL = "dynamicToolCall"


class ActionType(StrEnum):
    READ = "read"
    LIST_FILES = "listFiles"
    SEARCH = "search"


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


class ClientRequest(_Wire):
    METHOD: ClassVar[str]


class ClientInfo(_Wire):
    name: str
    title: str
    version: str


class Capabilities(_Wire):
    experimental_api: bool


class Initialize(ClientRequest):
    METHOD = "initialize"

    client_info: ClientInfo
    capabilities: Capabilities


class DynamicTool(_Wire):
    """A tool that Codex calls through Cara with ``item/tool/call``."""

    type: Literal[ToolType.FUNCTION] = ToolType.FUNCTION
    name: str
    description: str
    input_schema: Mapping[str, JsonValue]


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
    type: Literal[InputType.TEXT] = InputType.TEXT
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


class AgentMessage(_Wire):
    type: Literal[ItemType.AGENT_MESSAGE]
    text: str = ""


class CommandAction(_Wire):
    """A step Codex parsed out of a command; ``command`` is the step alone."""

    type: str
    command: str = ""


class ReadAction(CommandAction):
    type: Literal[ActionType.READ]
    name: str


class ListFilesAction(CommandAction):
    type: Literal[ActionType.LIST_FILES]
    path: str | None = None


class SearchAction(CommandAction):
    type: Literal[ActionType.SEARCH]
    query: str | None = None


class CommandExecution(_Wire):
    type: Literal[ItemType.COMMAND_EXECUTION]
    command: str = ""
    command_actions: tuple[
        Annotated[
            Annotated[ReadAction, Tag(ActionType.READ)]
            | Annotated[ListFilesAction, Tag(ActionType.LIST_FILES)]
            | Annotated[SearchAction, Tag(ActionType.SEARCH)]
            | Annotated[CommandAction, Tag("other")],
            Discriminator(lambda value: _tag(value, "type", _ACTION_TYPES)),
        ],
        ...,
    ] = ()


class FileUpdate(_Wire):
    path: str


class FileChange(_Wire):
    type: Literal[ItemType.FILE_CHANGE]
    changes: tuple[FileUpdate, ...] = ()


class WebSearch(_Wire):
    type: Literal[ItemType.WEB_SEARCH]
    query: str | None = None


class McpToolCall(_Wire):
    type: Literal[ItemType.MCP_TOOL_CALL]
    server: str
    tool: str


class DynamicToolCall(_Wire):
    type: Literal[ItemType.DYNAMIC_TOOL_CALL]
    tool: str


class OtherItem(_Wire):
    type: str


type ThreadItem = Annotated[
    Annotated[AgentMessage, Tag(ItemType.AGENT_MESSAGE)]
    | Annotated[CommandExecution, Tag(ItemType.COMMAND_EXECUTION)]
    | Annotated[FileChange, Tag(ItemType.FILE_CHANGE)]
    | Annotated[WebSearch, Tag(ItemType.WEB_SEARCH)]
    | Annotated[McpToolCall, Tag(ItemType.MCP_TOOL_CALL)]
    | Annotated[DynamicToolCall, Tag(ItemType.DYNAMIC_TOOL_CALL)]
    | Annotated[OtherItem, Tag("other")],
    Discriminator(lambda value: _tag(value, "type", _ITEM_TYPES)),
]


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
    permissions: Mapping[str, JsonValue] = Field(default_factory=dict)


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
    type: Literal[InputType.TOOL_OUTPUT_TEXT] = InputType.TOOL_OUTPUT_TEXT
    text: str


class ToolCallResult(_Wire):
    content_items: tuple[InputText, ...]
    success: bool


class ApprovalDecision(_Wire):
    decision: Decision


class PermissionsGrant(_Wire):
    permissions: Mapping[str, JsonValue]
    scope: Literal["turn"] = "turn"


class UserAnswer(_Wire):
    answers: tuple[str, ...]


class UserInputAnswers(_Wire):
    answers: Mapping[str, UserAnswer]


class ElicitationDecline(_Wire):
    action: Literal["decline"] = "decline"
    content: None = None
    meta: None = Field(default=None, alias="_meta")


class RpcError(_Wire):
    code: int
    message: str


class Response(_Wire):
    id: int
    result: Mapping[str, JsonValue] | None = None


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


class OutgoingRequest(_Wire):
    id: int
    method: str
    params: Mapping[str, JsonValue]


class OutgoingNotification(_Wire):
    method: str


class Reply(_Wire):
    id: RequestId
    result: Mapping[str, JsonValue]


class ErrorReply(_Wire):
    id: RequestId
    error: RpcError


def read_message(line: bytes) -> IncomingMessage:
    return _INCOMING_ADAPTER.validate_json(line)


_ITEM_TYPES = frozenset(ItemType)
_ACTION_TYPES = frozenset(ActionType)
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


_INCOMING_ADAPTER: TypeAdapter[IncomingMessage] = TypeAdapter(IncomingMessage)
