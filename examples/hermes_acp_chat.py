# /// script
# requires-python = ">=3.14"
# dependencies = ["agent-client-protocol==1.1.0"]
# ///

import argparse
import asyncio
import os
import sys
from contextlib import AsyncExitStack, suppress
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import cast

from acp import PROTOCOL_VERSION, Agent, Client, RequestError, spawn_agent_process
from acp.schema import (
    AgentMessageChunk,
    AllowedOutcome,
    DeniedOutcome,
    PermissionOption,
    RequestPermissionResponse,
    TextContentBlock,
    ToolCallUpdate,
)


class _TerminalClient:
    async def session_update(
        self,
        session_id: str,  # noqa: ARG002 -- named by the ACP client protocol
        update: object,
        **_kwargs: object,
    ) -> None:
        if isinstance(update, AgentMessageChunk) and isinstance(
            update.content, TextContentBlock
        ):
            print(update.content.text, end="", flush=True)

    async def request_permission(
        self,
        session_id: str,  # noqa: ARG002 -- named by the ACP client protocol
        tool_call: ToolCallUpdate,
        options: list[PermissionOption],
        **_kwargs: object,
    ) -> RequestPermissionResponse:
        title = tool_call.title or tool_call.tool_call_id
        print(f"\n[Permission denied for {title}]", file=sys.stderr)
        for option in options:
            if option.kind == "reject_once":
                outcome = AllowedOutcome(option_id=option.option_id)
                return RequestPermissionResponse(outcome=outcome)
        cancelled = DeniedOutcome()
        return RequestPermissionResponse(outcome=cancelled)


async def _open_session(agent_connection: Agent, session_cwd: str) -> str:
    async with asyncio.timeout(60):
        initialized = await agent_connection.initialize(
            protocol_version=PROTOCOL_VERSION
        )
        if initialized.protocol_version != PROTOCOL_VERSION:
            raise ConnectionError(
                f"Unsupported ACP version {initialized.protocol_version}"
            )
        session = await agent_connection.new_session(cwd=session_cwd, mcp_servers=[])
    return session.session_id


async def _send_prompt(agent_connection: Agent, session_id: str, message: str) -> None:
    content = TextContentBlock(text=message)
    print("Hermes> ", end="", flush=True)
    try:
        response = await agent_connection.prompt(
            session_id=session_id, prompt=[content]
        )
    except asyncio.CancelledError:
        with suppress(ConnectionError, TimeoutError):
            async with asyncio.timeout(1):
                await agent_connection.cancel(session_id=session_id)
        raise
    finally:
        print(flush=True)

    if response.stop_reason != "end_turn":
        print(f"[{response.stop_reason}]", file=sys.stderr)


def _chat(agent_command: list[str], session_cwd: str) -> None:
    terminal_client = _TerminalClient()
    # The SDK routes missing callbacks itself. This client advertises no optional
    # capabilities.
    agent_process = spawn_agent_process(
        cast(Client, terminal_client),
        *agent_command,
        env=os.environ,
        transport_kwargs={"stderr": None},
    )

    # Keep terminal input on the main thread and reuse one event loop for ACP.
    with asyncio.Runner() as runner:
        process_stack = AsyncExitStack()
        try:
            agent_connection, _ = runner.run(
                process_stack.enter_async_context(agent_process)
            )
            session_id = runner.run(_open_session(agent_connection, session_cwd))
            print(
                f"Connected to Hermes over ACP ({session_id}). Type /exit to quit.",
                flush=True,
            )

            while True:
                message = input("You> ")
                command = message.strip()
                if command == "/exit":
                    return
                if command:
                    runner.run(_send_prompt(agent_connection, session_id, message))
        finally:
            runner.run(process_stack.aclose())


def _main() -> int:
    current_directory = Path.cwd()
    parser = argparse.ArgumentParser(
        description="Chat with Hermes Agent over ACP stdio."
    )
    parser.add_argument(
        "--cwd",
        default=str(current_directory),
        help="absolute workspace path on the agent host",
    )
    parser.add_argument(
        "agent_command",
        nargs="*",
        help="ACP launch command after -- (default: hermes acp)",
    )
    args = parser.parse_args()
    if not (
        PurePosixPath(args.cwd).is_absolute() or PureWindowsPath(args.cwd).is_absolute()
    ):
        parser.error("--cwd must be an absolute path on the agent host")
    agent_command = args.agent_command or ["hermes", "acp"]

    try:
        _chat(agent_command, args.cwd)
    except EOFError:
        print()
    except KeyboardInterrupt:
        print()
        return 130
    except FileNotFoundError:
        print(
            f"Could not start {agent_command[0]!r}. Check the command or "
            f"pass its full path after --.",
            file=sys.stderr,
        )
        return 1
    except TimeoutError:
        print(
            "ACP initialization timed out. Check that the command starts "
            "a stdio ACP server.",
            file=sys.stderr,
        )
        return 1
    except RequestError as error:
        print(f"ACP error {error.code} ({error})", file=sys.stderr)
        if isinstance(error.data, dict):
            details = error.data.get("details")
            if isinstance(details, str):
                print(details, file=sys.stderr)
        return 1
    except OSError as error:
        print(f"ACP error ({error})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main())
