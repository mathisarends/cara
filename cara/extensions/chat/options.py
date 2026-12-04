import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from pathlib import Path


class EffectPolicy(StrEnum):
    """What the chat does with a tool call that would act on the real home."""

    ASK = "ask"
    ALLOW = "allow"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class ChatOptions:
    """How a text chat with Cara runs, as given on the command line."""

    # The Cara directory the chat runs in, seeded from source.
    home: Path
    source: Path
    reset: bool
    # A model name from cara.yml to start with instead of the configured default.
    model: str | None
    # Messages sent in order instead of reading the terminal.
    messages: tuple[str, ...]
    # How long to stay for reminders and background results after the last message.
    wait: timedelta
    effects: EffectPolicy
    # Whether a person answers at the terminal, so the chat can ask them.
    interactive: bool


def parse_chat_options(argv: Sequence[str]) -> ChatOptions:
    """Read the options of ``python -m cara chat`` from ``argv``."""
    parser = argparse.ArgumentParser(
        prog="python -m cara chat",
        description=(
            "Chat with Cara in the terminal. Replies show what she would say "
            "aloud, the tools she called and what would sound wrong when spoken."
        ),
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=Path.home() / ".cara-chat",
        help="Cara directory to chat in; seeded from --source on first use",
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=Path.home() / ".cara",
        help="Cara directory whose settings, memory and skills seed the chat",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="seed the chat directory again, dropping its threads and changes",
    )
    parser.add_argument("--model", help="model name from cara.yml to start with")
    parser.add_argument(
        "-m",
        "--message",
        action="append",
        default=[],
        dest="messages",
        help="send this message instead of reading the terminal; repeatable",
    )
    parser.add_argument(
        "--wait",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="stay this long after the last message for reminders and task results",
    )
    parser.add_argument(
        "--effects",
        type=EffectPolicy,
        choices=list(EffectPolicy),
        help=(
            "shell commands, camera and speaker volume act on the real home: "
            "ask (default at a terminal), allow, or deny (default otherwise)"
        ),
    )
    args = parser.parse_args(argv)
    interactive = not args.messages and sys.stdin.isatty()
    effects = args.effects
    if effects is None:
        effects = EffectPolicy.ASK if interactive else EffectPolicy.DENY
    if effects is EffectPolicy.ASK and not interactive:
        parser.error("--effects ask needs a terminal; use allow or deny")
    return ChatOptions(
        home=args.home.expanduser(),
        source=args.source.expanduser(),
        reset=args.reset,
        model=args.model,
        messages=tuple(args.messages),
        wait=timedelta(seconds=args.wait),
        effects=effects,
        interactive=interactive,
    )
