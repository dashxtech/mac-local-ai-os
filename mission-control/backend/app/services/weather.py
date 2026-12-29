"""Current weather and the next days' forecast for weather questions.

Web search snippets rarely contain the actual weather (weather sites build
their pages with JavaScript), so a weather question also asks Open-Meteo, a
free service without an API key: first its geocoding (the place name only),
then the forecast for those coordinates. Only the place name and the
coordinates leave the Mac.
"""
import re

import httpx

TRANSPORT = None   # tests
GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

WEATHER_WORDS = re.compile(
    r"\b(weather|forecast|temperature|temp|rain|snow|wind|humidity|sunny|cloudy|"
    r"pogod\w*|temperatur\w*|prognoz\w*|deszcz\w*|śnieg\w*|snieg\w*|wiatr\w*|stopni\w*|"
    r"upał\w*|upal\w*|mróz\w*|mroz\w*|zimno|ciepło|cieplo|pada)\b", re.I)

# words that start a place name ("in Paris", "w Krakowie", "dla Warszawy")
PREP = r"(?:in|at|for|near|w|we|dla|na|koło|kolo|obok)"
# words that end it
STOP = {
    "i", "a", "oraz", "and", "or", "jaka", "jaki", "jakie", "jak", "what", "how", "will", "be",
    "jutro", "dzisiaj", "dziś", "dzis", "teraz", "today", "tomorrow", "now", "tonight", "this",
    "weekend", "week", "tydzień", "tydzien", "pogoda", "weather", "temperatura", "temperature",
    "podaj", "powiedz", "give", "tell", "please", "proszę", "prosze", "mi", "me", "the", "is",
    "jest", "będzie", "bedzie", "w", "na", "in", "at", "po", "z", "with", "celsius", "fahrenheit",
    "stopniach", "rano", "wieczorem", "morning", "evening",
    # question words before a place said without a preposition ("can you check Cedar Rapids")
    "czy", "możesz", "mozesz", "możesz", "sprawdź", "sprawdz", "sprawdzić", "sprawdzic", "powiedzmy",
    "zobacz", "a", "can", "could", "you", "check", "look", "up", "say", "let's", "lets", "ok", "okay",
    "hey", "hej", "no", "to", "tam", "there", "what's", "whats", "about", "how's", "hows",
}

WMO = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "rime fog",
    51: "light drizzle", 53: "drizzle", 55: "dense drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers",
    81: "showers", 82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
# Ambiguous two-letter codes that are also everyday words are only taken in capitals.
_STATE_NAMES = {v.lower(): v for v in US_STATES.values()}


def region_hint(text):
    """A US state named anywhere in the question ("Dublin OH", "w stanie Ohio") -> its name."""
    text = text or ""
    for code in re.findall(r"\b([A-Z]{2})\b", text):
        if code in US_STATES:
            return US_STATES[code]
    low = text.lower()
    for name_low, name in sorted(_STATE_NAMES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(name_low)}\b", low):
            return name
    return None


def is_weather(text):
    return bool(WEATHER_WORDS.search(text or ""))


def places(text):
    """Candidate place names, longest first: words after a preposition until a stop word."""
    out = []
    for m in re.finditer(rf"\b{PREP}\s+([^\n,.;:?!]+)", text or "", re.I):
        words = []
        for w in m.group(1).split():
            if w.lower() in STOP or not re.match(r"^[\w'-]+$", w) or w.isdigit():
                break
            words.append(w)
            if len(words) == 4:
                break
        for n in range(len(words), 0, -1):
            name = " ".join(words[:n])
            if len(name) > 2 and name not in out:
                out.append(name)
    if not out:
        # "pogoda Dublin Ohio": capitalised words that are not question words
        caps = [w for w in re.findall(r"[A-ZĄĆĘŁŃÓŚŹŻ][\w'-]+", text or "")
                if w.lower() not in STOP and not WEATHER_WORDS.fullmatch(w)]
        for n in range(min(len(caps), 3), 0, -1):
            name = " ".join(caps[:n])
            if len(name) > 2 and name not in out:
                out.append(name)
    # "Dublin OH" / "Dublin Ohio": also try the place without the state
    extra = []
    for name in out:
        parts = name.split()
        while len(parts) > 1 and (parts[-1] in US_STATES or parts[-1].lower() in _STATE_NAMES):
            parts = parts[:-1]
        short = " ".join(parts)
        if short != name and short not in out and short not in extra:
            extra.append(short)
    ends_with_state = lambda n: n.split()[-1] in US_STATES or n.split()[-1].lower() in _STATE_NAMES  # noqa: E731
    return [n for n in extra + out if not ends_with_state(n)] + [n for n in extra + out if ends_with_state(n)]


