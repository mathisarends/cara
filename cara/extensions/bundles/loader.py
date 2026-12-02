import importlib.util
import sys
from itertools import count
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

from harnessed import Plugin

from cara.extensions.bundles.library import BundleError

_MODULE_PREFIX = "cara_bundles"
# Every load gets a module name of its own, so a reload never reuses old code.
_LOADS = count(1)


class LoadedPlugin(NamedTuple):
    plugin: Plugin
    module: str


def load_plugin(bundle: str, path: Path) -> LoadedPlugin:
    """Execute a bundle's plugin.py and construct the one plugin it defines."""
    name = f"{_MODULE_PREFIX}.{bundle.replace('-', '_')}_{next(_LOADS)}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise BundleError(f"Cannot load {path.as_posix()}")
    module = importlib.util.module_from_spec(spec)
    # Dataclasses, Pydantic and typing resolve a class's module through sys.modules.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        plugin_class = _plugin_class(module, path)
        return LoadedPlugin(plugin_class(), name)
    except BaseException:
        sys.modules.pop(name, None)
        raise


def unload_module(module: str) -> None:
    sys.modules.pop(module, None)


def _plugin_class(module: ModuleType, path: Path) -> type[Plugin]:
    defined = [
        value
        for value in vars(module).values()
        if isinstance(value, type)
        and issubclass(value, Plugin)
        and value.__module__ == module.__name__
    ]
    if len(defined) != 1:
        raise BundleError(
            f"{path.as_posix()} must define exactly one Plugin subclass; "
            f"it defines {len(defined)}"
        )
    return defined[0]
