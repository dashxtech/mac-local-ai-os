"""167F: small cron parser (minute hour day-of-month month day-of-week)
with time zones. Supports *, lists, ranges, steps and @hourly/@daily/
@weekly/@monthly. Day-of-week 0 or 7 = Sunday."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo as _ZoneInfo


def local_timezone():
    """IANA name of this Mac's time zone (from /etc/localtime), UTC if unknown."""
    import os
    tz = os.environ.get("TZ", "")
    if tz and "/" in tz:
        return tz.lstrip(":")
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            name = target.split("zoneinfo/", 1)[1]
            _ZoneInfo(name)
            return name
    except Exception:  # noqa: BLE001
        pass
    return "UTC"


def ZoneInfo(tz):  # noqa: N802 - "local" means the time zone of this Mac
    return _ZoneInfo(local_timezone() if tz in ("", "local", None) else tz)

ALIASES = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@weekly": "0 0 * * 0",
           "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *"}
RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


class CronError(ValueError):
    pass


def _field(text, lo, hi):
    values = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise CronError(f"bad step in {text}")
            step = int(s)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            if not (a.isdigit() and b.isdigit()):
                raise CronError(f"bad range {part}")
            a, b = int(a), int(b)
        elif part.isdigit():
            a = b = int(part)
            if step > 1:
                b = hi
        else:
            raise CronError(f"bad value {part}")
        if a < lo or b > hi or a > b:
            raise CronError(f"{part} out of range {lo}-{hi}")
        values.update(range(a, b + 1, step))
    return values


def parse(expr):
    expr = ALIASES.get(expr.strip(), expr.strip())
    parts = expr.split()
    if len(parts) != 5:
        raise CronError("cron needs 5 fields: minute hour day month weekday")
    sets = [_field(p, lo, hi) for p, (lo, hi) in zip(parts, RANGES)]
    if 7 in sets[4]:
        sets[4].add(0)
    return sets, parts[2] == "*", parts[4] == "*"


def next_time(expr, after, tz="UTC"):
    """Next fire time (aware datetime in tz) strictly after `after`."""
    (mins, hours, days, months, wdays), dom_any, dow_any = parse(expr)
    zone = ZoneInfo(tz)
    t = after.astimezone(zone).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 24 * 60):
        if t.month not in months:
            t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
            continue
        dom_ok = t.day in days
        dow_ok = (t.isoweekday() % 7) in wdays
        day_ok = (dom_ok and dow_ok) if (dom_any or dow_any) else (dom_ok or dow_ok)
        if not day_ok:
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if t.hour not in hours:
            t = (t + timedelta(hours=1)).replace(minute=0)
            continue
        if t.minute not in mins:
            t += timedelta(minutes=1)
            continue
        return t
    raise CronError("no matching time within a year")


def validate(expr, tz):
    try:
        ZoneInfo(tz)
    except Exception:
        raise CronError(f"unknown time zone {tz}")
    next_time(expr, datetime.now(ZoneInfo(tz)), tz)
