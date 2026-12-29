"""Which models the subscription CLIs really offer, kept up to date by itself.

API connections, local engines and nodes are asked for their models every
time a list is shown. The CLIs cannot be asked that cheaply, so their lists are
refreshed in the background (every REFRESH seconds) and kept in
data/model-catalog.json:

- Claude Code has no command that lists models: Anthropic's public model status
  page is read (active models only; nothing about you is sent).
- Codex: `codex debug models` (the catalog of your ChatGPT plan).
- Antigravity: `agy models` (the models of your Google account).
- Grok Build: `grok models` (the models of your Grok account).

None of this spends a request of your plan. When a check fails the last good
list stays, and the check is repeated after RETRY seconds.
"""
import asyncio
import json
import logging
import re
import time

import httpx

from app.core.config import DATA_DIR

log = logging.getLogger("model_catalog")
FILE = DATA_DIR / "model-catalog.json"
REFRESH = 3 * 3600
RETRY = 30 * 60
TICK = 5 * 60
TRANSPORT = None  # tests inject an httpx.MockTransport
CLAUDE_PAGE = "https://platform.claude.com/docs/en/about-claude/model-deprecations.md"
FAMILIES = ("opus", "sonnet", "haiku", "fable")
_locks = {}


class CatalogError(RuntimeError):
    pass


def load():
    try:
        data = json.loads(FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def entry(provider_id):
    e = load().get(provider_id)
    return e if isinstance(e, dict) else {}


def models(provider_id):
    """[{id, name}] of the last good check, or [] when there was none."""
    rows = entry(provider_id).get("models")
    return [m for m in rows if isinstance(m, dict) and isinstance(m.get("id"), str)] \
        if isinstance(rows, list) else []


def info(provider_id):
    e = entry(provider_id)
    return {"checked_at": e.get("checked_at"), "error": e.get("error")}


def _store(provider_id, **changes):
    data = load()
    old = data.get(provider_id)
    data[provider_id] = {**(old if isinstance(old, dict) else {}), **changes}
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(FILE)


# ---- Claude Code -------------------------------------------------------------

CLAUDE_ROW = re.compile(r"^\|\s*`?(claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?)`?\s*\|\s*(\w+)\s*\|", re.M)


def parse_claude(page):
    """Active models from the status table: the newest of every family first,
    then the older ones that still work."""
    found = {}
    for mid, family, major, minor, state in CLAUDE_ROW.findall(page):
        # Mythos needs special access, so it is not offered here
        if state.lower() == "active" and family != "mythos":
            found[mid] = (family, int(major), int(minor or 0))
    if not {"opus", "sonnet"} <= {v[0] for v in found.values()}:
        raise CatalogError("Anthropic's model page could not be read")
    order = [*FAMILIES, *sorted({v[0] for v in found.values()} - set(FAMILIES))]
    ranked = []
    for family in order:
        rows = sorted((m for m in found if found[m][0] == family), key=lambda m: found[m][1:], reverse=True)
        ranked += [(i > 0, order.index(family), i, m) for i, m in enumerate(rows)]
    out = []
    for _, _, _, mid in sorted(ranked):
        family, major, minor = found[mid]
        out.append({"id": mid, "name": f"{family.capitalize()} {major}" + (f".{minor}" if minor else "")})
    return out


async def _claude(provider, exe):
    kwargs = {"transport": TRANSPORT} if TRANSPORT is not None else {}
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, **kwargs) as c:
        r = await c.get(CLAUDE_PAGE)
        r.raise_for_status()
    return parse_claude(r.text)


# ---- Codex -------------------------------------------------------------------

def codex_rows(rows):
    """Visible models of a Codex catalog, best first."""
    def prio(r):
        p = r.get("priority")
        return p if isinstance(p, (int, float)) else 10000
    out = []
    for r in sorted((r for r in rows if isinstance(r, dict)), key=prio) if isinstance(rows, list) else []:
        slug = r.get("slug")
        if isinstance(slug, str) and str(r.get("visibility", "")).lower() not in ("hide", "hidden", "none"):
            name = r.get("display_name")
            out.append({"id": slug, "name": name if isinstance(name, str) and name else slug})
    return out


