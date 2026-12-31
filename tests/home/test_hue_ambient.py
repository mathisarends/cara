import asyncio
import json
import struct
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid5

import httpx2
import pytest
from doubles import RecordingAudioOutput, settle
from harnessed import ToolError
from harnessed.kernel import Scope
from hueify.entertainment.dtls import DtlsPskConnection

from cara.audio import AudioFormat
from cara.home.hue import BeatSyncSettings, HueActivity, HueBeatSync
from cara.home.hue.glow import VoiceGlow, ambient_brightness
from cara.home.hue.rules import Activity
from cara.voice.backend import BackendAudioFrame, TurnRef
from cara.voice.lifecycle import (
    AssistantSpeechStarted,
    AssistantTurnStarted,
    SessionStarted,
    UserSpeechStarted,
    UserTurnStarted,
    VoiceOpening,
    VoiceTurnInterrupted,
)
from cara.voice.loop.playback import PlaybackController

_MORE_EVENTS_THAN_A_WATCH_BUFFERS = 300


class _Events(httpx2.AsyncByteStream):
    def __init__(self):
        self.messages = asyncio.Queue()

    async def __aiter__(self):
        while (message := await self.messages.get()) is not None:
            yield message


class _Bridge:
    def __init__(self, monkeypatch):
        self.room_id, self.area_id = str(UUID(int=1)), str(UUID(int=2))
        self.lights: list[dict[str, Any]] = []
        self.services = []
        self.channels = []
        self.events = _Events()
        self.writes = []
        self.reads = []
        self.frames = []
        self.area_status = "inactive"
        for name in ("Desk", "Shelf"):
            lamp_id, device_id, service_id = (
                str(uuid5(NAMESPACE_DNS, f"{name}.{kind}"))
                for kind in ("lamp", "device", "service")
            )
            owner = {"rtype": "device", "rid": device_id}
            self.lights.append(
                {
                    "id": lamp_id,
                    "metadata": {"name": name},
                    "owner": owner,
                    "on": {"on": True},
                    "dimming": {"brightness": 40},
                    "color": {"xy": {"x": 0.6, "y": 0.35}},
                }
            )
            self.services.append({"id": service_id, "owner": owner})
            self.channels.append(
                {
                    "channel_id": len(self.channels),
                    "position": {"x": 0, "y": 0, "z": 0},
                    "members": [
                        {
                            "service": {"rtype": "entertainment", "rid": service_id},
                            "index": 0,
                        }
                    ],
                }
            )
        monkeypatch.setenv("HUE_BRIDGE_IP", "127.0.0.1")
        monkeypatch.setenv("HUE_APP_KEY", "offline-ambient-tests")
        monkeypatch.setenv("HUE_CLIENT_KEY", "00" * 16)

        async def send(_client, request, **kwargs):
            if request.url.path.startswith("/eventstream"):
                return httpx2.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    stream=self.events,
                    request=request,
                )
            path = request.url.path.removeprefix("/clip/v2/resource/")
            if request.method == "GET":
                kind = path.partition("/")[0]
                self.reads.append(kind)
                data = {
                    "light": self.lights,
                    "entertainment": self.services,
                    "room": [
                        {
                            "id": self.room_id,
                            "metadata": {"name": "Office", "archetype": "office"},
                            "children": [lamp["owner"] for lamp in self.lights],
                        }
                    ],
                    "entertainment_configuration": [
                        {
                            "id": self.area_id,
                            "metadata": {"name": "Screen"},
                            "channels": self.channels,
                            "status": self.area_status,
                        }
                    ],
                }[kind]
            else:
                body = json.loads(request.content)
                self.writes.append((path, body))
                if path.startswith("light/"):
                    index = next(
                        i
                        for i, lamp in enumerate(self.lights)
                        if lamp["id"] == path.split("/")[1]
                    )
                    self.change(index, dimming=body["dimming"])
                data = []
            return httpx2.Response(200, json={"data": data}, request=request)

        async def connect(*args, **kwargs):
            return self

        monkeypatch.setattr(httpx2.AsyncClient, "send", send)
        monkeypatch.setattr(DtlsPskConnection, "connect", connect)

    def send(self, packet):
        assert packet[:9] == b"HueStream"
        assert packet[16:52].decode() == self.area_id
        self.frames.append(
            {
                channel: (r, g, b)
                for channel, r, g, b in struct.iter_unpack(">BHHH", packet[52:])
            }
        )

    def close(self):
        pass

    def change_unnoticed(self, index, **fields):
        self.lights[index].update(fields)

    def change(self, index, **fields):
        self.change_unnoticed(index, **fields)
        lamp = self.lights[index]
        payload = [{"data": [{"id": lamp["id"], "type": "light", **fields}]}]
        self.events.messages.put_nowait(f"data: {json.dumps(payload)}\n\n".encode())


