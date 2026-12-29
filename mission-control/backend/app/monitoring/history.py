"""169A/B/F: persistent telemetry history with retention and roll-ups.

Raw samples every 10 s are kept for a short time; 1 min, 15 min and 1 h
roll-ups (min/avg/max) are kept much longer, so 15 min, 1 h, 24 h, 7 d,
30 d and 1 y charts all read a sensible amount of data.
"""
import json
import os
import sqlite3
import threading
import time

from app.core.config import DATA_DIR

DB_PATH = DATA_DIR / "telemetry.sqlite3"
SETTINGS_FILE = DATA_DIR / "monitoring-settings.json"

RESOLUTIONS = (60, 900, 3600)
DEFAULTS = {
    "sample_seconds": 10,
    "retention_raw_hours": 48,
    "retention_1m_days": 14,
    "retention_15m_days": 120,
    "retention_1h_days": 730,
    "electricity_price_per_kwh": 0.0,
    "currency": "USD",
    # Chip power excludes RAM, SSD, fans and PSU losses: estimate the wall power.
    "idle_overhead_w": 15.0,
}
RANGES = {"15m": 900, "1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400,
          "30d": 30 * 86400, "90d": 90 * 86400, "1y": 365 * 86400}

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw (ts INTEGER NOT NULL, metric TEXT NOT NULL, value REAL NOT NULL);
CREATE INDEX IF NOT EXISTS raw_mt ON raw(metric, ts);
CREATE INDEX IF NOT EXISTS raw_ts ON raw(ts);
CREATE TABLE IF NOT EXISTS rollup (
    res INTEGER NOT NULL, bucket INTEGER NOT NULL, metric TEXT NOT NULL,
    vmin REAL NOT NULL, vavg REAL NOT NULL, vmax REAL NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (res, metric, bucket));
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_lock = threading.RLock()
_conn = None


def db():
    global _conn
    with _lock:
        if _conn is None:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA synchronous=NORMAL")
            _conn.executescript(SCHEMA)
        return _conn


def close():
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


# Typical household price per kWh (2025) used until you enter your own, so
# costs are never shown as 0.00. Shown in the UI as "typical price".
TYPICAL_PRICE = {"USD": 0.17, "EUR": 0.29, "GBP": 0.25, "PLN": 1.10, "CHF": 0.32, "CAD": 0.13,
                 "AUD": 0.33, "SEK": 1.80, "NOK": 1.20, "DKK": 2.20, "CZK": 6.50, "JPY": 31.0}


def stored_settings():
    try:
        s = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


def settings():
    """Saved settings; a missing electricity price becomes the typical one."""
    s = stored_settings()
    s["price_is_default"] = False
    if not float(s.get("electricity_price_per_kwh") or 0):
        typical = TYPICAL_PRICE.get(str(s.get("currency") or "USD").upper())
        if typical:
            s["electricity_price_per_kwh"], s["price_is_default"] = typical, True
    return s


def save_settings(values):
    s = {**stored_settings(), **{k: v for k, v in values.items() if k in DEFAULTS}}
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(s, indent=2))
    os.chmod(SETTINGS_FILE, 0o600)
    return s


def record(values, ts=None):
    ts = int(ts if ts is not None else time.time())
    rows = [(ts, k, float(v)) for k, v in values.items()]
    if not rows:
        return
    with _lock:
        c = db()
        c.execute("BEGIN")
        c.executemany("INSERT INTO raw VALUES (?,?,?)", rows)
        c.execute("COMMIT")


def _get_state(key, default=0):
    r = db().execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return int(r[0]) if r else default


def _set_state(key, value):
    db().execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, str(int(value))))


def rollup(now=None):
    """Aggregate finished buckets: raw -> 1 m, 1 m -> 15 m, 15 m -> 1 h; then prune."""
    now = int(now if now is not None else time.time())
    with _lock:
        c = db()
        c.execute("BEGIN")
        source = None
        for res in RESOLUTIONS:
            done_until = _get_state(f"rollup_{res}")
            end = now - now % res  # only complete buckets
            if end <= done_until:
                source = res
                continue
            if source is None:
                c.execute(
                    "INSERT OR REPLACE INTO rollup SELECT ?, ts - ts % ?, metric, MIN(value), AVG(value), MAX(value), COUNT(*) "
                    "FROM raw WHERE ts >= ? AND ts < ? GROUP BY ts - ts % ?, metric",
                    (res, res, done_until, end, res))
            else:
                c.execute(
                    "INSERT OR REPLACE INTO rollup SELECT ?, bucket - bucket % ?, metric, MIN(vmin), "
                    "SUM(vavg * n) / SUM(n), MAX(vmax), SUM(n) FROM rollup "
                    "WHERE res = ? AND bucket >= ? AND bucket < ? GROUP BY bucket - bucket % ?, metric",
                    (res, res, source, done_until, end, res))
            _set_state(f"rollup_{res}", end)
            source = res
        s = settings()
        c.execute("DELETE FROM raw WHERE ts < ?", (now - int(s["retention_raw_hours"] * 3600),))
        for res, key in ((60, "retention_1m_days"), (900, "retention_15m_days"), (3600, "retention_1h_days")):
            c.execute("DELETE FROM rollup WHERE res = ? AND bucket < ?", (res, now - int(s[key] * 86400)))
        c.execute("COMMIT")


