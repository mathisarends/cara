from collections.abc import Iterable

from harnessed import Plugin, SystemPrompt, hook
from harnessed.hooks import Next, PreStep, StepDecision
from harnessed.models import UserMessage
from harnessed.sessions import HistoryEntry

from cara.situation.situation import Situation, SituationReport

_INSTRUCTIONS = (
    "Messages wrapped in <situation> tags do not come from the user. Devices and "
    "services in the home add them to tell you what is going on around you, such "
    "as the music that is playing or the room the user is in. Each tag names its "
    "source; the latest tag of a source replaces the earlier ones, and since says "
    "when it became true. Use them to understand requests and answer naturally. "
    "Mention them only when they matter to what the user is asking, and never "
    "reply to a situation message on its own."
)
_OBSERVATION_PREFIX = "situation:"


class SituationalAwareness(Plugin):
    """Show the model the situation reports it has not seen yet, without starting a turn.

    Before every model step, each report that differs from the one the model
    history holds for its source is observed. Comparing with the history keeps
    a continued thread from repeating reports and repeats them after compaction.
    """

    def __init__(self, situation: Situation) -> None:
        super().__init__()
        self._situation = situation

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

    @hook(PreStep)
    async def _observe_changes(
        self, event: PreStep, next_: Next[StepDecision]
    ) -> StepDecision:
        session = event.session
        observed = _observed_texts(session.log.history_entries())
        for source, report in self._situation.reports().items():
            observation_source = _OBSERVATION_PREFIX + source
            message = _situation_message(source, report)
            if observed.get(observation_source) != message.text:
                session.observe(message, source=observation_source)
        return await next_()


def _observed_texts(entries: Iterable[HistoryEntry]) -> dict[str, str]:
    """The latest observation text per source that the model history still holds."""
    return {
        entry.observation.source: entry.message.text
        for entry in entries
        if entry.observation is not None
    }


def _situation_message(source: str, report: SituationReport) -> UserMessage:
    since = report.since.strftime("%Y-%m-%d %H:%M")
    text = f'<situation source="{source}" since="{since}">{report.text}</situation>'
    return UserMessage(text)
