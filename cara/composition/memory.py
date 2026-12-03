from cara.extensions.memory import Dreamer, Dreaming, Memory

from .contribution import Contribution
from .core import Core


def memory(core: Core) -> Contribution:
    """Show Cara her memory files and let her dream new facts into them at night.

    Compose this part last: the memory files change, and everything before them
    keeps the prompt prefix stable and cacheable.
    """
    root = core.paths.root
    dreamer = Dreamer(core.thread_store, core.switchable_model, root)
    dreaming = Dreaming(dreamer, core.settings.dreaming, core.paths.dreaming_state)
    return Contribution(runtime=(dreaming,), shared=(Memory(root),))
