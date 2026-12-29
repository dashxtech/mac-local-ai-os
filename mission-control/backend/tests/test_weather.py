"""Weather questions get real numbers from Open-Meteo, not just search snippets."""
import asyncio

import httpx

from app.agents import intel
from app.services import live, weather

Q = "powiedz mi jaka jest teraz temperatura w cedar rapids i jaka bedzie jutro pogoda. podaj mi w celsius"


def fake_open_meteo(req):
    if "geocoding" in req.url.host:
        name = req.url.params["name"]
        if name.lower() == "cedar rapids":
            return httpx.Response(200, json={"results": [{"name": "Cedar Rapids", "admin1": "Iowa",
                                                          "country": "United States", "latitude": 42.04, "longitude": -88.08}]})
        return httpx.Response(200, json={})
    assert req.url.params["latitude"] == "42.04"
    return httpx.Response(200, json={
        "timezone": "America/Chicago",
        "current": {"time": "2026-12-17T20:15", "temperature_2m": -3.2, "apparent_temperature": -8.0,
                    "relative_humidity_2m": 80, "weather_code": 71, "wind_speed_10m": 18.0, "precipitation": 0.1},
        "daily": {"time": ["2026-12-17", "2026-12-18", "2026-12-19"], "weather_code": [71, 3, 0],
                  "temperature_2m_max": [-1.0, 0.5, 2.0], "temperature_2m_min": [-6.0, -4.0, -3.0],
                  "precipitation_probability_max": [70, 20, 5], "precipitation_sum": [2.0, 0.0, 0.0],
                  "wind_speed_10m_max": [25.0, 15.0, 10.0]}})


def test_places_and_intent():
    assert weather.is_weather(Q) and not weather.is_weather("how are you")
    assert weather.places(Q)[0] == "cedar rapids"
    assert weather.places("What's the weather in Paris tomorrow?") == ["Paris"]


def test_weather_goes_into_live_context(monkeypatch):
    monkeypatch.setattr(weather, "TRANSPORT", httpx.MockTransport(fake_open_meteo))

    async def fake_search(q, limit=8, settings=None):
        return {"provider": "searxng", "fallback": None, "results": [
            {"title": "Cedar Rapids climate", "url": "https://example.com/c", "snippet": "averages"}]}
    monkeypatch.setattr(intel, "search", fake_search)

    async def no_page(url, chars=None):
        return ""
    monkeypatch.setattr(live, "_page", no_page)
    text, sources, info = asyncio.run(live.web_context(Q))
    assert "[1] Weather data from Open-Meteo for Cedar Rapids, Iowa, United States" in text
    assert "-3.2 °C (26 °F)" in text and "light snow" in text and "Tomorrow (2026-12-18): overcast, -4.0 to 0.5 °C" in text
    assert "[2] Cedar Rapids climate" in text
    assert sources[0]["source"] == "https://open-meteo.com/" and sources[1]["n"] == 2
    assert info["weather"]["place"].startswith("Cedar Rapids")


def test_unknown_place_falls_back_to_search(monkeypatch):
    text, src, info = asyncio.run(weather.lookup("pogoda w Xyzzyville"))
    assert text is None and "not found" in info["error"]


def test_state_picks_the_right_town(monkeypatch):
    """"Dublin OH": the state is dropped for the lookup and used to pick among towns of that name."""
    asked = []

    def geo(req):
        if "geocoding" in req.url.host:
            asked.append(req.url.params["name"])
            if req.url.params["name"] == "Dublin":
                return httpx.Response(200, json={"results": [
                    {"name": "Dublin", "admin1": "Leinster", "country": "Ireland", "latitude": 52.2, "longitude": 9.1},
                    {"name": "Dublin", "admin1": "Ohio", "country": "United States", "latitude": 40.1, "longitude": -83.11}]})
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"timezone": "America/Chicago", "current": {"temperature_2m": 1.0,
                                         "apparent_temperature": -4.0, "weather_code": 3}, "daily": {}})
    monkeypatch.setattr(weather, "TRANSPORT", httpx.MockTransport(geo))
    for q in ("podaj mi pogode dla Dublin OH", "pogoda Dublin Ohio", "Jaka jest pogoda w Dublin, Ohio?"):
        asked.clear()
        text, _src, info = asyncio.run(weather.lookup(q))
        assert info["place"] == "Dublin, Ohio, United States", q
        assert asked[0] == "Dublin"


def test_search_query_drops_polite_openers():
    assert live.query_from("podaj mi pogode dla Dublin OH") == "pogode dla Dublin OH"
    assert live.query_from("Can you tell me who won?") == "who won?"
    assert live.query_from("latest macOS version") == "latest macOS version"


def _home(fact="The user lives in Cedar Rapids."):
    from app.services import user_memory
    d = user_memory.load()
    d["facts"] = [{"text": fact, "source": "learned"}]
    user_memory.save(d)


def _calm_search(monkeypatch):
    async def fake_search(q, limit=8, settings=None):
        return {"provider": "searxng", "fallback": None, "results": []}
    monkeypatch.setattr(intel, "search", fake_search)

    async def no_page(url, chars=None):
        return ""
    monkeypatch.setattr(live, "_page", no_page)
    monkeypatch.setattr(weather, "TRANSPORT", httpx.MockTransport(fake_open_meteo))


def test_no_place_uses_home_town_from_memory(monkeypatch):
    from app.services import user_memory
    _home()
    assert user_memory.home_place() == "Cedar Rapids"
    _calm_search(monkeypatch)
    text, sources, info = asyncio.run(live.web_context("jaka jest pogoda dzisiaj."))
    assert "Weather data from Open-Meteo for Cedar Rapids" in text and info["weather"]["home"] is True


def test_home_town_field_wins_over_facts():
    from app.services import user_memory
    _home("The user lives in Krakow.")
    d = user_memory.load(); d["place"] = "Cedar Rapids, IA"; user_memory.save(d)
    assert user_memory.home_place() == "Cedar Rapids, IA"
    _home("The user is from Poland.")      # where someone comes from is not where they live
    d = user_memory.load(); d["place"] = ""; user_memory.save(d)
    assert user_memory.home_place() is None


def test_misheard_home_town_and_follow_up(monkeypatch):
    """Talk heard "Cedar Rapid" for "Cedar Rapids", in a follow-up without a weather word."""
    _home()
    _calm_search(monkeypatch)
    text, sources, info = asyncio.run(live.web_context(
        "Czy możesz sprawdzić powiedzmy Cedar Rapid Iowa?", earlier=["jaka jest pogoda dzisiaj."]))
    assert "Weather data from Open-Meteo for Cedar Rapids" in text
    # without the earlier weather question it is not a weather question
    text, sources, info = asyncio.run(live.web_context("Czy możesz sprawdzić powiedzmy Cedar Rapid Iowa?"))
    assert "Open-Meteo" not in (text or "")


def test_other_town_is_not_bent_to_home(monkeypatch):
    _home()
    assert not weather._like_home(["Chicago"], "Cedar Rapids")
    assert not weather._like_home(["Cedar"], "Cedar Rapids")
    assert weather._like_home(["Cedar Rapid"], "Cedar Rapids")
