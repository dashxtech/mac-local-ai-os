"""170A/B/E/F: one usage ledger for everything that calls a model.

- Ask AI chats are read from the conversation store (their stats are saved
  with every answer), so nothing is counted twice.
- Agent and workflow calls are recorded here (data/usage.sqlite3).

Costs:
- cloud APIs: provider-reported cost, else tokens x the price table
  (data/pricing.json, editable in Usage & Costs);
- Claude Code / Codex / Antigravity: covered by the subscription, marginal cost 0; the
  "API value" shows what the same tokens would cost at public API list prices;
- local models: electricity, from measured chip power while the request ran
  (telemetry history) plus the fixed overhead, x the price per kWh;
- nodes (your own servers): local too, cost 0. Their power draw is not measured,
  and this Mac's chip power says nothing about it.
"""
import fnmatch
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

from app.core.config import DATA_DIR

DB_FILE = DATA_DIR / "usage.sqlite3"
PRICING_FILE = DATA_DIR / "pricing.json"
# gemini_cli was removed; its earlier runs stay in the history
SUBSCRIPTION_PROVIDERS = {"claude_code", "claude-code", "codex", "gemini_cli", "antigravity", "grok"}
_lock = threading.RLock()


def is_node(provider):
    """Models on your own nodes: conn:node-<id> and conn:node-auto (see monitoring/nodes.py)."""
    return (provider or "").startswith("conn:node-")


_db = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  source TEXT NOT NULL,          -- agent | workflow | chat
  provider TEXT, model TEXT, local INTEGER,
  prompt_tokens INTEGER, completion_tokens INTEGER,
  duration REAL, cost REAL, cost_kind TEXT,
  agent_id TEXT, task_id TEXT, workflow_id TEXT, project TEXT, ok INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
