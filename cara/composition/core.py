from dataclasses import dataclass

from cara.agent import ProactivePrompts
from cara.audio import AudioOutputFactory, SwitchableOutput
from cara.extensions.local_audio import LocalOutputFactory, LocalOutputSettings
from cara.extensions.sonos import SonosOutputFactory, SonosSettings
from cara.llms import SwitchableModel
from cara.settings import AnyAudioOutputSettings, CaraSettings, load_settings
from cara.situation import RoomRouting
from cara.threads import ThreadStore

from .paths import CaraPaths


@dataclass(frozen=True, slots=True)
class Core:
    """The settings and collaborators that several parts of Cara share."""

    settings: CaraSettings
    paths: CaraPaths
    thread_store: ThreadStore
    switchable_model: SwitchableModel
    switchable_output: SwitchableOutput
    # Present only when cara.yml configures rooms.
    room_routing: RoomRouting | None
    proactive_prompts: ProactivePrompts


def load_core(paths: CaraPaths) -> Core:
    settings = load_settings(paths.settings)
    thread_store = ThreadStore(paths.threads)
    switchable_model = SwitchableModel(settings.llms.models, settings.llms.default)
    output_factories = [
        _audio_output_factory(output_settings)
        for output_settings in settings.audio.outputs
    ]
    switchable_output = SwitchableOutput(output_factories, settings.audio.default)
    room_routing = None
    if settings.rooms:
        room_routing = RoomRouting(
            settings.rooms,
            default_output=settings.audio.default,
            select_output=switchable_output.select,
        )
    proactive_prompts = ProactivePrompts()
    return Core(
        settings,
        paths,
        thread_store,
        switchable_model,
        switchable_output,
        room_routing,
        proactive_prompts,
    )


def _audio_output_factory(
    output_settings: AnyAudioOutputSettings,
) -> AudioOutputFactory:
    match output_settings:
        case LocalOutputSettings():
            return LocalOutputFactory(output_settings)
        case SonosSettings():
            return SonosOutputFactory(output_settings)
