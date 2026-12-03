from cara.extensions.clock import Clock
from cara.extensions.language import Language
from cara.extensions.progress_updates import ProgressUpdates
from cara.extensions.thread_history import ThreadHistory
from cara.extensions.weather import Weather
from cara.extensions.web_search import WebSearch
from cara.llms import ModelSwitching
from cara.situation import Situation, SituationalAwareness

from .contribution import Contribution
from .core import Core


def assistant(core: Core) -> Contribution:
    """Answer in the user's language with what she knows of the world right now."""
    # Runtime plugins report into the situation; every conversation is shown it.
    situation = Situation()
    return Contribution(
        shared=(
            Language(core.settings.language),
            WebSearch(),
            Weather(),
            Clock(),
            SituationalAwareness(situation),
        ),
        conversation=(
            ModelSwitching(core.switchable_model),
            ProgressUpdates(),
            ThreadHistory(core.thread_store),
        ),
    )
