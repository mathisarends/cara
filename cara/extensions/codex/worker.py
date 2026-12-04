import asyncio
import logging
import re
from collections import deque
from pathlib import Path

from cara.tasks import TaskActivity, TaskAssignment

from .app_server import CodexAppServer, JsonObject
from .errors import CodexError
from .settings import CodexSettings
from .threads import CodexThreads
from .worktrees import TaskDirectories, TaskDirectory

logger = logging.getLogger(__name__)

# How many of the latest actions the progress names.
_RECENT_ACTIONS = 5
_ACTION_LENGTH = 80
_INTERRUPT_TIMEOUT_SECONDS = 10.0
# The first word of an answer that allows what Codex asked for.
_APPROVALS = frozenset({"yes", "y", "ja", "ok", "okay"})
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
_ASK_USER_TOOL = {
    "type": "function",
    "name": "ask_user",
    "description": (
        "Ask the user a question through Cara and wait for the answer. Ask "
        "only when the result depends on a decision that only the user can "
        "make, such as a budget or a preference."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"question": {"type": "string"}},
        "required": ["question"],
        "additionalProperties": False,
    },
}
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
        self._turn: asyncio.Future[JsonObject] | None = None
        self._queued: list[str] = []
        self._ended = False
        self._steps = 0
        self._recent_actions: deque[str] = deque(maxlen=_RECENT_ACTIONS)
        self._latest_note: str | None = None
        self._final_message: str | None = None
        # The text of the message Codex is writing now.
        self._writing: list[str] = []

    @property
    def activity(self) -> TaskActivity:
        writing = "".join(self._writing).strip()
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

    def notify(self, method: str, params: JsonObject) -> None:
        match method:
            case "item/started":
                action = _action(params["item"])
                if action is not None:
                    self._steps += 1
                    self._recent_actions.append(action)
            case "item/agentMessage/delta":
                self._writing.append(params.get("delta", ""))
            case "item/completed":
                self._complete(params["item"])
            case "turn/completed":
                if self._turn is not None and not self._turn.done():
                    self._turn.set_result(params["turn"])
            case _:
                pass

    async def answer(self, method: str, params: JsonObject) -> JsonObject:
        reason = _reason(params)
        match method:
            case "item/tool/call":
                return await self._call_tool(params)
            case "item/commandExecution/requestApproval":
                command = params.get("command") or "a command"
                request = f"The task wants to run {command}."
                return {"decision": await self._decision(request, reason)}
            case "item/fileChange/requestApproval":
                request = "The task wants to change files."
                return {"decision": await self._decision(request, reason)}
            case "item/permissions/requestApproval":
                request = "The task asks for more permissions."
                allowed = await self._decision(request, reason) == "accept"
                granted = params.get("permissions", {}) if allowed else {}
                return {"permissions": granted, "scope": "turn"}
            case "item/tool/requestUserInput":
                return await self._questions(params)
            case "mcpServer/elicitation/request":
                return {"action": "decline", "content": None, "_meta": None}
            case _:
                raise CodexError(f"Cara does not support {method}")

    def disconnect(self, error: CodexError) -> None:
        if self._turn is not None and not self._turn.done():
            self._turn.set_exception(error)

    async def _open_thread(self, directory: Path) -> str:
        session_id = self._assignment.session_id
        options: JsonObject = {
            "cwd": str(directory),
            "sandbox": self._settings.sandbox,
            "approvalPolicy": self._settings.approval_policy,
            "approvalsReviewer": self._settings.approvals_reviewer,
        }
        if self._settings.model is not None:
            options["model"] = self._settings.model
        thread_id = await self._codex_threads.thread_id(session_id)
        if thread_id is not None:
            try:
                await self._app_server.request(
                    "thread/resume", {"threadId": thread_id, **options}
                )
            except CodexError:
                logger.warning(
                    "Codex cannot resume thread %s; starting anew", thread_id
                )
            else:
                return thread_id
        started = await self._app_server.request(
            "thread/start",
            {
                **options,
                "developerInstructions": _INSTRUCTIONS,
                "dynamicTools": [_ASK_USER_TOOL],
            },
        )
        thread_id = started["thread"]["id"]
        await self._codex_threads.remember(session_id, thread_id)
        return thread_id

    async def _work(
        self, thread_id: str, prompt: str, turn: asyncio.Future[JsonObject]
    ) -> JsonObject:
        prompt_input = _text_input(prompt)
        started = await self._app_server.request(
            "turn/start", {"threadId": thread_id, "input": [prompt_input]}
        )
        self._turn_id = started["turn"]["id"]
        while self._queued:
            message = self._queued.pop(0)
            await self._steer_turn(message)
        try:
            return await turn
        except asyncio.CancelledError:
            await self._interrupt(thread_id)
            raise

    async def _steer_turn(self, message: str) -> bool:
        message_input = _text_input(message)
        try:
            await self._app_server.request(
                "turn/steer",
                {
                    "threadId": self._thread_id,
                    "input": [message_input],
                    "expectedTurnId": self._turn_id,
                },
            )
        except CodexError:
            # The turn has ended in the meantime.
            return False
        return True

    async def _interrupt(self, thread_id: str) -> None:
        try:
            async with asyncio.timeout(_INTERRUPT_TIMEOUT_SECONDS):
                await self._app_server.request(
                    "turn/interrupt", {"threadId": thread_id, "turnId": self._turn_id}
                )
        except (CodexError, TimeoutError):
            logger.warning("Codex did not confirm stopping thread %s", thread_id)

    def _complete(self, item: JsonObject) -> None:
        if item.get("type") != "agentMessage":
            return
        self._writing.clear()
        text = item.get("text", "").strip()
        if text:
            self._latest_note = text
            self._final_message = text

    def _result(self, turn: JsonObject, directory: TaskDirectory) -> str:
        status = turn.get("status")
        if status == "failed":
            error = turn.get("error") or {}
            raise RuntimeError(error.get("message") or "The Codex turn failed")
        if status != "completed":
            raise RuntimeError(f"The Codex turn ended as {status}")
        text = self._final_message or ""
        if directory.branch is None:
            return text
        return f"{text}\n\nThe work is on the branch {directory.branch}."

    async def _call_tool(self, params: JsonObject) -> JsonObject:
        if params.get("tool") != "ask_user":
            return _tool_output(
                f"There is no tool {params.get('tool')!r}", success=False
            )
        arguments = params.get("arguments") or {}
        question = str(arguments.get("question", "")).strip()
        if not question:
            return _tool_output("ask_user needs a question", success=False)
        try:
            answer = await self._assignment.ask_user(question)
        except ValueError as error:
            return _tool_output(str(error), success=False)
        if answer is None:
            return _tool_output(_UNANSWERED, success=True)
        answered = _ANSWERED.format(answer=answer)
        return _tool_output(answered, success=True)

    async def _decision(self, request: str, reason: str) -> str:
        question = _APPROVAL_QUESTION.format(request=request, reason=reason)
        try:
            answer = await self._assignment.ask_user(question)
        except ValueError:
            # Another question is open; without an answer nothing is allowed.
            return "decline"
        if answer is None or not _approves(answer):
            return "decline"
        return "accept"

    async def _questions(self, params: JsonObject) -> JsonObject:
        answers: JsonObject = {}
        for question in params.get("questions", []):
            try:
                answer = await self._assignment.ask_user(question["question"])
            except ValueError:
                answer = None
            answers[question["id"]] = {"answers": [] if answer is None else [answer]}
        return {"answers": answers}


