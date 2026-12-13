import asyncio

import httpx2
from harnessed.testing import mount_plugin

from cara.extensions.weather import Weather
from cara.extensions.weather.plugin import WeatherProvider
from cara.providers import ring as provider_ring


def test_weather_falls_back_on_incomplete_days_and_probes_open_meteo_again(monkeypatch):
    now = 100
    monkeypatch.setattr(provider_ring, "monotonic", lambda: now)
    attempts = []
    dates = ["2026-11-29", "2026-11-30", "2026-12-01"]

    async def respond(transport, request):
        attempts.append(request.url.host)
        if request.url.host == "wttr.in":
            assert request.url.path == "/52.520,13.410"
            condition = {"weatherDesc": [{"value": "Light rain "}]}
            daily = [
                {"date": day, "mintempC": "2", "maxtempC": "7", "hourly": [condition]}
                for day in dates
            ]
            return httpx2.Response(
                200,
                json={
                    "current_condition": [{"temp_C": "3", **condition}],
                    "weather": daily,
                },
            )
        assert request.url.params["timezone"] == "auto"
        daily = {
            "time": dates,
            "temperature_2m_min": [2, 3, 4],
            "temperature_2m_max": [7, 8, 9],
            "weather_code": [] if now == 100 else [61, 2, 3],
        }
        return httpx2.Response(
            200,
            json={"current": {"temperature_2m": 3, "weather_code": 61}, "daily": daily},
        )

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)

    async def exercise():
        nonlocal now
        weather = Weather()
        async with mount_plugin(weather) as plugin:
            for _ in range(2):
                report = await plugin.weather_forecast(latitude=52.52, longitude=13.41)
                assert report.provider is WeatherProvider.WTTR
                assert report.forecast.daily[1].date.isoformat() == dates[1]
                assert report.forecast.conditions == "Light rain"
            now += 60
            report = await plugin.weather_forecast(latitude=52.52, longitude=13.41)
            assert report.provider is WeatherProvider.OPEN_METEO
            assert report.forecast.daily[1].conditions == ["partly cloudy"]
            assert report.forecast.daily[1].high_c == 8

    asyncio.run(exercise())
    assert attempts == [
        "api.open-meteo.com",
        "wttr.in",
        "wttr.in",
        "api.open-meteo.com",
    ]


def test_find_place_narrows_a_town_by_the_country_after_the_comma(monkeypatch):
    searched = []

    def found(name, country, country_code, latitude):
        return {
            "name": name,
            "latitude": latitude,
            "longitude": 7.6,
            "admin1": "Region",
            "country": country,
            "country_code": country_code,
        }

    async def respond(transport, request):
        searched.append(dict(request.url.params))
        results = [
            found("Freiburg", "Schweiz", "CH", 46.8),
            found("Freiburg", "Deutschland", "DE", 47.99),
        ]
        return httpx2.Response(200, json={"results": results})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)

    async def exercise():
        async with mount_plugin(Weather("de")) as plugin:
            narrowed = await plugin.find_place("Freiburg, Deutschland")
            unknown = await plugin.find_place("Freiburg, Westfalen")
        return narrowed, unknown

    narrowed, unknown = asyncio.run(exercise())

    assert [place.country_code for place in narrowed] == ["DE"]
    assert len(unknown) == 2
    assert searched[0]["name"] == "Freiburg"
    assert searched[0]["language"] == "de"
