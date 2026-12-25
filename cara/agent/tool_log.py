import json
import logging
import time

from harnessed import Plugin, hook
from harnessed.hooks import ExecuteTool, Next, Priority
from harnessed.models import ToolResult
from harnessed.models.values import to_dict

from .isolated import ISOLATED_TURN

logger = logging.getLogger(__name__)


class ToolLog(Plugin):
    @hook(ExecuteTool, priority=Priority.GUARD)
    async def _log_call(
        self, event: ExecuteTool, next_: Next[ToolResult]
    ) -> ToolResult:
        name = event.call.name
        prefix = _BACKGROUND_PREFIX if ISOLATED_TURN.get() else ""
        arguments = to_dict(event.call.arguments)
        encoded = json.dumps(arguments, ensure_ascii=False)
        logger.info(
            "%s> %s %s", prefix, name, one_line(encoded, _MAX_DETAIL_CHARACTERS)
        )
        started = time.perf_counter()
        result = await next_()
        elapsed_ms = (time.perf_counter() - started) * 1000
        level = logging.WARNING if result.is_error else logging.INFO
        logger.log(
            level,
            "%s< %s %s after %.0f ms: %s",
            prefix,
            name,
            result.status,
            elapsed_ms,
            one_line(result.text, _MAX_DETAIL_CHARACTERS),
        )
        return result


_BACKGROUND_PREFIX = "[background] "
_MAX_DETAIL_CHARACTERS = 200


def one_line(text: str, max_characters: int) -> str:
    flat = " ".join(text.split())
    if len(flat) <= max_characters:
        return flat
    return flat[: max_characters - 3] + "..."
