import asyncio
import logging
from functools import partial
from pathlib import Path

from harnessed import Plugin, PluginScope, hook

from cara.agent import AgentStarted
from cara.commands import (
    COMMAND_RECOGNITION,
    CollectCommands,
    CommandOutcome,
    RecognizedCommand,
)

from .pack import load_pack
from .phrasebook import Phrasebook, PhraseMatch

logger = logging.getLogger(__name__)

# Before the channels take input, so a phrase that fits no command stops the start.
_BEFORE_CHANNELS = -10


class PhraseCommands(Plugin):
    """Recognize direct commands by the phrases of one language.

    The phrases come from the pack Cara ships for ``language``, extended by
    the user's file at ``pack_extension``. They are bound to the commands the
    other plugins register, so a command exists only with its integration.
    """

    def __init__(self, language: str, pack_extension: Path) -> None:
        super().__init__()
        self._language = language
        self._pack_extension = pack_extension
        self._phrasebook: Phrasebook | None = None

    async def setup(self, scope: PluginScope) -> None:
        scope.provide(COMMAND_RECOGNITION, self._recognize)

    @hook(AgentStarted, priority=_BEFORE_CHANNELS)
    async def _check_phrases(self, event: AgentStarted) -> None:
        await self._bound_phrasebook()

    async def _recognize(self, transcript: str) -> RecognizedCommand | None:
        phrasebook = await self._bound_phrasebook()
        match = phrasebook.match(transcript)
        if match is None:
            return None
        run = partial(_run, match)
        return RecognizedCommand(match.command.name, run)

    async def _bound_phrasebook(self) -> Phrasebook:
        # Bound on first use: every plugin has registered its commands by then.
        if self._phrasebook is None:
            pack = await asyncio.to_thread(
                load_pack, self._language, self._pack_extension
            )
            collected = CollectCommands()
            await self.scope.dispatch(collected)
            self._phrasebook = Phrasebook.bind(pack, collected.commands)
        return self._phrasebook


async def _run(match: PhraseMatch) -> CommandOutcome:
    result = await match.command.handler(match.arguments)
    spoken = None
    if match.reply is not None:
        try:
            spoken = match.reply.format_map(result.values)
        except (LookupError, ValueError):
            # The command is done; a reply that does not fit its values must
            # not make it look failed.
            logger.exception("Cannot phrase the reply of %s", match.command.name)
    return CommandOutcome(result.summary, spoken)
