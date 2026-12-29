"""Module 30: Diagnostics. Health of every component in plain words, provider tests,
database checks, recent errors and a diagnostic report with secrets removed."""
import asyncio
import os
import platform
import re
import shutil
import sqlite3
import sys
import time

import httpx
from fastapi import APIRouter, Depends, Request

from app.core.config import BASE_DIR, DATA_DIR
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/diagnostics", tags=["diagnostics"], dependencies=[Depends(authorize)])

COLLECTOR_NAMES = {"smc": "Temperatures and fans (SMC)", "powermetrics": "CPU / GPU power (powermetrics)",
                   "memory": "Unified memory", "storage": "Storage and SMART", "splash": "Splash engine metrics"}

# ---- secrets never leave in a report -------------------------------------------

REDACT = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[private key removed]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"), "[key removed]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[key removed]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[token removed]"),
    (re.compile(r"\bxox[abpors]-[A-Za-z0-9-]{10,}"), "[token removed]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [removed]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|token|authorization|cookie)(\"?\s*[:=]\s*\"?)[^\s\"',;&]{4,}"),
     r"\1\2[removed]"),
    (re.compile(r"(?i)([?&](?:key|token|api_key|apikey|access_token|sig|signature)=)[^&\s]+"), r"\1[removed]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[email removed]"),
    (re.compile(r"\b[0-9a-f]{40,}\b", re.I), "[long hex removed]"),
]


def redact(text):
    text = str(text)
    for rx, repl in REDACT:
        text = rx.sub(repl, text)
    home = os.path.expanduser("~")
    if home and home != "/":
        text = text.replace(home, "~")
    return text


# ---- checks -------------------------------------------------------------------

def item(cid, title, status, detail, action=None):
    """status: ok | warn | bad | off (not set up / not used)."""
    return {"id": cid, "title": title, "status": status, "detail": detail, "action": action}


async def engines():
    from app.services import connections
    out = []
    try:
        health = (await asyncio.wait_for(connections.health_all(), 20))["providers"]
    except Exception as exc:  # noqa: BLE001
        return [item("providers", "AI providers", "bad", f"Could not check providers: {type(exc).__name__}")]
    for p in health:
        name = p.get("name") or p.get("provider")
        if p.get("ok"):
            bits = []
            if p.get("models") is not None:
                bits.append(f"{p['models']} model(s)")
            if p.get("latency_ms") is not None:
                bits.append(f"answered in {p['latency_ms']} ms")
            if p.get("detail"):
                bits.append(p["detail"])
            out.append(item(f"provider:{p['provider']}", name, "ok", ", ".join(bits) or "Reachable", "Connections"))
        else:
            err = str(p.get("error") or "Not reachable")
            missing = re.search(r"not installed|disabled|not signed", err, re.I)
            out.append(item(f"provider:{p['provider']}", name, "off" if missing else "bad", redact(err), "Connections"))
    return out


def collectors(request):
    native = getattr(request.app.state, "native", None)
    if native is None:
        return [item("collectors", "Telemetry collectors", "off", "Not running in this process.")]
    out = []
    for name, rec in native.snapshot().items():
        title = COLLECTOR_NAMES.get(name, name)
        st = rec.get("status")
        age = rec.get("age_seconds")
        if st == "available":
            out.append(item(f"collector:{name}", title, "ok", f"Fresh data ({age:.0f} s old)." if age is not None else "Fresh data."))
        elif st == "starting":
            out.append(item(f"collector:{name}", title, "warn", "Starting, no data yet."))
        elif st == "stale":
            out.append(item(f"collector:{name}", title, "warn",
                            f"No new data for {age:.0f} s." if age is not None else "No new data."))
        else:
            out.append(item(f"collector:{name}", title, "bad", redact(rec.get("error") or "Not working."), "Services"))
    return out


def services():
    from app.monitoring import services as svc
    out = []
    try:
        found = svc.discover()
    except Exception as exc:  # noqa: BLE001
        return [item("services", "Background services", "bad", f"Could not list services: {type(exc).__name__}")]
    if not found:
        return [item("services", "Background services", "off", "No Splash / Open WebUI / Ollama services found on this Mac.")]
    for s in found.values():
        st = svc.launchd_state(s)
        running = st["state"] == "running"
        detail = f"Running (pid {st['pid']})." if running else f"State: {st['state']}" + (
            f", last exit code {st['last_exit']}." if st.get("last_exit") not in (None, 0) else ".")
        out.append(item(f"service:{s['id']}", s["name"], "ok" if running else "bad", detail, "Services"))
    return out


def databases():
    from app.system import database
    out = []
    for d in database.status(check=True)["databases"]:
        size = d["size_bytes"] / 2**20
        if d["ok"] is False:
            out.append(item(f"db:{d['file']}", d["name"], "bad", redact(d.get("problem") or "Integrity check failed"), "Settings"))
        else:
            out.append(item(f"db:{d['file']}", d["name"], "ok",
                            f"Integrity OK · {size:.1f} MB · {d.get('tables', 0)} tables · schema v{d.get('schema_version', 0)}"))
    return out or [item("db", "Databases", "off", "No databases yet.")]


