from collections.abc import Iterable

from harnessed import Plugin


def present_plugins(plugins: Iterable[Plugin | None]) -> list[Plugin]:
    # Optional plugins are None when cara.yml or the workspace leaves them out.
    return [plugin for plugin in plugins if plugin is not None]
