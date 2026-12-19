from collections.abc import Iterable

from harnessed import Plugin


def present_plugins(plugins: Iterable[Plugin | None]) -> list[Plugin]:
    return [plugin for plugin in plugins if plugin is not None]