async def _until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


def _plugin(tmp_path, beat_sync=None):
    rules = tmp_path / "hue.yaml"
    rules.write_text(
        "listening: &rules [{kind: room, target: Office, action: ambient}]\n"
        "thinking: *rules\nspeaking: *rules\n"
    )
    return HueActivity(rules, beat_sync=beat_sync)


def test_syllables_stand_apart_even_at_the_limits_of_the_dimmer():
    glow = VoiceGlow()
    voice = 1.0
    glow.show(Activity.SPEAKING, lambda: voice, 0)
    accent = glow.sample(0.06)
    voice = 0.0
    pause = glow.sample(0.19)
    assert 0.8 < accent <= 1
    assert 0 < pause < 0.3
    assert 6.96 < ambient_brightness(6, accent) <= 7.2
    assert 48.8 < ambient_brightness(40, accent) <= 51
    assert 94 <= ambient_brightness(100, accent) < ambient_brightness(100, pause)
    assert ambient_brightness(0, accent) == 0


def test_listening_settles_to_a_steady_glow_until_thinking_starts():
    glow = VoiceGlow()
    glow.show(Activity.LISTENING, None, 0)
    assert glow.sample(1) == 0
    glow.heard_speech(1)
    onset = glow.sample(1.3)
    hold = glow.sample(5)
    assert onset > hold
    assert ambient_brightness(6, hold) == pytest.approx(6.96, abs=0.01)
    assert ambient_brightness(40, hold) == pytest.approx(48.8, abs=0.01)
    assert glow.sample(10) == pytest.approx(hold, abs=0.001)
    glow.show(Activity.THINKING, None, 10)
    assert 0 < glow.sample(11) < hold


