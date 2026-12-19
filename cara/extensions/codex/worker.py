import asyncio
import logging
import re
from collections import deque
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cara.tasks import TaskActivity, TaskAssignment

from .app_server import CodexAppServer
from .errors import CodexError
from .protocol import (
    Acknowledged,
    AgentMessage,
    AgentMessageDelta,
    ApprovalDecision,
    CommandApprovalRequest,
    CommandExecution,
    Decision,
    DeltaParams,
    DynamicTool,
    DynamicToolCall,
    ElicitationDecline,
    ElicitationRequest,
    FileChange,
    FileChangeApprovalRequest,
    InputText,
    ItemCompleted,
    ItemParams,
    ItemStarted,
    ListFilesAction,
    McpToolCall,
    PermissionsApprovalRequest,
    PermissionsGrant,
    ReadAction,
    SearchAction,
    TextInput,
    ThreadItem,
    ThreadNotification,
    ThreadOpened,
    ThreadRequest,
    ThreadResume,
    ThreadStart,
    ToolCallParams,
    ToolCallRequest,
    ToolCallResult,
    Turn,
    TurnCompleted,
    TurnError,
    TurnInterrupt,
    TurnOpened,
    TurnParams,
    TurnStart,
    TurnSteer,
    UserAnswer,
    UserInputAnswers,
    UserInputParams,
    UserInputRequest,
    WebSearch,
)
from .settings import CodexSettings
from .threads import CodexThreads
from .worktrees import TaskDirectories, TaskDirectory

logger = logging.getLogger(__name__)

# How many of the latest actions the progress names.
_MAX_RECENT_ACTIONS = 5
_ACTION_LENGTH = 80
_INTERRUPT_TIMEOUT_SECONDS = 10.0
# The first word of an answer that allows what Codex asked for.
_APPROVING_FIRST_WORDS = frozenset({"yes", "y", "ja", "ok", "okay"})
_INSTRUCTIONS = (
    "You work on a task that Cara, the user's voice assistant, handed off. "
    "The user is not watching. If the result depends on a decision only the "
    "user can make, ask it with the ask_user tool in one short question that "
    "can be answered in a few words; the answer can take minutes. Decide "
    "everything else yourself. In a git repository, commit your changes on "
    "the current branch with a clear message and never push. Cara reads your "
    "final message aloud: give the result and what it rests on in a few plain "
    "sentences, without code blocks, diffs or long paths."
)
_ANSWERED = "The user answered: {answer}"
_UNANSWERED = (
    "The user has not answered. Go on with your best assumption and name it "
    "in your result. If they answer later, the answer reaches you as a message."
)
_APPROVAL_QUESTION = "{request}{reason} Allow it? Answer yes or no."
_SHELL_WRAPPER = re.compile(
    r"""^\S*(?:powershell|pwsh|bash|sh|cmd)(?:\.exe)?"?\s+"""
    r"""(?:-\w+\s+)*?(?:-Command|-[a-z]*c|/c)\s+(?P<quote>['"]?)(?P<command>.*)(?P=quote)$""",
    re.IGNORECASE | re.DOTALL,
)