"""


def db():
    global _db
    if _db is None:
        DB_FILE.parent.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(DB_FILE, check_same_thread=False, isolation_level=None)
        _db.executescript(SCHEMA)
        cols = {r[1] for r in _db.execute("PRAGMA table_info(events)")}
        if "list_cost" not in cols:
            # what a subscription run would have cost at API prices (CLI's own estimate)
            _db.execute("ALTER TABLE events ADD COLUMN list_cost REAL DEFAULT 0")
        os.chmod(DB_FILE, 0o600)
    return _db


def close():
    global _db
    with _lock:
        if _db is not None:
            _db.close()
            _db = None


# ---- 170B: prices ------------------------------------------------------------------

def pricing():
    """[{pattern, provider, input, output}] prices in USD per 1M tokens."""
    try:
        data = json.loads(PRICING_FILE.read_text())
        return [p for p in data.get("models", []) if isinstance(p, dict) and p.get("pattern")]
    except (OSError, ValueError):
        return []


def save_pricing(models):
    PRICING_FILE.parent.mkdir(parents=True, exist_ok=True)
    clean = [{"pattern": str(m["pattern"])[:120], "provider": str(m.get("provider") or "*")[:80],
              "input": max(0.0, float(m.get("input") or 0)), "output": max(0.0, float(m.get("output") or 0))}
             for m in models]
    PRICING_FILE.write_text(json.dumps({"currency": "USD", "unit": "per 1M tokens", "models": clean}, indent=1))
    os.chmod(PRICING_FILE, 0o600)
    return clean


def price_for(provider, model):
    for p in pricing():
        if fnmatch.fnmatch((model or "").lower(), p["pattern"].lower()) and \
                fnmatch.fnmatch((provider or "").lower(), (p.get("provider") or "*").lower()):
            return p
    return None


def energy_settings():
    from app.monitoring import history
    s = history.settings()
    return float(s.get("electricity_price_per_kwh") or 0), s.get("currency") or "USD", float(s.get("idle_overhead_w") or 0)


def avg_power(start, end):
    """Mean chip power (W) measured while a local request ran, or None."""
    try:
        from app.monitoring import history
        with history._lock:
            r = history.db().execute(
                "SELECT AVG(value) FROM raw WHERE metric='power_total_w' AND ts BETWEEN ? AND ?",
                (int(start) - 5, int(end) + 5)).fetchone()
        return float(r[0]) if r and r[0] is not None else None
    except Exception:  # noqa: BLE001 - telemetry is optional
        return None


def cost_of(provider, model, local, prompt_tokens, completion_tokens, reported=0.0, start=None, duration=0.0):
    """Returns (cost, kind, currency)."""
    if is_node(provider):
        return 0.0, "energy", energy_settings()[1]
    if local:
        price, cur, overhead = energy_settings()
        if not price or not duration:
            return 0.0, "energy", cur
        watts = avg_power(start or time.time() - duration, (start or time.time() - duration) + duration)
        watts = (watts if watts is not None else 60.0) + overhead
        return round(watts * duration / 3600 / 1000 * price, 6), "energy", cur
    if provider in SUBSCRIPTION_PROVIDERS:
        return 0.0, "subscription", "USD"
    if reported:
        return round(float(reported), 6), "api", "USD"
    p = price_for(provider, model)
    if not p:
        return 0.0, "unpriced", "USD"
    return round(((prompt_tokens or 0) * p["input"] + (completion_tokens or 0) * p["output"]) / 1e6, 6), "api", "USD"


# Public API list prices (USD per 1M tokens, checked Dec 2026), used only to show what a
# subscription run would have cost through the API when the CLI gives no estimate and your
# own price table has no row for it. First match wins; "*" is the provider's default model.
REFERENCE_PRICES = [
    ("codex", "*5.5*pro*", 30.0, 180.0), ("codex", "*5.5*", 5.0, 30.0),
    ("codex", "*5.4*mini*", 0.75, 4.5), ("codex", "*5.4*nano*", 0.2, 1.25), ("codex", "*5.4*", 1.25, 7.5),
    ("codex", "*5.3*", 1.75, 14.0), ("codex", "*5.2*", 1.75, 14.0),
    ("codex", "*5.1*codex*mini*", 0.25, 2.0), ("codex", "*5.1*codex*max*", 1.25, 10.0),
    ("codex", "*5.1*codex*", 0.625, 5.0), ("codex", "*5.1*", 1.25, 10.0),
    ("codex", "*mini*", 0.25, 2.0), ("codex", "*nano*", 0.05, 0.4), ("codex", "*", 5.0, 30.0),
    ("antigravity", "*lite*", 0.3, 2.5), ("antigravity", "*flash*", 0.75, 3.75), ("antigravity", "*", 2.0, 12.0),
    ("gemini_cli", "*lite*", 0.3, 2.5), ("gemini_cli", "*flash*", 0.75, 3.75), ("gemini_cli", "*", 2.0, 12.0),
    ("grok", "*", 2.0, 6.0),
    ("claude_code", "*opus*", 5.0, 25.0), ("claude_code", "*haiku*", 1.0, 5.0), ("claude_code", "*", 3.0, 15.0),
]


def reference_price(provider, model):
    prov = "claude_code" if provider == "claude-code" else provider
    m = (model or "").lower()
    for p, pattern, inp, out in REFERENCE_PRICES:
        if p == prov and (pattern == "*" or fnmatch.fnmatch(m, pattern)):
            return {"input": inp, "output": out}
    return None


def list_value(provider, model, prompt_tokens, completion_tokens, reported=0.0):
    """What a subscription run (Claude Code / Codex / Antigravity) would cost through the API:
    the CLI's own estimate when it gives one (Claude Code), else your price table, else the
    public list price of that model, else 0."""
    if reported:
        return round(float(reported), 6)
    p = price_for(provider, model) or price_for(provider, "*") or reference_price(provider, model)
    if not p:
        return 0.0
    return round(((prompt_tokens or 0) * p["input"] + (completion_tokens or 0) * p["output"]) / 1e6, 6)


# ---- 170A: recording --------------------------------------------------------------

def record(source, provider, model, local, usage, duration, reported_cost=0.0, agent_id=None,
           task_id=None, workflow_id=None, project=None, ok=True, start=None):
    local = local or is_node(provider)
    usage = usage or {}
    pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    start = start if start is not None else time.time() - (duration or 0)
    cost, kind, _ = cost_of(provider, model, local, pt, ct, reported_cost, start, duration)
    listed = list_value(provider, model, pt, ct, reported_cost) if kind == "subscription" else 0.0
    with _lock:
        db().execute(
            "INSERT INTO events (ts, source, provider, model, local, prompt_tokens, completion_tokens, duration, "
            "cost, cost_kind, agent_id, task_id, workflow_id, project, ok, list_cost) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (start + (duration or 0), source, provider, model, int(bool(local)), pt, ct, round(duration or 0, 3),
             cost, kind, agent_id, task_id, workflow_id, project, int(bool(ok)), listed))
    return cost


def _chat_rows(since):
    """Ask AI answers from the conversation store, in ledger shape."""
    from app.services.conversation_store import DB_PATH as CONV_DB  # noqa: N811
    if not os.path.exists(CONV_DB):
        return []
    con = sqlite3.connect(f"file:{CONV_DB}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        iso_since = datetime.fromtimestamp(since, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        rows = con.execute("SELECT provider, model, stats_json, created_at, status FROM messages WHERE role='assistant' "
                           "AND status IN ('complete','cancelled','error') AND created_at >= ?", (iso_since,)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out = []
    from app.services import connections
    try:
        local_ids = {"splash"} | {"conn:" + c["id"] for c in connections.load()
                                  if c.get("local") or (c.get("local") is None and connections.is_local_url(c.get("base_url") or ""))}
    except Exception:  # noqa: BLE001
        local_ids = {"splash"}
    for r in rows:
        try:
            st = json.loads(r["stats_json"] or "{}")
        except ValueError:
            st = {}
        provider = r["provider"] or "splash"
        try:
            ts = datetime.fromisoformat((r["created_at"] or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        dur = float(st.get("duration") or 0)
        local = provider in local_ids or is_node(provider)
        cost, kind, _ = cost_of(provider, r["model"], local, st.get("prompt_tokens"), st.get("tokens"),
                                st.get("cost_usd") or 0, ts - dur, dur)
        listed = list_value(provider, r["model"], st.get("prompt_tokens"), st.get("tokens"),
                            st.get("cost_usd") or 0) if kind == "subscription" else 0.0
        out.append({"ts": ts, "source": "chat", "provider": provider, "model": r["model"] or "unknown",
                    "local": local, "prompt_tokens": int(st.get("prompt_tokens") or 0),
                    "completion_tokens": int(st.get("tokens") or 0), "duration": dur, "cost": cost,
                    "cost_kind": kind, "agent_id": None, "task_id": None, "workflow_id": None, "project": None,
                    "ok": r["status"] != "error", "ttft": st.get("ttft"), "list_cost": listed})
    return out


def events(since):
    with _lock:
        cur = db().execute("SELECT * FROM events WHERE ts >= ? ORDER BY ts", (since,))
        cols = [c[0] for c in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    for r in rows:
        r["local"] = bool(r["local"])
        r["ok"] = bool(r["ok"])
        r["list_cost"] = r.get("list_cost") or 0.0
        if is_node(r["provider"]):
            # older rows may carry an API price or this Mac's electricity
            r["local"], r["cost"], r["cost_kind"] = True, 0.0, "energy"
        if r["provider"] in SUBSCRIPTION_PROVIDERS and r["cost_kind"] != "subscription":
            # older rows (before the fix) counted the CLI's estimate as API spend
            r["list_cost"], r["cost"], r["cost_kind"] = r["cost"] or 0.0, 0.0, "subscription"
        if r["provider"] in SUBSCRIPTION_PROVIDERS and not r["list_cost"]:
            # rows saved before the list prices existed (Codex, Antigravity)
            r["list_cost"] = list_value(r["provider"], r["model"], r["prompt_tokens"], r["completion_tokens"])
    return rows + _chat_rows(since)


def _bucket():
    return {"requests": 0, "prompt_tokens": 0, "completion_tokens": 0, "duration": 0.0,
            "api_cost": 0.0, "energy_cost": 0.0, "errors": 0, "subscription_requests": 0, "list_cost": 0.0}


def _add(b, e):
    b["requests"] += 1
    b["prompt_tokens"] += e["prompt_tokens"] or 0
    b["completion_tokens"] += e["completion_tokens"] or 0
    b["duration"] += e["duration"] or 0
    if e["cost_kind"] == "energy":
        b["energy_cost"] += e["cost"] or 0
    elif e["cost_kind"] == "subscription":
        b["subscription_requests"] += 1
        b["list_cost"] += e.get("list_cost") or 0
    else:
        b["api_cost"] += e["cost"] or 0
    b["errors"] += 0 if e["ok"] else 1


def _round(b):
    b["api_cost"] = round(b["api_cost"], 4)
    b["energy_cost"] = round(b["energy_cost"], 4)
    b["list_cost"] = round(b["list_cost"], 4)
    b["duration"] = round(b["duration"], 1)
    b["tokens_per_s"] = round(b["completion_tokens"] / b["duration"], 1) if b["duration"] > 0 else None
    return b


def summary(days=30, now=None):
    now = now or time.time()
    since = now - days * 86400
    ev = events(since)
    total, local, cloud = _bucket(), _bucket(), _bucket()
    groups = {k: {} for k in ("provider", "model", "source", "agent", "workflow", "project", "day")}
    unpriced = set()
    for e in ev:
        _add(total, e)
        _add(local if e["local"] else cloud, e)
        keys = {"provider": e["provider"], "model": f"{e['provider']} · {e['model']}", "source": e["source"],
                "agent": e["agent_id"], "workflow": e["workflow_id"], "project": e["project"],
                "day": time.strftime("%Y-%m-%d", time.localtime(e["ts"]))}
        for g, k in keys.items():
            if k:
                b = groups[g].setdefault(k, _bucket())
                _add(b, e)
        if e["cost_kind"] == "unpriced":
            unpriced.add(f"{e['provider']} · {e['model']}")
    price, cur, _ = energy_settings()
    from app.usage import currency
    cs = currency.settings()
    display, missing = cs["display"], set()

    def money(b):
        """Adds api / energy / cost in the display currency (api_cost is USD, energy_cost is `cur`)."""
        api = currency.convert(b["api_cost"], "USD", display, cs["rates"])
        en = currency.convert(b["energy_cost"], cur, display, cs["rates"])
        if api is None:
            missing.update(c for c in ("USD", display) if c not in cs["rates"])
        if en is None:
            missing.update(c for c in (cur, display) if c not in cs["rates"])
        b["api"], b["energy"] = round(api or 0, 4), round(en or 0, 4)
        b["subscription_value"] = round(currency.convert(b["list_cost"], "USD", display, cs["rates"]) or 0, 4)
        b["cost"] = round(b["api"] + b["energy"], 4)
        return b

    out = {"days": days, "total": money(_round(total)), "local": money(_round(local)), "cloud": money(_round(cloud)),
           "energy_currency": cur, "energy_price_per_kwh": price, "api_currency": "USD",
           "unpriced_models": sorted(unpriced)}
    for g, d in groups.items():
        out["by_" + g] = sorted(({"key": k, **money(_round(v))} for k, v in d.items()),
                                key=lambda x: x["key"] if g == "day" else -(x["requests"]))
    out["currency"] = display
    out["missing_rates"] = sorted(missing)
    out["rates"] = cs
    return out


def performance(days=30, now=None):
    """170F: per model speed, latency and reliability from real use, plus benchmark results."""
    now = now or time.time()
    rows = {}
    for e in events(now - days * 86400):
        k = (e["provider"], e["model"])
        r = rows.setdefault(k, {"provider": e["provider"], "model": e["model"], "local": e["local"], "requests": 0,
                                "errors": 0, "tokens": 0, "seconds": 0.0, "ttft": [], "cost": 0.0,
                                "subscription": e["provider"] in SUBSCRIPTION_PROVIDERS})
        r["requests"] += 1
        r["errors"] += 0 if e["ok"] else 1
        if e["duration"] and e["completion_tokens"]:
            r["tokens"] += e["completion_tokens"]
            r["seconds"] += e["duration"]
        if e.get("ttft"):
            r["ttft"].append(float(e["ttft"]))
        r["cost"] += (e.get("list_cost") or 0) if r["subscription"] else (e["cost"] or 0)
    from app.usage import currency
    cs = currency.settings()
    _, ecur, _ = energy_settings()
    out = []
    for r in rows.values():
        t = sorted(r.pop("ttft"))
        conv = currency.convert(r["cost"], ecur if r["local"] else "USD", cs["display"], cs["rates"])
        r["cost_display"] = round(conv, 4) if conv is not None else None
        out.append({**r, "tokens_per_s": round(r["tokens"] / r["seconds"], 1) if r["seconds"] else None,
                    "median_ttft": round(t[len(t) // 2], 2) if t else None,
                    "success_rate": round(100 * (1 - r["errors"] / r["requests"]), 1) if r["requests"] else None,
                    "cost": round(r["cost"], 4)})
    out.sort(key=lambda r: -(r["requests"]))
    return out


def spent(since, agent_id=None, project=None, provider=None):
    """Cost and tokens since a time, for budgets."""
    total = {"cost": 0.0, "tokens": 0}
    for e in events(since):
        if agent_id and e["agent_id"] != agent_id:
            continue
        if project and e["project"] != project:
            continue
        if provider and e["provider"] != provider:
            continue
        total["cost"] += e["cost"] if e["cost_kind"] in ("api", "unpriced") else 0
        total["tokens"] += (e["prompt_tokens"] or 0) + (e["completion_tokens"] or 0)
    return total
