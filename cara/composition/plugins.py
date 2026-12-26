from collections.abc import Iterable
from dataclasses import dataclass

from harnessed import Plugin


@dataclass(frozen=True, slots=True)
class ChannelPlugins:
    services: tuple[Plugin | None, ...]
    turns: Plugin


def present_plugins(plugins: Iterable[Plugin | None]) -> list[Plugin]:
    return [plugin for plugin in plugins if plugin is not None]
