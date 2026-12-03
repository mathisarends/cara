from cara.extensions.listening_history import (
    ListeningHistory,
    ListeningStore,
    ListeningTools,
)

from .contribution import Contribution
from .core import Core


def listening(core: Core) -> Contribution:
    """Archive what the user plays on Spotify, for Cara to learn their taste from."""
    listening_store = ListeningStore(core.paths.listening)
    listening_history = ListeningHistory(
        listening_store, core.settings.listening_history
    )
    return Contribution(
        runtime=(listening_history,),
        shared=(ListeningTools(listening_store),),
    )