def storage_and_security():
    out = []
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        probe = DATA_DIR / ".diag-write-test"
        probe.write_text("ok")
        probe.unlink()
        out.append(item("data-dir", "App data folder", "ok", "Writable."))
    except OSError as exc:
        out.append(item("data-dir", "App data folder", "bad", f"Cannot write: {exc.strerror or exc}"))
    free = shutil.disk_usage(DATA_DIR if DATA_DIR.exists() else BASE_DIR).free / 2**30
    out.append(item("disk", "Free disk space", "ok" if free >= 20 else "warn" if free >= 5 else "bad", f"{free:.0f} GiB free."))
    from app.services import vault
    if vault.file_store():
        out.append(item("vault", "API Vault", "warn", "Secrets are kept in a protected file store, not the macOS Keychain.", "API Vault"))
    elif shutil.which("security"):
        out.append(item("vault", "API Vault", "ok", "macOS Keychain available."))
    else:
        out.append(item("vault", "API Vault", "bad", "macOS Keychain tool not found.", "API Vault"))
    from app.agents.tools import sandbox_available
    out.append(item("sandbox", "Agent sandbox", "ok" if sandbox_available() else "warn",
                    "Agent shell and Python run in the macOS sandbox." if sandbox_available()
                    else "sandbox-exec not available: agent tools run without extra isolation."))
    from app.agents import intel
    s = intel.search_settings()
    if s["provider"] == "duckduckgo" or not s["searxng_url"]:
        out.append(item("search", "Web search", "ok", "DuckDuckGo (no SearXNG configured). Use Test web search to try it.", "Security"))
    else:
        out.append(item("search", "Web search", "ok", f"SearXNG configured (from {s['source'].replace('-', ' ')}), DuckDuckGo as backup. "
                                                     "Use Test web search to try it.", "Security"))
    return out


def versions():
    import fastapi
    from app.system import updates, version
    v = {"Mac Local AI OS": version.current(), "Python": sys.version.split()[0],
         "FastAPI": fastapi.__version__, "httpx": httpx.__version__, "SQLite": sqlite3.sqlite_version}
    try:
        import uvicorn
        v["Uvicorn"] = uvicorn.__version__
    except ImportError:
        pass
    mac = platform.mac_ver()[0]
    v["macOS" if mac else "System"] = mac or f"{platform.system()} {platform.release()}"
    v["Chip"] = platform.machine()
    try:
        c = updates.info().get("commit")
        if c:
            v["Code version"] = c["hash"][:7]
    except Exception:  # noqa: BLE001
        pass
    return v


def recent_errors(limit=15):
    from app.monitoring import services as svc
    out = []
    for source in ("backend",):
        try:
            r = svc.tail(source, lines=limit, level="error")
        except KeyError:
            continue
        out += [{"source": r["source"]["name"], "text": redact(line["text"])[:600]} for line in r["lines"]]
    return out[-limit:]


async def run_all(request):
    eng, rest = await asyncio.gather(
        engines(),
        asyncio.to_thread(lambda: (services(), databases(), storage_and_security(), versions(), recent_errors())))
    svc, dbs, sec, ver, errors = rest
    groups = [
        {"id": "engines", "title": "AI engines and providers", "checks": eng},
        {"id": "collectors", "title": "Telemetry collectors", "checks": collectors(request)},
        {"id": "services", "title": "Background services", "checks": svc},
        {"id": "databases", "title": "Databases", "checks": dbs},
        {"id": "system", "title": "Storage, vault and security", "checks": sec},
    ]
    counts = {"ok": 0, "warn": 0, "bad": 0, "off": 0}
    for g in groups:
        for c in g["checks"]:
            counts[c["status"]] += 1
    return {"groups": groups, "counts": counts, "versions": ver, "errors": errors, "checked_at": time.time()}


@router.get("")
async def diagnostics(request: Request):
    return await run_all(request)


@router.post("/search-test")
async def search_test():
    from app.agents import intel
    started = time.monotonic()
    try:
        r = await asyncio.wait_for(intel.search("Mac Studio", limit=3), 30)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": redact(f"Web search failed: {exc}")[:300]}
    ms = round((time.monotonic() - started) * 1000)
    name = {"searxng": "SearXNG", **intel.API_NAMES}.get(r["provider"], "DuckDuckGo")
    detail = f"{name} returned {len(r['results'])} result(s) in {ms} ms."
    if r.get("fallback"):
        detail += f" {redact(r['fallback'])[:160]}, so {name} was used."
    return {"ok": bool(r["results"]), "provider": r["provider"], "detail": detail}


@router.get("/report")
async def report(request: Request):
    d = await run_all(request)
    mark = {"ok": "OK", "warn": "WARNING", "bad": "PROBLEM", "off": "not set up"}
    lines = ["# Mac Local AI OS diagnostic report", "",
             f"Created {time.strftime('%Y-%m-%d %H:%M %Z')}. Secrets, e-mail addresses and your home folder path are removed.", "",
             "## Versions", ""]
    lines += [f"- {k}: {v}" for k, v in d["versions"].items()]
    c = d["counts"]
    lines += ["", f"## Summary: {c['ok']} OK, {c['warn']} warnings, {c['bad']} problems, {c['off']} not set up", ""]
    for g in d["groups"]:
        lines += [f"### {g['title']}", ""]
        lines += [f"- [{mark[x['status']]}] {x['title']}: {x['detail']}" for x in g["checks"]]
        lines.append("")
    lines += ["## Recent errors in the backend log", ""]
    lines += [f"    {e['text']}" for e in d["errors"]] or ["None."]
    text = redact("\n".join(lines)) + "\n"
    return {"text": text, "filename": f"mac-local-ai-os-diagnostics-{time.strftime('%Y%m%d-%H%M')}.md"}
