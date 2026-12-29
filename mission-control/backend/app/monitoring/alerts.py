"""169I: alert engine. Rules compare a history metric with a threshold for a
minimum duration; firing and resolving alerts become notifications."""
import json
import time
import uuid

from app.core.config import DATA_DIR
from app.monitoring import history
from app.monitoring.metrics import CATALOG

RULES_FILE = DATA_DIR / "alert-rules.json"
OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
       "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}
LEVELS = ("info", "warning", "critical")

DEFAULT_RULES = [
    {"id": "cpu-hot", "name": "CPU very hot", "metric": "cpu_temp_c", "op": ">", "threshold": 95, "for_seconds": 120, "level": "warning"},
    {"id": "gpu-hot", "name": "GPU very hot", "metric": "gpu_temp_c", "op": ">", "threshold": 95, "for_seconds": 120, "level": "warning"},
    {"id": "thermal", "name": "Thermal throttling", "metric": "thermal_level", "op": ">=", "threshold": 2, "for_seconds": 60, "level": "warning"},
    {"id": "mem-pressure", "name": "Memory pressure high", "metric": "mem_pressure", "op": ">=", "threshold": 2, "for_seconds": 60, "level": "warning"},
    {"id": "mem-critical", "name": "Memory pressure critical", "metric": "mem_pressure", "op": ">=", "threshold": 4, "for_seconds": 30, "level": "critical"},
    {"id": "swap", "name": "Mac is swapping", "metric": "swap_used_gib", "op": ">", "threshold": 2, "for_seconds": 300, "level": "warning"},
    {"id": "disk-low", "name": "Low disk space", "metric": "disk_free_gib", "op": "<", "threshold": 50, "for_seconds": 300, "level": "warning"},
    {"id": "disk-full", "name": "Disk almost full", "metric": "disk_used_percent", "op": ">", "threshold": 97, "for_seconds": 60, "level": "critical"},
    {"id": "ssd-hot", "name": "SSD hot", "metric": "ssd_temp_c", "op": ">", "threshold": 70, "for_seconds": 300, "level": "warning"},
    {"id": "splash-down", "name": "Splash is not responding", "metric": "svc_splash_up", "op": "<", "threshold": 1, "for_seconds": 60, "level": "critical"},
    {"id": "openwebui-down", "name": "Open WebUI is not responding", "metric": "svc_openwebui_up", "op": "<", "threshold": 1, "for_seconds": 120, "level": "warning"},
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, name TEXT NOT NULL, level TEXT NOT NULL,
    metric TEXT NOT NULL, value REAL, threshold REAL, started INTEGER NOT NULL,
    ended INTEGER, acknowledged INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS alerts_started ON alerts(started);
"""


def _db():
    c = history.db()
    c.executescript(SCHEMA)
    return c


def rules():
    try:
        data = json.loads(RULES_FILE.read_text())
        if isinstance(data, list):
            return data
    except (OSError, ValueError):
        pass
    return [dict(r, enabled=True) for r in DEFAULT_RULES]


def validate_rule(r):
    if r.get("op") not in OPS:
        raise ValueError(f"Unknown operator {r.get('op')}")
    if r.get("level") not in LEVELS:
        raise ValueError(f"Unknown level {r.get('level')}")
    m = str(r.get("metric", ""))
    if m not in CATALOG and not m.startswith("svc_"):
        raise ValueError(f"Unknown metric {m}")
    if not str(r.get("name", "")).strip():
        raise ValueError("Rule needs a name")


def save_rules(items):
    ids = set()
    for r in items:
        validate_rule(r)
        r.setdefault("id", uuid.uuid4().hex[:10])
        if r["id"] in ids:
            raise ValueError("Duplicate rule id")
        ids.add(r["id"])
    RULES_FILE.parent.mkdir(parents=True, exist_ok=True)
    RULES_FILE.write_text(json.dumps(items, indent=2))
    return items


class Engine:
    def __init__(self, notify=None):
        self.pending = {}  # rule_id -> first time the condition held
        self.notify = notify

    def _send(self, title, body, level):
        if self.notify:
            try:
                self.notify(title, body, level)
            except Exception:  # noqa: BLE001
                pass

    def evaluate(self, values, now=None):
        now = int(now if now is not None else time.time())
        with history._lock:
            c = _db()
            firing = {r[0]: r[1] for r in c.execute("SELECT rule_id, id FROM alerts WHERE ended IS NULL")}
        active = rules()
        # Nothing can bring these back to normal: the rule was removed or switched off, or the
        # service it watched is not on this Mac any more. Other readings may only be late.
        watched = {r["id"] for r in active if r.get("enabled", True)
                   and (not r["metric"].startswith("svc_") or r["metric"] in values)}
        for rid in [i for i in firing if i not in watched]:
            with history._lock:
                _db().execute("UPDATE alerts SET ended=? WHERE id=?", (now, firing.pop(rid)))
        for r in active:
            rid = r["id"]
            v = values.get(r["metric"])
            if not r.get("enabled", True) or v is None or r.get("op") not in OPS:
                self.pending.pop(rid, None)
                continue
            if OPS[r["op"]](v, float(r["threshold"])):
                since = self.pending.setdefault(rid, now)
                if rid not in firing and now - since >= int(r.get("for_seconds", 0)):
                    aid = uuid.uuid4().hex[:12]
                    with history._lock:
                        _db().execute("INSERT INTO alerts (id, rule_id, name, level, metric, value, threshold, started) "
                                      "VALUES (?,?,?,?,?,?,?,?)",
                                      (aid, rid, r["name"], r["level"], r["metric"], v, r["threshold"], now))
                    label, unit, _ = CATALOG.get(r["metric"], (r["metric"], "", ""))
                    if r["metric"].startswith("svc_"):
                        body = "Its health check is failing. Open Services to see its log or restart it."
                    else:
                        body = f"{label} is {v:g}{(' ' + unit) if unit else ''} (limit {r['op']} {r['threshold']:g})."
                    self._send(r["name"], body, r["level"])
            else:
                self.pending.pop(rid, None)
                if rid in firing:
                    with history._lock:
                        _db().execute("UPDATE alerts SET ended=? WHERE id=?", (now, firing[rid]))
                    self._send(f"Resolved: {r['name']}", "Back to normal.", "info")


def list_alerts(active_only=False, limit=200):
    with history._lock:
        c = _db()
        sql = "SELECT id, rule_id, name, level, metric, value, threshold, started, ended, acknowledged FROM alerts"
        if active_only:
            sql += " WHERE ended IS NULL"
        rows = c.execute(sql + " ORDER BY started DESC LIMIT ?", (limit,)).fetchall()
    keys = ("id", "rule_id", "name", "level", "metric", "value", "threshold", "started", "ended", "acknowledged")
    return [dict(zip(keys, r)) | {"acknowledged": bool(r[9])} for r in rows]


def acknowledge(alert_id):
    with history._lock:
        n = _db().execute("UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,)).rowcount
    return n > 0