def pick_resolution(seconds):
    if seconds <= 6 * 3600:
        return 0
    if seconds <= 2 * 86400:
        return 60
    if seconds <= 30 * 86400:
        return 900
    return 3600


def query(metrics, seconds, now=None, points=360):
    """{metric: [[ts, avg, min, max], ...]} at a resolution fitting the range."""
    now = int(now if now is not None else time.time())
    start = now - seconds
    res = pick_resolution(seconds)
    out = {}
    with _lock:
        c = db()
        for m in metrics:
            if res == 0:
                step = max(1, seconds // points)
                rows = c.execute(
                    "SELECT ts - ts % ? AS b, AVG(value), MIN(value), MAX(value) FROM raw "
                    "WHERE metric = ? AND ts >= ? GROUP BY b ORDER BY b", (step, m, start)).fetchall()
            else:
                rows = c.execute(
                    "SELECT bucket, vavg, vmin, vmax FROM rollup WHERE res = ? AND metric = ? AND bucket >= ? "
                    "ORDER BY bucket", (res, m, start)).fetchall()
                # The newest, not yet rolled-up part comes from finer data.
                last = rows[-1][0] + res if rows else start
                finer = c.execute(
                    "SELECT ts - ts % ? AS b, AVG(value), MIN(value), MAX(value) FROM raw "
                    "WHERE metric = ? AND ts >= ? GROUP BY b ORDER BY b", (res, m, max(last, start))).fetchall()
                rows = rows + finer
            out[m] = [[r[0], round(r[1], 4), round(r[2], 4), round(r[3], 4)] for r in rows]
    return {"resolution": res or max(1, seconds // points), "from": start, "to": now, "series": out}


def latest(metric):
    with _lock:
        r = db().execute("SELECT ts, value FROM raw WHERE metric = ? ORDER BY ts DESC LIMIT 1", (metric,)).fetchone()
    return {"ts": r[0], "value": r[1]} if r else None


# ---- 169F: energy -------------------------------------------------------------

def energy(days=30, now=None):
    """Daily energy from chip power (integrated) plus a fixed overhead estimate."""
    now = int(now if now is not None else time.time())
    s = settings()
    start = now - days * 86400
    with _lock:
        c = db()
        # Hourly averages from roll-ups, newest hours from raw.
        rows = c.execute("SELECT bucket, vavg, n FROM rollup WHERE res = 3600 AND metric = 'power_total_w' "
                         "AND bucket >= ? ORDER BY bucket", (start,)).fetchall()
        last = rows[-1][0] + 3600 if rows else start
        recent = c.execute("SELECT ts - ts % 3600 AS b, AVG(value), COUNT(*) FROM raw WHERE metric = 'power_total_w' "
                           "AND ts >= ? GROUP BY b ORDER BY b", (last,)).fetchall()
        if not recent:
            recent = c.execute("SELECT bucket - bucket % 3600 AS b, SUM(vavg * n) / SUM(n), SUM(n) FROM rollup "
                               "WHERE res = 60 AND metric = 'power_total_w' AND bucket >= ? GROUP BY b ORDER BY b",
                               (last,)).fetchall()
    days_out = {}
    hours = 0
    for bucket, avg_w, _n in rows + recent:
        hours += 1
        frac = min(1.0, (now - bucket) / 3600)  # the current hour is partial
        day = time.strftime("%Y-%m-%d", time.localtime(bucket))
        d = days_out.setdefault(day, {"day": day, "kwh": 0.0, "chip_kwh": 0.0, "hours": 0})
        d["kwh"] += (avg_w + s["idle_overhead_w"]) * frac / 1000
        d["chip_kwh"] += avg_w * frac / 1000
        d["hours"] += 1
    price = float(s["electricity_price_per_kwh"] or 0)
    daily = []
    for d in sorted(days_out.values(), key=lambda x: x["day"]):
        d["kwh"] = round(d["kwh"], 4)
        d["chip_kwh"] = round(d["chip_kwh"], 4)
        d["cost"] = round(d["kwh"] * price, 4)
        daily.append(d)
    total = round(sum(d["kwh"] for d in daily), 4)
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    return {"daily": daily, "total_kwh": total, "total_cost": round(total * price, 2),
            "today_kwh": next((d["kwh"] for d in daily if d["day"] == today), 0.0),
            "price_per_kwh": price, "price_is_default": s["price_is_default"], "currency": s["currency"],
            "overhead_w": s["idle_overhead_w"], "hours_measured": hours}
