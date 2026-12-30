from datetime import datetime, time
from pathlib import Path

import pytest
from pydantic import ValidationError

from cara.audio.local import LocalOutputSettings
from cara.audio.sonos import SonosSettings
from cara.settings import AudioSettings, CaraSettings, load_settings
from cara.threads import ThreadSettings


@pytest.mark.parametrize(
    ("last_active", "now", "starts_new"),
    [
        ("2026-12-01T23:30", "2026-12-02T01:30", False),
        ("2026-12-01T23:30", "2026-12-02T04:10", True),
        ("2026-12-02T04:30", "2026-12-02T07:00", False),
        ("2026-12-02T08:00", "2026-12-02T12:00", True),
        ("2026-12-02T08:00", "2026-12-02T11:59", False),
    ],
)
def test_thread_ends_after_idle_hours_or_at_the_start_of_the_day(
    last_active, now, starts_new
):
    settings = ThreadSettings(idle_hours=4, day_starts_at=time(4, 0))

    result = settings.starts_new_thread(_local(last_active), _local(now))

    assert result is starts_new


def test_the_example_configuration_loads_without_retired_sections(caplog):
    example = Path(__file__).parents[2] / "examples" / "cara.yml"

    settings = load_settings(example)

    assert settings.openai_live == CaraSettings().openai_live
    assert not caplog.messages


def test_live_video_is_opt_in_and_selects_webrtc():
    audio = CaraSettings.model_validate({"openai_live": {}})
    video = CaraSettings.model_validate({"openai_live": {"video": True}})
    assert audio.openai_live.video is False
    assert audio.openai_live.transport == "websocket"
    assert video.openai_live.transport == "webrtc"


def test_live_video_rejects_duplicate_local_device_indices():
    camera = {"device": 1, "additional": {"side": {"device": 1}}}
    with pytest.raises(ValidationError, match="Duplicate camera device"):
        CaraSettings.model_validate({"camera": camera})


@pytest.mark.parametrize(
    ("field", "value"),
    [("transport", "websocket"), ("model", "gpt-live-1.1")],
)
def test_live_video_rejects_audio_only_settings(field, value):
    with pytest.raises(ValidationError, match=r"openai_live\.video requires"):
        CaraSettings.model_validate({"openai_live": {"video": True, field: value}})


def test_settings_name_the_retired_sections_they_ignore(tmp_path, caplog):
    path = tmp_path / "cara.yml"
    path.write_text(
        "language: de\n"
        "commands: {language: en}\n"
        "deepgram: {tts_model: flux-janine-de}\n"
        "acknowledgements: null\n",
        encoding="utf-8",
    )

    settings = load_settings(path)

    assert settings == CaraSettings(language="de")
    assert "acknowledgements, commands, deepgram" in caplog.text


def test_settings_load_from_yaml_and_reject_an_unquoted_time(tmp_path):
    path = tmp_path / "cara.yml"
    assert load_settings(path).threads == ThreadSettings()

    path.write_text(
        'threads:\n  idle_hours: 2\n  day_starts_at: "05:30"\n'
        "automations:\n  catch_up_hours: 1.5\n",
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.threads.idle_hours == 2
    assert settings.threads.day_starts_at == time(5, 30)
    assert settings.automations.catch_up_hours == 1.5

    path.write_text("threads:\n  day_starts_at: 5:30\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="quote the time"):
        load_settings(path)


def test_audio_outputs_load_by_type_and_require_a_listed_unique_default(tmp_path):
    path = tmp_path / "cara.yml"
    assert load_settings(path).audio.outputs == (LocalOutputSettings(),)

    path.write_text(
        "audio:\n"
        "  default: wohnzimmer\n"
        "  outputs:\n"
        "    - {type: local, description: Desk speaker}\n"
        "    - {type: sonos, name: wohnzimmer, ip_address: 192.168.1.42}\n",
        encoding="utf-8",
    )
    audio = load_settings(path).audio

    assert audio.outputs == (
        LocalOutputSettings(description="Desk speaker"),
        SonosSettings(name="wohnzimmer", ip_address="192.168.1.42"),
    )
    with pytest.raises(ValidationError, match="not a listed output"):
        AudioSettings(default="kitchen")
    with pytest.raises(ValidationError, match="must be unique: local"):
        AudioSettings(outputs=(LocalOutputSettings(), LocalOutputSettings()))


def test_a_node_device_requires_a_token_for_its_node():
    devices = {
        "audio": {
            "inputs": {"local": None, "buero": "node"},
            "outputs": [{"type": "local"}, {"type": "node", "name": "buero"}],
        },
        "rooms": {
            "flur": {
                "name": "Flur",
                "microphones": ["local"],
                "speech_output": "local",
            },
            "buero": {
                "name": "Büro",
                "microphones": ["buero"],
                "speech_output": "buero",
            },
        },
    }
    tokens = {"nodes": {"tokens": {"buero": "a-token-of-sixteen-characters"}}}

    with pytest.raises(ValidationError, match=r"without a token.*buero"):
        CaraSettings.model_validate(devices)
    settings = CaraSettings.model_validate(devices | tokens)

    assert settings.audio.node_names == {"buero"}


def _local(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone()