def _text_input(text: str) -> JsonObject:
    return {"type": "text", "text": text, "text_elements": []}


def _tool_output(text: str, *, success: bool) -> JsonObject:
    return {"contentItems": [{"type": "inputText", "text": text}], "success": success}


def _reason(params: JsonObject) -> str:
    reason = params.get("reason")
    return f" Its reason: {reason}." if reason else ""


def _approves(answer: str) -> bool:
    words = re.findall(r"\w+", answer.lower())
    return bool(words) and words[0] in _APPROVALS


def _action(item: JsonObject) -> str | None:
    match item.get("type"):
        case "commandExecution":
            return _shorten(_command(item))
        case "fileChange":
            names = [Path(change["path"]).name for change in item.get("changes", [])]
            return _shorten(f"edit {', '.join(names)}")
        case "webSearch":
            query = item.get("query")
            return _shorten(f"web search {query}") if query else "web search"
        case "mcpToolCall":
            return f"{item.get('server')}.{item.get('tool')}"
        case "dynamicToolCall":
            return str(item.get("tool"))
        case _:
            return None


def _command(item: JsonObject) -> str:
    # Codex parses the command out of its shell wrapper.
    match item.get("commandActions") or [{}]:
        case [{"type": "read", "name": str(name)}, *_]:
            return f"read {name}"
        case [{"type": "listFiles", "path": str(path)}, *_]:
            return f"list {path}"
        case [{"type": "search", "query": str(query)}, *_]:
            return f"search {query}"
        case [{"command": str(command)}, *_]:
            return f"run {_unwrapped(command)}"
        case _:
            return f"run {_unwrapped(item.get('command', ''))}"


def _unwrapped(command: str) -> str:
    # A command Codex runs outside its parsed actions arrives in its shell.
    wrapped = _SHELL_WRAPPER.match(command)
    return command if wrapped is None else wrapped["command"]


def _shorten(text: str) -> str:
    if len(text) <= _ACTION_LENGTH:
        return text
    return f"{text[: _ACTION_LENGTH - 1]}…"
