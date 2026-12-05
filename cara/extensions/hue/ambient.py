import asyncio
import contextlib
import logging
from collections.abc import Callable
from math import cos, exp, tau
from time import monotonic
from uuid import UUID

from hueify import ColorXY, EntertainmentConfiguration, Frame, Hueify, Light, Tick
from hueify.color import RGB, xy_to_rgb
from hueify.credentials import load_credentials

from .rules import Activity, Ambient
from .state import HueState

logger = logging.getLogger(__name__)
_FRAME_RATE = 25
_REST_INTERVAL_SECONDS = 0.125
_HANDSHAKE_TIMEOUT_SECONDS = 2


class AmbientLighting:
    def __init__(self) -> None:
        credentials = load_credentials()
        self._hue_bridge = Hueify(
            credentials.hue_bridge_ip,
            credentials.hue_app_key,
            credentials.hue_client_key,
        )
        self._changed = asyncio.Event()
        self._state = HueState(self._hue_bridge, credentials, self._changed)
        self._settled = asyncio.Event()
        self._worker: asyncio.Task[None] | None = None
        self._rules: list[Ambient] = []
        self._activity = Activity.IDLE
        self._speech_level: Callable[[], float] | None = None
        self._phase_start = 0.0
        self._level = 0.0
        self._last_sample = 0.0
        self._failed_area: UUID | None = None

    async def start(self) -> None:
        await self._state.start()
        self._worker = asyncio.create_task(self._run(), name="hue-ambient")

    def show(
        self,
        activity: Activity,
        rules: list[Ambient],
        speech_level: Callable[[], float] | None,
    ) -> None:
        self._phase_start = monotonic()
        if not self._rules:
            self._last_sample = self._phase_start - 1 / _FRAME_RATE
        self._activity = activity
        self._rules = rules
        self._speech_level = speech_level
        self._failed_area = None
        self._settled.clear()
        self._changed.set()

    async def clear(self) -> None:
        self.show(Activity.IDLE, [], None)
        if self._worker is not None:
            await self._settled.wait()

    async def close(self) -> None:
        try:
            await self.clear()
        finally:
            if self._worker is not None:
                self._worker.cancel()
                await asyncio.gather(self._worker, return_exceptions=True)
            await self._hue_bridge.close()

    def _intensity(self, now: float) -> float:
        if self._activity == Activity.SPEAKING and self._speech_level is not None:
            target = self._speech_level()
        elif self._activity == Activity.THINKING:
            target = 0.42 + 0.33 * cos(tau * (now - self._phase_start) / 3.6)
        elif self._activity == Activity.LISTENING:
            target = 0.4
        else:
            target = 0.0
        elapsed = now - self._last_sample
        self._last_sample = now
        smoothing = 0.055 if target > self._level else 0.20
        self._level += (target - self._level) * (1 - exp(-elapsed / smoothing))
        return self._level

    async def _run(self) -> None:
        while True:
            self._changed.clear()
            try:
                targets = self._state.targets(self._rules)
                plan = self._state.stream_area(targets)
                if (
                    plan
                    and plan[0].id != self._failed_area
                    and self._palette(plan[1]) is not None
                ):
                    await self._restore_except(set())
                    try:
                        await self._stream(*plan)
                    except Exception:
                        self._failed_area = plan[0].id
                        logger.exception(
                            "Hue entertainment unavailable; using gentle dimming"
                        )
                    continue
                await self._restore_except(targets)
                if self._changed.is_set():
                    continue
                if not self._rules:
                    self._level = 0.0
                    self._settled.set()
                if targets:
                    await self._dim_next(targets)
                    await self._wait(_REST_INTERVAL_SECONDS)
                elif self._state.ready and self._state.overlay_ids():
                    await self._wait(2)
                else:
                    await self._changed.wait()
            except Exception:
                logger.exception("Could not update ambient Hue feedback")
                if not self._rules:
                    self._settled.set()
                await self._wait(1)

    async def _restore_except(self, targets: set[UUID]) -> None:
        for light_id in self._state.overlay_ids():
            if light_id not in targets and self._state.ready:
                try:
                    await self._state.restore(light_id)
                except Exception:
                    logger.exception("Could not restore Hue light %s", light_id)
                await asyncio.sleep(_REST_INTERVAL_SECONDS)

    async def _dim_next(self, targets: set[UUID]) -> None:
        now = monotonic()
        level = self._intensity(now)
        # Serve the least recently adjusted lamp first, sampling the current
        # envelope for each write. There is no queue of obsolete brightnesses.
        commands = []
        for light_id in targets:
            lamp = self._state.light(light_id)
            if (
                lamp is None
                or not lamp.is_on
                or lamp.brightness is None
                or lamp.mode == "streaming"
            ):
                continue
            last = self._state.last_write(light_id, lamp.brightness)
            brightness = _brightness(lamp.brightness, level)
            if (
                abs(brightness - last.brightness) >= 0.8
                and now - last.changed_at >= 0.4
            ):
                commands.append((last.changed_at, light_id, brightness))
        if commands:
            _, light_id, brightness = min(commands)
            await self._state.dim(light_id, brightness, 0.28)
            # Even events arriving from our own writes cannot exceed this budget.
            await asyncio.sleep(_REST_INTERVAL_SECONDS)

    async def _wait(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._changed.wait(), seconds)

    def _palette(
        self, channels: dict[int, UUID]
    ) -> dict[int, tuple[RGB, float]] | None:
        palette = {}
        for channel, light_id in channels.items():
            lamp = self._state.light(light_id)
            if lamp is None or lamp.brightness is None:
                return None
            if not lamp.is_on:
                palette[channel] = ((0, 0, 0), 0.0)
                continue
            color = _stream_color(lamp)
            if color is None:
                return None
            palette[channel] = (color, lamp.brightness)
        return palette

    async def _stream(
        self, area: EntertainmentConfiguration, channels: dict[int, UUID]
    ) -> None:
        # Restoration may have yielded to a switch, a new turn or a disconnect.
        if self._state.stream_area(self._state.targets(self._rules)) != (
            area,
            channels,
        ):
            return
        releases = self._state.area_releases(area.id)
        stream = self._hue_bridge.entertainment.stream(area, rate=_FRAME_RATE)
        # A dropped UDP handshake must not hold subsequent lifecycle events
        # through all the DTLS retransmissions.
        async with asyncio.timeout(_HANDSHAKE_TIMEOUT_SECONDS):
            await stream.open()
        palette = {}

        def render(frame: Frame, tick: Tick) -> None:
            _paint(frame, palette, self._intensity(monotonic()))

        rendering = asyncio.create_task(stream.run(render))
        rendering.add_done_callback(lambda _: self._changed.set())
        try:
            while self._rules and self._state.ready:
                self._changed.clear()
                if self._state.area_releases(area.id) != releases:
                    # The user or another app ended our session. Yield this phase.
                    self._rules = []
                    break
                if rendering.done():
                    await rendering
                    raise RuntimeError(
                        "Hue entertainment sender stopped"
                    ) from stream.error
                plan = self._state.stream_area(
                    self._state.targets(self._rules), current=area.id
                )
                colors = self._palette(channels)
                if plan != (area, channels) or colors is None:
                    break
                palette = colors
                await self._changed.wait()
        finally:
            rendering.cancel()
            await asyncio.gather(rendering, return_exceptions=True)
            try:
                # Put the latest user settings on the wire before releasing the area.
                baseline = self._palette(channels)
                if (
                    self._state.ready
                    and baseline is not None
                    and stream.sending
                    and self._state.area_releases(area.id) == releases
                ):
                    _paint(stream.frame, baseline, 0)
                    await asyncio.sleep(2 / _FRAME_RATE)
            finally:
                await stream.close()


