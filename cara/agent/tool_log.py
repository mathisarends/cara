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
        logger.info("%s> %s %s", prefix, name, _one_line(encoded))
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
            _one_line(result.text),
        )
        return result


_BACKGROUND_PREFIX = "[background] "
_MAX_DETAIL_CHARACTERS = 200


def _one_line(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= _MAX_DETAIL_CHARACTERS:
        return flat
    return flat[: _MAX_DETAIL_CHARACTERS - 3] + "..."
