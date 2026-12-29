"""Display currency for Usage & Costs.

Cloud providers bill in USD; electricity is priced in whatever currency the user set on the
Hardware page. Everything is converted into one display currency chosen by the user.

data/currency.json: {"display": "USD", "rates": {"USD": 1, "EUR": 0.92, ...}, "updated_at", "source"}
Rates are units of a currency per 1 USD. They can be typed in, or refreshed from the
European Central Bank's daily reference rates (official, free, no key).
"""
import json
import os
import re
import time
import xml.etree.ElementTree as ET

import httpx

from app.core.config import DATA_DIR

FILE = DATA_DIR / "currency.json"
ECB_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
COMMON = ["USD", "EUR", "GBP", "PLN", "CHF", "CAD", "AUD", "JPY", "SEK", "NOK", "DKK", "CZK", "INR", "BRL"]
CODE_RE = re.compile(r"^[A-Z]{3}$")


class CurrencyError(Exception):
    pass


def settings():
    try:
        d = json.loads(FILE.read_text())
    except (OSError, ValueError):
        d = {}
    rates = {k: float(v) for k, v in (d.get("rates") or {}).items() if CODE_RE.fullmatch(k) and float(v) > 0}
    rates["USD"] = 1.0
    display = d.get("display") if CODE_RE.fullmatch(str(d.get("display") or "")) else "USD"
    return {"display": display, "rates": rates, "updated_at": d.get("updated_at"), "source": d.get("source") or "manual",
            "common": COMMON}


def save(display=None, rates=None, source="manual"):
    cur = settings()
    if display is not None:
        display = str(display).upper()
        if not CODE_RE.fullmatch(display):
            raise CurrencyError("Currency must be a 3-letter code such as USD, EUR or PLN")
        cur["display"] = display
    if rates is not None:
        for k, v in rates.items():
            k = str(k).upper()
            if not CODE_RE.fullmatch(k):
                raise CurrencyError(f"Unknown currency code: {k}")
            if v in (None, ""):
                cur["rates"].pop(k, None)
                continue
            v = float(v)
            if not 0 < v < 1e7:
                raise CurrencyError(f"Rate for {k} must be a positive number")
            cur["rates"][k] = v
        cur["rates"]["USD"] = 1.0
        cur["updated_at"] = time.time()
        cur["source"] = source
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps({k: cur[k] for k in ("display", "rates", "updated_at", "source")}, indent=1))
    os.chmod(FILE, 0o600)
    return settings()


def parse_ecb(xml_text):
    """ECB rates are per 1 EUR; return per 1 USD."""
    root = ET.fromstring(xml_text)
    eur = {}
    for el in root.iter():
        if el.tag.endswith("Cube") and el.get("currency") and el.get("rate"):
            eur[el.get("currency")] = float(el.get("rate"))
    if "USD" not in eur:
        raise CurrencyError("The ECB file has no USD rate")
    usd = eur["USD"]
    out = {c: r / usd for c, r in eur.items()}
    out["EUR"] = 1 / usd
    out["USD"] = 1.0
    return {k: round(v, 6) for k, v in out.items()}


async def refresh_from_ecb():
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
            r = await c.get(ECB_URL)
    except httpx.HTTPError as exc:
        raise CurrencyError(f"Could not reach the European Central Bank: {exc}")
    if r.status_code != 200:
        raise CurrencyError(f"European Central Bank answered HTTP {r.status_code}")
    try:
        rates = parse_ecb(r.text)
    except ET.ParseError:
        raise CurrencyError("The European Central Bank sent a file that could not be read")
    return save(rates=rates, source="ECB daily reference rates")


def converter(s=None):
    """Returns (convert(amount, from_code) -> amount in display or None, display, missing set)."""
    s = s or settings()
    rates, display, missing = s["rates"], s["display"], set()

    def convert(amount, frm):
        frm = (frm or "USD").upper()
        if not amount:
            return 0.0
        if frm == display:
            return float(amount)
        if frm not in rates or display not in rates:
            missing.update(c for c in (frm, display) if c not in rates)
            return None
        return float(amount) / rates[frm] * rates[display]
    return convert, display, missing


def convert(amount, frm, to, rates=None):
    """amount in currency frm -> currency to; None when a rate is missing."""
    rates = rates or settings()["rates"]
    frm, to = (frm or "USD").upper(), (to or "USD").upper()
    if not amount or frm == to:
        return float(amount or 0)
    if frm not in rates or to not in rates:
        return None
    return float(amount) / rates[frm] * rates[to]