class AskUserArguments(BaseModel):
    """What Codex passes to the ask_user tool."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={"description": "What Codex passes to the ask_user tool."},
    )

    question: Annotated[
        str,
        Field(
            min_length=1,
            description="One short question that can be answered in a few words.",
        ),
    ]


_ASK_USER_TOOL = DynamicTool(
    name="ask_user",
    description=(
        "Ask the user a question through Cara and wait for the answer. Ask "
        "only when the result depends on a decision that only the user can "
        "make, such as a budget or a preference."
    ),
    input_schema=AskUserArguments.model_json_schema(),
)


class CodexWorker:
    """One run of a background task on a Codex thread.

    The task's first run starts a thread; a follow-up resumes it. Codex's
    approval requests and its ask_user tool reach the user through Cara.
    Cancelling ``run`` interrupts the turn.
    """

    def __init__(
        self,
        app_server: CodexAppServer,
        codex_threads: CodexThreads,
        task_directories: TaskDirectories,
        assignment: TaskAssignment,
        *,
        settings: CodexSettings,
    ) -> None:
        self._app_server = app_server
        self._codex_threads = codex_threads
        self._task_directories = task_directories
        self._assignment = assignment
        self._settings = settings
        self._thread_id: str | None = None
        self._turn_id: str | None = None
        self._turn: asyncio.Future[Turn] | None = None
        self._queued: list[str] = []
        self._ended = False
        self._steps = 0
        self._recent_actions: deque[str] = deque(maxlen=_MAX_RECENT_ACTIONS)
        self._latest_note: str | None = None
        self._final_message: str | None = None
        # The text of the message Codex is writing now.
        self._message_in_progress: list[str] = []

    @property
    def activity(self) -> TaskActivity:
        writing = "".join(self._message_in_progress).strip()
        latest_note = writing or self._latest_note
        return TaskActivity(self._steps, tuple(self._recent_actions), latest_note)

    async def run(self, prompt: str) -> str:
        try:
            directory = await self._task_directories.open(
                self._assignment.session_id, self._assignment.workspace
            )
            thread_id = await self._open_thread(directory.path)
            self._thread_id = thread_id
            turn = asyncio.get_running_loop().create_future()
            self._turn = turn
            self._app_server.listen(thread_id, self)
            try:
                completed = await self._work(thread_id, prompt, turn)
            finally:
                self._app_server.unlisten(thread_id)
        finally:
            self._ended = True
        return self._result(completed, directory)

    async def steer(self, message: str) -> bool:
        if self._ended:
            return False
        if self._turn_id is None:
            # The turn begins with the message once it has started.
            self._queued.append(message)
            return True
        return await self._steer_turn(message)

    def notify(self, notification: ThreadNotification) -> None:
        match notification:
            case ItemStarted(params=ItemParams(item=item)):
                action = _action(item)
                if action is not None:
                    self._steps += 1
                    self._recent_actions.append(action)
            case AgentMessageDelta(params=DeltaParams(delta=delta)):
                self._message_in_progress.append(delta)
            case ItemCompleted(params=ItemParams(item=AgentMessage(text=text))):
                self._message_in_progress.clear()
                if text.strip():
                    self._latest_note = text.strip()
                    self._final_message = text.strip()
            case TurnCompleted(params=TurnParams(turn=turn)):
                if self._turn is not None and not self._turn.done():
                    self._turn.set_result(turn)
            case _:
                pass

    async def answer(self, request: ThreadRequest) -> BaseModel:
        match request:
            case ToolCallRequest(params=params):
                return await self._call_tool(params)
            case CommandApprovalRequest(params=params):
                # Cara reads the question aloud, so the shell around it is left out.
                command = _shorten(_unwrapped(params.command or "a command"))
                decision = await self._decision(
                    f"The task wants to run {command}.", params.reason
                )
                return ApprovalDecision(decision=decision)
            case FileChangeApprovalRequest(params=params):
                decision = await self._decision(
                    "The task wants to change files.", params.reason
                )
                return ApprovalDecision(decision=decision)
            case PermissionsApprovalRequest(params=params):
                decision = await self._decision(
                    "The task asks for more permissions.", params.reason
                )
                granted = params.permissions if decision == "accept" else {}
                return PermissionsGrant(permissions=granted)
            case UserInputRequest(params=params):
                return await self._questions(params)
            case ElicitationRequest():
                return ElicitationDecline()
            case _:
                raise CodexError(f"Cara does not support {request.method}")

    def disconnect(self, error: CodexError) -> None:
        if self._turn is not None and not self._turn.done():
            self._turn.set_exception(error)

    async def _open_thread(self, directory: Path) -> str:
        session_id = self._assignment.session_id
        settings = self._settings
        thread_id = await self._codex_threads.thread_id(session_id)
        if thread_id is not None:
            resume = ThreadResume(
                thread_id=thread_id,
                cwd=str(directory),
                sandbox=settings.sandbox,
                approval_policy=settings.approval_policy,
                approvals_reviewer=settings.approvals_reviewer,
                model=settings.model,
            )
            try:
                await self._app_server.request(resume, Acknowledged)
            except CodexError:
                logger.warning(
                    "Codex cannot resume thread %s; starting anew", thread_id
                )
            else:
                return thread_id
        start = ThreadStart(
            cwd=str(directory),
            sandbox=settings.sandbox,
            approval_policy=settings.approval_policy,
            approvals_reviewer=settings.approvals_reviewer,
            model=settings.model,
            developer_instructions=_INSTRUCTIONS,
            dynamic_tools=(_ASK_USER_TOOL,),
        )
        opened = await self._app_server.request(start, ThreadOpened)
        thread_id = opened.thread.id
        await self._codex_threads.remember(session_id, thread_id)
        return thread_id

    async def _work(
        self, thread_id: str, prompt: str, turn: asyncio.Future[Turn]
    ) -> Turn:
        prompt_input = TextInput(text=prompt)
        start = TurnStart(thread_id=thread_id, input=(prompt_input,))
        opened = await self._app_server.request(start, TurnOpened)
        self._turn_id = opened.turn.id
        while self._queued:
            message = self._queued.pop(0)
            await self._steer_turn(message)
        try:
            return await turn
        except asyncio.CancelledError:
            await self._interrupt(thread_id, opened.turn.id)
            raise

    async def _steer_turn(self, message: str) -> bool:
        if self._thread_id is None or self._turn_id is None:
            return False
        message_input = TextInput(text=message)
        steer = TurnSteer(
            thread_id=self._thread_id,
            input=(message_input,),
            expected_turn_id=self._turn_id,
        )
        try:
            await self._app_server.request(steer, Acknowledged)
        except CodexError:
            # The turn has ended in the meantime.
            return False
        return True

    async def _interrupt(self, thread_id: str, turn_id: str) -> None:
        interrupt = TurnInterrupt(thread_id=thread_id, turn_id=turn_id)
        try:
            async with asyncio.timeout(_INTERRUPT_TIMEOUT_SECONDS):
                await self._app_server.request(interrupt, Acknowledged)
        except (CodexError, TimeoutError):
            logger.warning("Codex did not confirm stopping thread %s", thread_id)

    def _result(self, turn: Turn, directory: TaskDirectory) -> str:
        match turn:
            case Turn(status="completed"):
                pass
            case Turn(status="failed", error=TurnError(message=message)):
                raise RuntimeError(message)
            case Turn(status=status):
                raise RuntimeError(f"The Codex turn ended as {status}")
        text = self._final_message or ""
        if directory.branch is None:
            return text
        return f"{text}\n\nThe work is on the branch {directory.branch}."

    async def _call_tool(self, params: ToolCallParams) -> ToolCallResult:
        if params.tool != _ASK_USER_TOOL.name:
            return _tool_output(f"There is no tool {params.tool!r}", success=False)
        try:
            arguments = AskUserArguments.model_validate(params.arguments)
        except ValidationError as error:
            return _tool_output(str(error), success=False)
        try:
            answer = await self._assignment.ask_user(arguments.question)
        except ValueError as error:
            return _tool_output(str(error), success=False)
        if answer is None:
            return _tool_output(_UNANSWERED, success=True)
        answered = _ANSWERED.format(answer=answer)
        return _tool_output(answered, success=True)

    async def _decision(self, request: str, reason: str | None) -> Decision:
        because = f" Its reason: {reason}." if reason else ""
        question = _APPROVAL_QUESTION.format(request=request, reason=because)
        try:
            answer = await self._assignment.ask_user(question)
        except ValueError:
            # Another question is open; without an answer nothing is allowed.
            return "decline"
        if answer is None or not _approves(answer):
            return "decline"
        return "accept"

    async def _questions(self, params: UserInputParams) -> UserInputAnswers:
        answers: dict[str, UserAnswer] = {}
        for question in params.questions:
            try:
                answer = await self._assignment.ask_user(question.question)
            except ValueError:
                answer = None
            given = () if answer is None else (answer,)
            answers[question.id] = UserAnswer(answers=given)
        return UserInputAnswers(answers=answers)


def _tool_output(text: str, *, success: bool) -> ToolCallResult:
    content = InputText(text=text)
    return ToolCallResult(content_items=(content,), success=success)


def _approves(answer: str) -> bool:
    words = re.findall(r"\w+", answer.lower())
    return bool(words) and words[0] in _APPROVING_FIRST_WORDS


def _action(item: ThreadItem) -> str | None:
    match item:
        case CommandExecution():
            return _shorten(_command(item))
        case FileChange(changes=changes):
            names = ", ".join(Path(change.path).name for change in changes)
            return _shorten(f"edit {names}")
        case WebSearch(query=str(query)):
            return _shorten(f"web search {query}")
        case WebSearch():
            return "web search"
        case McpToolCall(server=server, tool=tool):
            return f"{server}.{tool}"
        case DynamicToolCall(tool=tool):
            return tool
        case _:
            return None


def _command(execution: CommandExecution) -> str:
    # Codex parses the command out of its shell wrapper.
    match execution.command_actions:
        case (ReadAction(name=name), *_):
            return f"read {name}"
        case (ListFilesAction(path=str(path)), *_):
            return f"list {path}"
        case (SearchAction(query=str(query)), *_):
            return f"search {query}"
        case (action, *_) if action.command:
            return f"run {_unwrapped(action.command)}"
        case _:
            return f"run {_unwrapped(execution.command)}"


def _unwrapped(command: str) -> str:
    # A command Codex runs outside its parsed actions arrives in its shell.
    wrapped = _SHELL_WRAPPER.match(command)
    return command if wrapped is None else wrapped["command"]


def _shorten(text: str) -> str:
    if len(text) <= _ACTION_LENGTH:
        return text
    return f"{text[: _ACTION_LENGTH - 1]}…"
