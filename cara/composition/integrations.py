import logging
from collections.abc import Mapping
from importlib.metadata import entry_points
from pathlib import Path

from pydantic import JsonValue

from cara.extras import Extra, MissingExtraError, require_extra
from cara.integrations import Integration
from cara.runtime import (
    IntegrationError,
    IntegrationTools,
    WorkerSupervisor,
    integration_boundary,
)
from cara.timeline import Timeline

logger = logging.getLogger(__name__)


def build_integrations(
    root: Path, settings: Mapping[str, JsonValue]
) -> tuple[WorkerSupervisor, IntegrationTools | None]:
    timeline = Timeline(root / "timeline.sqlite3")
    supervisor = WorkerSupervisor(timeline)
    if not settings:
        return supervisor, None
    integrations: list[Integration] = []
    errors: dict[str, str] = {}
    for name, options in settings.items():
        try:
            integration = _load(name, options)
        except (IntegrationError, MissingExtraError) as error:
            errors[name] = f"disabled ({error})"
            logger.warning("Integration %s %s", name, errors[name])
            continue
        if not integration.workers and not integration.plugins:
            continue
        for worker in integration.workers:
            supervisor.register(name, worker)
        integrations.append(integration)
    if not integrations and not errors:
        return supervisor, None
    return supervisor, IntegrationTools(integrations, errors, supervisor, timeline)


def _load(name: str, options: JsonValue) -> Integration:
    with integration_boundary():
        matches = entry_points(group="cara.integrations", name=name)
    if not matches:
        raise IntegrationError("no installed provider")
    if len(matches) > 1:
        raise IntegrationError("multiple installed providers")
    if name == "spotify":
        require_extra(Extra.SPOTIFY, "Spotify listening history")
    with integration_boundary():
        factory = matches[name].load()
        integration = factory(options)
        if not isinstance(integration, Integration) or integration.name != name:
            raise ValueError("Invalid integration")
        names = {worker.name for worker in integration.workers}
        if len(names) != len(integration.workers):
            raise ValueError("Duplicate worker names")
    return integration
