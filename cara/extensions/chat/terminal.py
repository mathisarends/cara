import asyncio
import json
import sys
import threading
from collections.abc import Iterable
from typing import Any

from rich.console import Console
from rich.text import Text

from cara.voice import SpeechFinding

# Tool arguments and results are cut to this many characters on their line.
_MAX_DETAIL_CHARACTERS = 220
_YES = ("y", "yes", "j", "ja")


class ChatTerminal:
    """The chat's input lines and how a turn shows up in the terminal.

    Lines come from ``messages`` when given, otherwise from standard input.
    Spoken text streams as it arrives; tool calls, findings and timings appear
    as indented lines between and after it.
    """

    def __init__(self, messages: Iterable[str] = (), *, interactive: bool) -> None:
        self._scripted = tuple(messages)
        self._interactive = interactive
        self._console = Console(highlight=False, soft_wrap=True)
        self._lines: asyncio.Queue[str | None] | None = None
        # Whether the cursor sits after streamed text rather than at a line start.
        self._mid_line = False

    @property
    def interactive(self) -> bool:
        return self._interactive

    async def next_line(self) -> str | None:
        """The next message or command; None once the input has ended."""
        lines = self._lines
        if lines is None:
            lines = self._open_lines()
        if self._interactive:
            self._end_line()
            self._console.print(Text("you> ", style="bold cyan"), end="")
            # Until the line arrives; a turn of Cara's own first breaks the line.
            self._mid_line = True
        line = await lines.get()
        self._mid_line = False
        return line

    async def confirm(self, question: str) -> bool:
        """Ask the person at the terminal a yes-or-no question."""
        self._end_line()
        self._console.print(Text(f"  ? {question} [y/N] ", style="bold yellow"), end="")
        lines = self._lines
        if lines is None:
            lines = self._open_lines()
        answer = await lines.get()
        return answer is not None and answer.strip().lower() in _YES

    def user(self, text: str) -> None:
        self._end_line()
        self._console.print(Text.assemble(("you> ", "bold cyan"), text))

    def proactive(self, prompt: str) -> None:
        self._end_line()
        self._console.print(Text(f"[Cara starts a turn] {prompt}", style="cyan dim"))

    def spoken(self, text: str) -> None:
        if not self._mid_line:
            self._console.print(Text("cara> ", style="bold magenta"), end="")
            text = text.lstrip()
        self._console.print(Text(text), end="")
        self._mid_line = True

    def tool_requested(self, name: str, arguments: dict[str, Any]) -> None:
        self._end_line()
        detail = _shortened(json.dumps(arguments, ensure_ascii=False))
        self._console.print(Text(f"  > {name} {detail}", style="dim"))

    def tool_finished(self, name: str, status: str, result: str) -> None:
        style = "dim" if status == "ok" else "red"
        line = f"  < {name} {status}: {_shortened(result)}"
        self._console.print(Text(line, style=style))

    def findings(self, findings: Iterable[SpeechFinding]) -> None:
        self._end_line()
        for finding in findings:
            line = f"  ! {finding.rule}: {finding.excerpt}"
            self._console.print(Text(line, style="yellow"))

    def note(self, text: str) -> None:
        self._end_line()
        self._console.print(Text(f"  {text}", style="dim"))

    def error(self, text: str) -> None:
        self._end_line()
        self._console.print(Text(f"  x {text}", style="bold red"))

    def _end_line(self) -> None:
        if self._mid_line:
            self._console.print()
            self._mid_line = False

    def _open_lines(self) -> asyncio.Queue[str | None]:
        lines: asyncio.Queue[str | None] = asyncio.Queue()
        self._lines = lines
        if self._scripted:
            for message in self._scripted:
                lines.put_nowait(message)
            lines.put_nowait(None)
            return lines
        loop = asyncio.get_running_loop()
        # input() blocks, so a daemon thread reads and never holds up the exit.
        reader = threading.Thread(
            target=_read_standard_input, args=(loop, lines), daemon=True
        )
        reader.start()
        return lines


def _read_standard_input(
    loop: asyncio.AbstractEventLoop, lines: asyncio.Queue[str | None]
) -> None:
    try:
        for line in sys.stdin:
            loop.call_soon_threadsafe(lines.put_nowait, line.rstrip("\r\n"))
        loop.call_soon_threadsafe(lines.put_nowait, None)
    except RuntimeError:
        pass  # The chat has ended and closed its event loop.


def _shortened(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= _MAX_DETAIL_CHARACTERS:
        return flat
    return flat[: _MAX_DETAIL_CHARACTERS - 3] + "..."
