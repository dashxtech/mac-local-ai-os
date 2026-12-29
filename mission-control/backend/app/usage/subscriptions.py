"""170D: AI subscriptions: plan, price, renewal date, how Local AI OS signs in.

Stored in data/subscriptions.json. Claude Code and Codex are detected from their
official CLIs; Local AI OS never reads their session tokens and shows limits only
when a provider publishes them.
"""
import json
import os
import shutil
import time
from datetime import date

from app.core.config import DATA_DIR

FILE = DATA_DIR / "subscriptions.json"
NOTIFY = None
KNOWN = {
    "claude-code": {"name": "Claude (Claude Code CLI)", "auth": "Official claude CLI login (subscription or API key)", "cli": "claude",
                    "url": "https://claude.ai/settings/usage"},
    "codex": {"name": "ChatGPT (Codex CLI)", "auth": "Official codex CLI login (ChatGPT plan or API key)", "cli": "codex",
              "url": "https://chatgpt.com/codex/settings/usage"},
    "antigravity": {"name": "Google AI plan (Antigravity CLI)", "auth": "Official agy CLI login (Google account)", "cli": "agy",
                    "url": "https://antigravity.google/docs/cli/credits/"},
    "grok": {"name": "Grok (Grok Build CLI)", "auth": "Official grok CLI login (Grok or X account)", "cli": "grok",
             "url": "https://docs.grok.com/build/overview"},
}


def load():
    try:
        d = json.loads(FILE.read_text())
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    clean = []
    for s in items:
        renews = str(s.get("renews_on") or "")[:10]
        if renews:
            date.fromisoformat(renews)  # ValueError if invalid
        clean.append({"id": str(s.get("id") or f"s{int(time.time() * 1000)}")[:40],
                      "name": str(s.get("name") or "Subscription")[:80], "provider": str(s.get("provider") or "")[:40],
                      "plan": str(s.get("plan") or "")[:60],
                      "price": float(s["price"]) if s.get("price") not in (None, "") else None,
                      "currency": str(s.get("currency") or "USD")[:8],
                      "cycle": "year" if s.get("cycle") == "year" else "month", "renews_on": renews or None,
                      "auth": str(s.get("auth") or "")[:120], "limits": str(s.get("limits") or "")[:300],
                      "url": str(s.get("url") or "")[:300] if str(s.get("url") or "").startswith("https://") else "",
                      "remind_days": int(s.get("remind_days") or 7)})
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(clean, indent=1))
    os.chmod(FILE, 0o600)
    return clean


def _add_months(d, months, day):
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    for dd in (day, 30, 29, 28):
        try:
            return date(y, m, dd)
        except ValueError:
            continue


def next_renewal(s, today=None):
    if not s.get("renews_on"):
        return None
    today = today or date.today()
    first = date.fromisoformat(s["renews_on"])
    step = 12 if s.get("cycle") == "year" else 1
    d, n = first, 0
    while d < today:  # roll forward past renewals, keeping the original day of month
        n += step
        d = _add_months(first, n, first.day)
    return d


def overview(today=None):
    today = today or date.today()
    items = []
    monthly = {}
    for s in load():
        n = next_renewal(s, today)
        items.append({**s, "next_renewal": n.isoformat() if n else None, "days_left": (n - today).days if n else None})
        if s.get("price"):
            monthly[s["currency"]] = monthly.get(s["currency"], 0) + (s["price"] / 12 if s["cycle"] == "year" else s["price"])
    clis = [{"id": k, "name": v["name"], "auth": v["auth"], "installed": bool(shutil.which(v["cli"])),
             "usage_url": v["url"], "tracked": any(s.get("provider") == k for s in items)} for k, v in KNOWN.items()]
    from app.usage import currency
    cs = currency.settings()
    conv = [currency.convert(v, k, cs["display"], cs["rates"]) for k, v in monthly.items()]
    total = round(sum(conv), 2) if conv and None not in conv else None
    return {"subscriptions": items, "monthly_total": {k: round(v, 2) for k, v in monthly.items()}, "clis": clis,
            "currency": cs["display"], "monthly_total_display": total if monthly else 0.0}


def remind(today=None, sent=None):
    """Called daily by the monitor: notify N days before a renewal."""
    today = today or date.today()
    out = []
    for s in overview(today)["subscriptions"]:
        if s["days_left"] is not None and s["days_left"] == s.get("remind_days", 7):
            out.append(s["id"])
            if NOTIFY:
                price = f" ({s['price']:g} {s['currency']})" if s.get("price") else ""
                NOTIFY(f"{s['name']} renews in {s['days_left']} days", f"Renewal on {s['next_renewal']}{price}.", "info")
    return out