def _f(c):
    return round(c * 9 / 5 + 32)


async def _get(client, url, params):
    r = await client.get(url, params=params)
    r.raise_for_status()
    return r.json()


def _like_home(names, home):
    """Speech recognition bends place names ("Cedar Rapid" for "Cedar Rapids"):
    a name that sounds like the user's home place is the home place."""
    import difflib
    if not home:
        return False
    h = home.split(",")[0].strip().lower()
    for n in names:
        n = n.lower()
        if n == h or difflib.SequenceMatcher(None, n, h).ratio() >= 0.8:
            return True
        if n.split()[0] == h.split()[0] and len(n.split()[0]) >= 4 and len(n.split()) > 1 and len(h.split()) > 1:
            return True
    return False


async def lookup(text, home=None):
    """-> (system text or None, source dict or None, info dict). `home` = the user's
    own town (from Personal Memory), used when the question names no place."""
    info = {"place": None, "error": None, "home": False}
    names = places(text)
    state = region_hint(text)
    if home and (not names or _like_home(names, home)):
        names = places("in " + home) or [home]
        state = state or region_hint(home)
        info["home"] = True
    if not names:
        info["error"] = "no place name found"
        return None, None, info
    kw = {"timeout": 8}
    if TRANSPORT is not None:
        kw["transport"] = TRANSPORT
    try:
        async with httpx.AsyncClient(**kw) as c:
            hit = None
            for name in names[:4]:
                # Polish case endings: try the name and the name without the last letter or two
                for variant in dict.fromkeys([name, re.sub(r"(ie|u|a|y)$", "", name)]):
                    res = (await _get(c, GEO_URL, {"name": variant, "count": 10, "language": "en"})).get("results") or []
                    if res:
                        # several towns share a name: the one in the state the user named, else the biggest
                        hit = next((r for r in res if state and r.get("admin1") == state), None) or res[0]
                        break
                if hit:
                    break
            if not hit:
                info["error"] = f"place not found: {names[0]}"
                return None, None, info
            fc = await _get(c, FORECAST_URL, {
                "latitude": hit["latitude"], "longitude": hit["longitude"], "timezone": "auto",
                "forecast_days": 3,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,"
                           "wind_speed_10m,precipitation",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                         "precipitation_probability_max,precipitation_sum,wind_speed_10m_max",
            })
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        info["error"] = str(exc) or "weather service failed"
        return None, None, info

    where = ", ".join(x for x in (hit.get("name"), hit.get("admin1"), hit.get("country")) if x)
    info["place"] = where
    cur, daily = fc.get("current") or {}, fc.get("daily") or {}
    lines = [f"Weather data from Open-Meteo for {where} (local time zone {fc.get('timezone', '?')}), fetched just now:"]
    if cur:
        t, feels = cur.get("temperature_2m"), cur.get("apparent_temperature")
        lines.append(
            f"Now ({cur.get('time', '').replace('T', ' ')}): {t} °C ({_f(t)} °F), feels like {feels} °C ({_f(feels)} °F), "
            f"{WMO.get(cur.get('weather_code'), 'weather code ' + str(cur.get('weather_code')))}, "
            f"humidity {cur.get('relative_humidity_2m')} %, wind {cur.get('wind_speed_10m')} km/h, "
            f"precipitation {cur.get('precipitation')} mm.")
    for i, day in enumerate(daily.get("time") or []):
        label = ("Today", "Tomorrow", "Day after tomorrow")[i] if i < 3 else day
        lo, hi = daily["temperature_2m_min"][i], daily["temperature_2m_max"][i]
        lines.append(
            f"{label} ({day}): {WMO.get(daily['weather_code'][i], 'code ' + str(daily['weather_code'][i]))}, "
            f"{lo} to {hi} °C ({_f(lo)} to {_f(hi)} °F), chance of precipitation "
            f"{daily['precipitation_probability_max'][i]} %, precipitation {daily['precipitation_sum'][i]} mm, "
            f"wind up to {daily['wind_speed_10m_max'][i]} km/h.")
    lines.append("Use these numbers for the weather; they are more exact than the web results. "
                 "Give °F as well when the place is in the USA.")
    source = {"title": f"Open-Meteo forecast: {where}", "source": "https://open-meteo.com/",
              "source_type": "url", "snippet": lines[1][:300] if len(lines) > 1 else where}
    return "\n".join(lines), source, info