def _brightness(base: float, level: float) -> float:
    return min(100, base + min(8, base * 0.25) * level)


def _paint(frame: Frame, palette: dict[int, tuple[RGB, float]], level: float) -> None:
    for channel, (color, base) in palette.items():
        frame.set(channel, color, _brightness(base, level) / 100)


def _stream_color(lamp: Light) -> RGB | None:
    # A single RGB value cannot reproduce an active gradient or animated effect.
    if (
        (lamp.dynamics and lamp.dynamics.status == "dynamic_palette")
        or (lamp.gradient and len(lamp.gradient.points) > 1)
        or (lamp.effects and lamp.effects.status not in (None, "no_effect"))
    ):
        return None
    temperature = lamp.color_temperature
    if temperature and temperature.mirek_valid and temperature.mirek:
        # Planckian locus in CIE xy for the Hue white range (2000-6536 K).
        k = 1_000_000 / temperature.mirek
        if k <= 4000:
            x = -0.2661239e9 / k**3 - 0.2343580e6 / k**2 + 0.8776956e3 / k + 0.179910
        else:
            x = -3.0258469e9 / k**3 + 2.1070379e6 / k**2 + 0.2226347e3 / k + 0.240390
        if k <= 2222:
            y = -1.1063814 * x**3 - 1.34811020 * x**2 + 2.18555832 * x - 0.20219683
        elif k <= 4000:
            y = -0.9549476 * x**3 - 1.37418593 * x**2 + 2.09137015 * x - 0.16748867
        else:
            y = 3.081758 * x**3 - 5.8733867 * x**2 + 3.75112997 * x - 0.37001483
        xy = ColorXY(x=x, y=y)
        return xy_to_rgb(xy)
    if lamp.xy is not None:
        return xy_to_rgb(lamp.xy)
    return None
