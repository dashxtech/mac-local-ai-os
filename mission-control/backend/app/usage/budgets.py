"""170C: spending and token budgets for agents, projects, providers or everything.

data/budgets.json: [{id, name, scope: global|agent|project|provider, target, period: day|week|month,
limit_cost (USD, cloud APIs only), limit_tokens, action: warn|block, enabled}]
A warning is sent once at 80 % and once at 100 % per period; "block" stops new
agent/workflow calls (and Ask AI for global/provider budgets) until the period ends.
"""
import json
import os
import time
from datetime import datetime, timedelta

from app.core.config import DATA_DIR
from app.usage import currency, ledger

FILE = DATA_DIR / "budgets.json"
STATE = DATA_DIR / "budgets-state.json"
NOTIFY = None   # set by the monitor: callable(title, body, level)


class BudgetExceeded(Exception):
    pass


def load():
    try:
        d = json.loads(FILE.read_text())
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    clean = []
    for b in items:
        scope = b.get("scope") if b.get("scope") in ("global", "agent", "project", "provider") else "global"
        period = b.get("period") if b.get("period") in ("day", "week", "month") else "month"
        clean.append({
            "id": str(b.get("id") or f"b{int(time.time() * 1000)}")[:40], "name": str(b.get("name") or "Budget")[:60],
            "scope": scope, "target": None if scope == "global" else str(b.get("target") or "")[:80],
            "period": period,
            "limit_cost": float(b["limit_cost"]) if b.get("limit_cost") not in (None, "") else None,
            "limit_tokens": int(b["limit_tokens"]) if b.get("limit_tokens") not in (None, "") else None,
            "action": "block" if b.get("action") == "block" else "warn", "enabled": bool(b.get("enabled", True)),
            "currency": str(b.get("currency") or "USD").upper()[:3],
        })
    for b in clean:
        if b["scope"] != "global" and not b["target"]:
            raise ValueError(f"Budget '{b['name']}' needs a target")
        if b["limit_cost"] is None and b["limit_tokens"] is None:
            raise ValueError(f"Budget '{b['name']}' needs a cost or token limit")
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps(clean, indent=1))
    os.chmod(FILE, 0o600)
    return clean


def period_start(period, now=None):
    d = datetime.fromtimestamp(now or time.time())
    d = d.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        d -= timedelta(days=d.weekday())
    elif period == "month":
        d = d.replace(day=1)
    return d.timestamp()


def status(b, now=None):
    since = period_start(b["period"], now)
    kw = {"agent": {"agent_id": b["target"]}, "project": {"project": b["target"]},
          "provider": {"provider": b["target"]}}.get(b["scope"], {})
    s = ledger.spent(since, **kw)
    cur = b.get("currency") or "USD"
    spent_cost = currency.convert(s["cost"], "USD", cur)
    if spent_cost is None:  # no exchange rate yet: compare in USD
        cur, spent_cost = "USD", s["cost"]
    ratios = []
    if b["limit_cost"]:
        ratios.append(spent_cost / b["limit_cost"])
    if b["limit_tokens"]:
        ratios.append(s["tokens"] / b["limit_tokens"])
    used = max(ratios) if ratios else 0.0
    return {**b, "currency": b.get("currency") or "USD", "spent_cost": round(spent_cost, 4), "spent_currency": cur, "spent_tokens": s["tokens"], "used": round(used, 4),
            "period_start": since, "exceeded": used >= 1}


def all_status(now=None):
    return [status(b, now) for b in load()]


def _notify_once(b, level, now=None):
    key = f"{b['id']}:{int(period_start(b['period'], now))}:{level}"
    try:
        st = json.loads(STATE.read_text())
    except (OSError, ValueError):
        st = {}
    if st.get(key):
        return
    st[key] = time.time()
    STATE.write_text(json.dumps({k: v for k, v in st.items() if time.time() - v < 40 * 86400}))
    if NOTIFY:
        pct = "80 %" if level == "warn80" else "100 %"
        NOTIFY(f"Budget {pct}: {b['name']}", f"{b['spent_cost']:.2f} {b['spent_currency']} / {b['spent_tokens']:,} tokens used this {b['period']}.",
               "warning" if level == "warn80" else "critical")


def check(agent_id=None, project=None, provider=None, chat=False, now=None):
    """Raises BudgetExceeded when a blocking budget that applies is used up; sends warnings."""
    for b in load():
        if not b["enabled"]:
            continue
        applies = (b["scope"] == "global" or (b["scope"] == "provider" and b["target"] == provider)
                   or (not chat and b["scope"] == "agent" and b["target"] == agent_id)
                   or (not chat and b["scope"] == "project" and project and b["target"] == project))
        if not applies:
            continue
        s = status(b, now)
        if s["used"] >= 0.8:
            _notify_once(s, "warn80" if s["used"] < 1 else "full", now)
        if s["exceeded"] and b["action"] == "block":
            raise BudgetExceeded(f"Budget '{b['name']}' is used up for this {b['period']}")