def parse_codex(text):
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        data = None
    out = codex_rows(data.get("models")) if isinstance(data, dict) else []
    if not out:
        raise CatalogError("Codex gave no model list")
    return out


async def _codex(provider, exe):
    return parse_codex(await _output(provider, [exe, "debug", "models"]))


# ---- Antigravity -------------------------------------------------------------

SLUG = re.compile(r"^[a-z][a-z0-9.]*(?:-[a-z0-9.]+)+$")


def parse_agy(text):
    """One model per line: "<slug>" or "<slug><tab><name>"."""
    out = []
    for line in text.splitlines():
        slug, _, name = line.strip().lstrip("*•- ").replace("\t", "  ").partition("  ")
        if SLUG.fullmatch(slug) and re.search(r"\d", slug):
            out.append({"id": slug, "name": name.strip() or slug})
    if not out:
        raise CatalogError("Antigravity gave no model list")
    return out


async def _agy(provider, exe):
    return parse_agy(await _output(provider, [exe, "models"]))


# ---- Grok Build --------------------------------------------------------------

GROK_ROW = re.compile(r"^\s*[*-]\s+([A-Za-z0-9][A-Za-z0-9._:-]{0,79})(?:\s+\(default\))?\s*$", re.M)


def parse_grok(text):
    """The rows under "Available models:", e.g. "  * grok-4.7 (default)"."""
    if "not authenticated" in text.lower():
        raise CatalogError("Grok Build is not signed in")
    out = [{"id": m, "name": m} for m in GROK_ROW.findall(text.partition("Available models:")[2])]
    if not out:
        raise CatalogError("Grok Build gave no model list")
    return out


async def _grok(provider, exe):
    return parse_grok(await _output(provider, [exe, "models"]))


async def _output(provider, args):
    code, out = await asyncio.to_thread(provider._run, args, 60)
    if code != 0:
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        raise CatalogError((lines[-1] if lines else f"exited with code {code}")[:200])
    return out


SOURCES = {"claude_code": _claude, "codex": _codex, "antigravity": _agy, "grok": _grok}


# ---- refreshing --------------------------------------------------------------

def _allowed():
    """With "local only" on, nothing asks a cloud service, not even for a list."""
    from app.services import policies
    return not policies.load().local_only


def due(provider_id, now=None):
    e = entry(provider_id)
    tried = e.get("tried_at") or 0
    age = (now or time.time()) - tried
    return age < 0 or age >= (RETRY if e.get("error") else REFRESH)


async def refresh(provider_id):
    """Check one CLI now. -> True when the list is fresh. Never raises."""
    from app.providers.cli import CLI_PROVIDERS
    provider = CLI_PROVIDERS[provider_id]
    async with _locks.setdefault(provider_id, asyncio.Lock()):
        exe = await asyncio.to_thread(provider.path)
        if not exe:
            return False
        now = time.time()
        if not _allowed():
            _store(provider_id, tried_at=now, error="Local only is on, so the list is not checked")
            return False
        try:
            found = await SOURCES[provider_id](provider, exe)
        except Exception as exc:  # noqa: BLE001 - the last good list stays
            log.warning("model list of %s: %s", provider_id, exc)
            _store(provider_id, tried_at=now, error=str(exc)[:200] or type(exc).__name__)
            return False
        _store(provider_id, models=found, tried_at=now, checked_at=now, error=None)
        return True


async def loop():
    await asyncio.sleep(15)
    while True:
        for pid in SOURCES:
            try:
                if due(pid):
                    await refresh(pid)
            except Exception:  # noqa: BLE001
                log.exception("model list of %s", pid)
        await asyncio.sleep(TICK)
