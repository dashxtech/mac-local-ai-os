"""172E: the time, computed here and never guessed by a model.

The model gets the current time in your time zone (Settings > Time zone,
default: this Mac's zone) and, for every city or zone named in the question,
the time there, computed with the IANA time zone database.
"""
import json
import os
import re
import unicodedata
from datetime import datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from app.core.config import DATA_DIR

FILE = DATA_DIR / "time-settings.json"

# Polish (and a few English) city names that are not IANA city names, as word
# stems so that inflected forms match too ("w Warszawie", "w Nowym Jorku").
ALIASES = {
    "warszaw": "Europe/Warsaw", "krakow": "Europe/Warsaw", "gdansk": "Europe/Warsaw",
    "wroclaw": "Europe/Warsaw", "poznan": "Europe/Warsaw", "lodz": "Europe/Warsaw",
    "katowic": "Europe/Warsaw", "szczecin": "Europe/Warsaw", "lublin": "Europe/Warsaw",
    "poland": "Europe/Warsaw",
    "londyn": "Europe/London", "paryz": "Europe/Paris",
    "rzym": "Europe/Rome", "madryt": "Europe/Madrid", "wieden": "Europe/Vienna",
    "wiedni": "Europe/Vienna", "praga": "Europe/Prague", "pradze": "Europe/Prague",
    "kijow": "Europe/Kyiv", "kiev": "Europe/Kyiv", "moskw": "Europe/Moscow",
    "nowy jork": "America/New_York", "nowym jorku": "America/New_York", "new york": "America/New_York",
    "nyc": "America/New_York", "los angeles": "America/Los_Angeles", "san francisco": "America/Los_Angeles",
    "seattle": "America/Los_Angeles", "dallas": "America/Chicago", "houston": "America/Chicago",
    "austin": "America/Chicago", "miami": "America/New_York", "boston": "America/New_York",
    "washington": "America/New_York", "waszyngton": "America/New_York", "toronto": "America/Toronto",
    "tokio": "Asia/Tokyo", "pekin": "Asia/Shanghai", "beijing": "Asia/Shanghai",
    "sydney": "Australia/Sydney", "dubaj": "Asia/Dubai", "mumbai": "Asia/Kolkata",
    "delhi": "Asia/Kolkata", "singapur": "Asia/Singapore",
}
ABBREV = {"cst": "America/Chicago", "cet": "Europe/Paris", "est": "America/New_York",
          "pst": "America/Los_Angeles", "mst": "America/Denver", "gmt": "Etc/GMT", "utc": "UTC",
          "cest": "Europe/Paris", "edt": "America/New_York", "pdt": "America/Los_Angeles",
          "cdt": "America/Chicago", "jst": "Asia/Tokyo", "bst": "Europe/London"}


def plain(text):
    t = unicodedata.normalize("NFKD", (text or "").replace("ł", "l").replace("Ł", "L"))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


@lru_cache(maxsize=1)
def city_index():
    """'warsaw' -> 'Europe/Warsaw', 'new york' -> 'America/New_York' ..."""
    out = {}
    for z in available_timezones():
        if "/" not in z or z.startswith(("Etc/", "SystemV/", "US/", "Antarctica/")):
            continue
        city = z.rsplit("/", 1)[1].replace("_", " ").lower()
        if len(city) >= 4:
            out.setdefault(city, z)
    return out


def mac_zone():
    """IANA name of this Mac's zone (from /etc/localtime), or None."""
    tz = os.environ.get("TZ", "")
    if tz and "/" in tz:
        return tz.lstrip(":")
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return None


def load():
    try:
        data = json.loads(FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(zone):
    if zone:
        ZoneInfo(zone)  # raises if unknown
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps({"timezone": zone or ""}))


def user_zone():
    z = load().get("timezone") or mac_zone()
    try:
        return ZoneInfo(z), z
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return timezone.utc, "UTC"


def fmt(dt, name):
    off = dt.strftime("%z")
    return (f"{dt.strftime('%A, %d %B %Y, %H:%M')} ({name}, {dt.tzname()}, "
            f"UTC{off[:3]}:{off[3:]})")


def zones_in(text):
    """IANA zones for the cities / zones named in the text (max 4)."""
    t = " " + re.sub(r"[^a-z0-9 ]+", " ", plain(text)) + " "
    found = []

    def add(label, zone):
        if zone not in [z for _, z in found] and len(found) < 4:
            found.append((label, zone))
    for stem, zone in ALIASES.items():
        if re.search(r"\b" + re.escape(stem), t):
            add(stem.title(), zone)
    for city, zone in city_index().items():
        if f" {city} " in t:
            add(city.title(), zone)
    for ab, zone in ABBREV.items():
        if f" {ab} " in t:
            add(ab.upper(), zone)
    for z in re.findall(r"\b[A-Z][a-z]+/[A-Z][A-Za-z_]+\b", text or ""):
        try:
            ZoneInfo(z)
            add(z, z)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return found


def context(text=""):
    """System text with exact times; the model must not do time math."""
    now = datetime.now(timezone.utc)
    tz, name = user_zone()
    lines = [f"Current time for the user: {fmt(now.astimezone(tz), name)}.",
             f"Current UTC time: {now.strftime('%A, %d %B %Y, %H:%M')} UTC."]
    for label, z in zones_in(text):
        if z == name:
            continue
        lines.append(f"Current time in {label}: {fmt(now.astimezone(ZoneInfo(z)), z)}.")
    lines.append("These times are exact. Use them as they are: do not convert time zones yourself "
                 "and do not take the time or date from web results.")
    return "\n".join(lines)