async def test_red_night_light_acknowledges_speech_and_keeps_one_stream(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    lamp = bridge.lights[0]
    lamp["color"] = {"xy": {"x": 0.7006, "y": 0.2993}}
    lamp["dimming"] = {"brightness": 6}
    plugin = _plugin(tmp_path)
    turn = UUID(int=1)
    baseline = round(0.06 * 65535)

    async with asyncio.timeout(6), Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(SessionStarted())
        await scope.dispatch(UserTurnStarted(turn))
        await _until(lambda: len(bridge.frames) >= 3)
        assert all(frame[0] == (baseline, 0, 0) for frame in bridge.frames)
        await scope.dispatch(UserSpeechStarted(turn))
        await _until(lambda: bridge.frames[-1][0][0] > 0.0695 * 65535)
        await scope.dispatch(AssistantTurnStarted(turn))
        await scope.dispatch(AssistantSpeechStarted(turn))
        await scope.dispatch(VoiceTurnInterrupted(turn))
        assert bridge.frames[-1][0] == (baseline, 0, 0)
        for frame in bridge.frames:
            red, green, blue = frame[0]
            assert baseline <= red <= round(0.072 * 65535)
            assert green == blue == 0
        assert [body for _, body in bridge.writes] == [
            {"action": "start"},
            {"action": "stop"},
        ]


async def test_music_gets_the_bridge_and_failed_start_releases_it(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    settings = BeatSyncSettings()
    beat_sync = HueBeatSync(settings)
    activity = _plugin(tmp_path, beat_sync)
    turn = UUID(int=1)
    bridge_send = httpx2.AsyncClient.send

    async with asyncio.timeout(5), Scope() as scope:

        async def send(http_client, request, **kwargs):
            if request.url.path != "/start":
                return await bridge_send(http_client, request, **kwargs)
            assert [body for _, body in bridge.writes] == [
                {"action": "start"},
                {"action": "stop"},
            ]
            await scope.dispatch(AssistantSpeechStarted(turn))
            await scope.dispatch(VoiceTurnInterrupted(turn))
            return httpx2.Response(409, json={"detail": "No input"}, request=request)

        monkeypatch.setattr(httpx2.AsyncClient, "send", send)
        await scope.plugin(activity)
        await scope.dispatch(SessionStarted())
        await scope.dispatch(AssistantTurnStarted(turn))
        await _until(lambda: bridge.frames)
        with pytest.raises(ToolError, match="No input"):
            await beat_sync.start({})
        assert len(bridge.writes) == 2
        await scope.dispatch(AssistantTurnStarted(UUID(int=2)))
        await _until(lambda: len(bridge.writes) >= 3)
        assert bridge.writes[2][1] == {"action": "start"}


async def test_observing_a_room_without_ambient_rules_reports_only_power_transitions(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    changes = []
    plugin = HueActivity(
        tmp_path / "hue.yaml",
        rooms={"study": "Office"},
        on_light_change=lambda room, *, on: changes.append((room, on)),
    )

    async with asyncio.timeout(5), Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(SessionStarted())
        await _until(lambda: "entertainment" in bridge.reads)
        bridge.change(0, dimming={"brightness": 20})
        bridge.change(0, on={"on": False})
        bridge.change(1, on={"on": False})
        bridge.change(0, on={"on": True})
        await _until(lambda: len(changes) >= 2)
    assert changes == [("study", False), ("study", True)]
    assert bridge.writes == []


async def test_udp_follows_voice_uses_current_colors_and_releases_on_interruption(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    plugin = _plugin(tmp_path)
    turn = UUID(int=1)
    output = RecordingAudioOutput()
    audio_format = AudioFormat(sample_rate=16000)
    playback = PlaybackController(
        output, audio_format=audio_format, notify=lambda signal: None
    )
    response = TurnRef(turn)

    async with Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(VoiceOpening(playback, playback.observe_speech))
        await scope.dispatch(SessionStarted())
        await scope.dispatch(AssistantTurnStarted(turn))
        await _until(lambda: len(bridge.frames) >= 2)
        await playback.select(response)
        await playback.accept(BackendAudioFrame(response, bytes(1600)))
        await scope.dispatch(AssistantSpeechStarted(turn))
        await _until(lambda: bridge.frames[-1][0][0] < 0.405 * 65535)
        idle_rgb = bridge.frames[-1][0]
        await playback.accept(
            BackendAudioFrame(response, struct.pack("<h", 14000) * 16000)
        )
        await _until(lambda: bridge.frames[-1][0][0] > 0.46 * 65535)
        loud_rgb = bridge.frames[-1][0]
        assert loud_rgb[1] / loud_rgb[0] == pytest.approx(
            idle_rgb[1] / idle_rgb[0], abs=0.001
        )
        bridge.change(0, color_temperature={"mirek": 153, "mirek_valid": True})
        await _until(lambda: bridge.frames[-1][0][2] > bridge.frames[-1][0][0])
        bridge.change(
            0,
            dimming={"brightness": 20},
            color={"xy": {"x": 0.7006, "y": 0.2993}},
        )
        await _until(lambda: bridge.frames[-1][0][0] < 0.26 * 65535)
        assert bridge.frames[-1][0][1:] == (0, 0)
        await playback.interrupt()
        await scope.dispatch(VoiceTurnInterrupted(turn))
        assert bridge.frames[-1][0] == (round(0.2 * 65535), 0, 0)
        assert bridge.frames[-1][1][0] == round(0.4 * 65535)
        assert [body for _, body in bridge.writes] == [
            {"action": "start"},
            {"action": "stop"},
        ]
        assert sorted(bridge.reads) == [
            "entertainment",
            "entertainment_configuration",
            "entertainment_configuration",
            "light",
            "room",
        ]


async def test_rest_keeps_dark_lights_off_and_restores_the_latest_manual_level(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    bridge.lights[1]["on"] = {"on": False}
    plugin = _plugin(tmp_path)
    turn = UUID(int=1)

    async with Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(SessionStarted())
        await scope.dispatch(AssistantTurnStarted(turn))
        await _until(lambda: bridge.writes)
        bridge.change(0, dimming={"brightness": 28})
        await _until(lambda: 28 < bridge.writes[-1][1]["dimming"]["brightness"] < 35)
        await scope.dispatch(VoiceTurnInterrupted(turn))
        assert bridge.writes[-1][1]["dimming"]["brightness"] == 28
        assert all(
            path == "light/" + bridge.lights[0]["id"]
            and set(body) == {"dimming", "dynamics"}
            for path, body in bridge.writes
        )
        bridge.change(0, on={"on": False})
        await settle()
        previous = len(bridge.writes)
        await scope.dispatch(AssistantTurnStarted(UUID(int=2)))
        await settle()
        assert len(bridge.writes) == previous
        bridge.change(1, on={"on": True})
        await _until(lambda: len(bridge.writes) > previous)
        assert {path for path, _ in bridge.writes[previous:]} == {
            "light/" + bridge.lights[1]["id"]
        }


async def test_switching_off_during_udp_releases_area_and_only_dims_remaining_lamp(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    plugin = _plugin(tmp_path)

    async with Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(SessionStarted())
        await scope.dispatch(AssistantTurnStarted(UUID(int=1)))
        await _until(lambda: bridge.frames)
        bridge.change(0, on={"on": False})
        await _until(lambda: len(bridge.writes) >= 3)
        assert bridge.frames[-1][0] == (0, 0, 0)
        assert bridge.writes[1][1] == {"action": "stop"}
    dimming_writes = bridge.writes[2:]
    assert {path for path, _ in dimming_writes} == {"light/" + bridge.lights[1]["id"]}
    assert all("on" not in body for _, body in dimming_writes)


async def test_failed_dtls_handshake_releases_area_and_speech_uses_dimming(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    plugin = _plugin(tmp_path)

    async def unavailable(*args, **kwargs):
        raise OSError("no UDP route")

    monkeypatch.setattr(DtlsPskConnection, "connect", unavailable)

    async with Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(SessionStarted())
        await scope.dispatch(AssistantTurnStarted(UUID(int=1)))
        await _until(lambda: len(bridge.writes) >= 4)
    assert [body for _, body in bridge.writes[:2]] == [
        {"action": "start"},
        {"action": "stop"},
    ]
    assert all(
        path.startswith("light/") and "on" not in body
        for path, body in bridge.writes[2:]
    )
    assert all(lamp["dimming"]["brightness"] == 40 for lamp in bridge.lights)


async def test_sse_reconnect_rereads_settings_before_restoring(tmp_path, monkeypatch):
    bridge = _Bridge(monkeypatch)
    plugin = _plugin(tmp_path)
    bridge.lights[1]["on"] = {"on": False}

    async with Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(SessionStarted())
        turn = UUID(int=1)
        await scope.dispatch(AssistantTurnStarted(turn))
        await _until(lambda: bridge.writes)
        bridge.events.messages.put_nowait(None)
        await settle()
        bridge.change_unnoticed(0, dimming={"brightness": 18})
        await scope.dispatch(VoiceTurnInterrupted(turn))
        await _until(lambda: bridge.reads.count("entertainment") == 2)
    assert bridge.lights[0]["dimming"]["brightness"] == 18


# smelt: ignore[tests/missing-outcome-check] -- the last wait raises on timeout.
async def test_a_burst_of_events_does_not_freeze_the_light_settings(
    tmp_path, monkeypatch
):
    bridge = _Bridge(monkeypatch)
    plugin = _plugin(tmp_path)

    async with Scope() as scope:
        await scope.plugin(plugin)
        await scope.dispatch(SessionStarted())
        await scope.dispatch(AssistantTurnStarted(UUID(int=1)))
        await _until(lambda: bridge.frames)
        for brightness in range(_MORE_EVENTS_THAN_A_WATCH_BUFFERS):
            bridge.change(0, dimming={"brightness": brightness % 100})
        await _until(lambda: bridge.reads.count("light") == 2)
        bridge.change(0, dimming={"brightness": 10})
        await _until(lambda: 0 < bridge.frames[-1][0][0] < 0.13 * 65535)
