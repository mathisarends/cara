import importlib.util
import sys
from itertools import count
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

from harnessed import Plugin

from .library import BundleError

_MODULE_PREFIX = "cara_bundles"
_LOADS = count(1)


class LoadedPlugin(NamedTuple):
    plugin: Plugin
    module: str


def load_plugin(bundle: str, path: Path) -> LoadedPlugin:
    name = f"{_MODULE_PREFIX}.{bundle.replace('-', '_')}_{next(_LOADS)}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise BundleError(f"Cannot load {path.as_posix()}")
    module = importlib.util.module_from_spec(spec)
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
    classes = [value for value in vars(module).values() if isinstance(value, type)]
    defined = [
        plugin_class
        for plugin_class in classes
        if issubclass(plugin_class, Plugin)
        and plugin_class.__module__ == module.__name__
    ]
    if len(defined) != 1:
        raise BundleError(
            f"{path.as_posix()} must define exactly one Plugin subclass; "
            f"it defines {len(defined)}"
        )
    return defined[0]
