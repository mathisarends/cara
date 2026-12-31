from pydantic import validate_call

from cara.integrations import Integration

from .history import ListeningHistory
from .settings import SpotifySettings


@validate_call
def create_integration(settings: SpotifySettings) -> Integration:
    if not settings.history.enabled:
        return Integration(name="spotify")

    return Integration(
        name="spotify",
        workers=(ListeningHistory(settings.history.interval_seconds),),
    )
