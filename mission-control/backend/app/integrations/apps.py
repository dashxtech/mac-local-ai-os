"""172B: app integrations.

Each connected app is stored in data/integrations.json (no secrets); its
token, password or webhook URL lives in the API Vault (macOS Keychain)
under "app-<id>". Agents use two tools:

* app_read  - read-only lookups (orders, issues, pages, unread mail...).
* app_send  - sends something out (webhook, Slack message). It ALWAYS waits
              for the user's OK in Approvals, where the text can be edited.

Nothing here posts on social networks or sends email by itself: those stay
drafts (draft_email / draft_post) that the user sends.
"""
import asyncio
import email
import email.header
import imaplib
import json
import os
import re
import socket
import ssl
import threading
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from app.core.config import DATA_DIR

FILE = DATA_DIR / "integrations.json"
_lock = threading.Lock()
transport = None  # tests inject an httpx.MockTransport
TIMEOUT = httpx.Timeout(20)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class AppError(Exception):
    pass


# What each app type needs and what agents may do with it.
CATALOG = {
    "webhook": {
        "name": "Webhook (Zapier, Make, n8n, IFTTT)", "category": "Automation",
        "summary": "Start one of your Zaps, Make scenarios or n8n flows. Agents send a short JSON "
                   "message to your webhook, always after your OK.",
        "fields": [], "secret": "Webhook URL", "secret_hint": "https://hooks.zapier.com/hooks/catch/…",
        "reads": [], "sends": ["trigger"],
    },
    "slack": {
        "name": "Slack", "category": "Messaging",
        "summary": "Post a message to one Slack channel through an incoming webhook, always after your OK.",
        "fields": [], "secret": "Incoming webhook URL", "secret_hint": "https://hooks.slack.com/services/…",
        "reads": [], "sends": ["message"],
    },
    "shopify": {
        "name": "Shopify", "category": "Commerce",
        "summary": "Read orders, products and the customer count of your store (read-only token).",
        "fields": [{"key": "shop", "label": "Store address", "hint": "your-store.myshopify.com"}],
        "secret": "Admin API access token (read scopes only)", "secret_hint": "shpat_…",
        "reads": ["orders", "products", "customers_count"], "sends": [],
    },
    "github": {
        "name": "GitHub", "category": "Developer",
        "summary": "Read issues, pull requests and releases of your repositories.",
        "fields": [{"key": "default_repo", "label": "Default repository (optional)", "hint": "owner/repo"}],
        "secret": "Personal access token (read-only)", "secret_hint": "github_pat_…",
        "reads": ["issues", "pulls", "releases"], "sends": [],
    },
    "notion": {
        "name": "Notion", "category": "Notes",
        "summary": "Search the pages you shared with your Notion integration.",
        "fields": [], "secret": "Internal integration secret", "secret_hint": "ntn_…",
        "reads": ["search"], "sends": [],
    },
    "imap": {
        "name": "Email inbox (IMAP)", "category": "Email",
        "summary": "Read the newest or unread emails of one mailbox, read-only. Replies stay drafts.",
        "fields": [{"key": "host", "label": "IMAP server", "hint": "imap.gmail.com"},
                   {"key": "user", "label": "Email address", "hint": "you@example.com"}],
        "secret": "App password", "secret_hint": "app-specific password",
        "reads": ["inbox", "unread"], "sends": [],
    },
}


def now():
    return datetime.now(timezone.utc).isoformat()


def load():
    try:
        data = json.loads(FILE.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)


def get(app_id):
    return next((a for a in load() if a["id"] == app_id), None)


def secret_name(app_id):
    return f"app-{app_id}"


def find(ref):
    """An app by id or (case-insensitive) name, as agents may use either."""
    items = [a for a in load() if a.get("enabled", True)]
    ref = str(ref or "").strip().lower()
    for a in items:
        if a["id"] == ref or a["name"].lower() == ref:
            return a
    same_type = [a for a in items if a["type"] == ref]
    if len(same_type) == 1:
        return same_type[0]
    raise AppError(f"No connected app called '{ref}'. Connected: "
                   + (", ".join(f"{a['name']} ({a['type']})" for a in items) or "none"))


def update(app_id, **fields):
    with _lock:
        items = load()
        for a in items:
            if a["id"] == app_id:
                a.update(fields)
                save(items)
                return a
    return None


def add(kind, name, config):
    with _lock:
        items = load()
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or kind
        app_id, n = base, 2
        while any(a["id"] == app_id for a in items):
            app_id, n = f"{base}-{n}", n + 1
        item = {"id": app_id, "type": kind, "name": name, "config": config, "enabled": True,
                "created_at": now(), "last_check": None, "last_ok": None, "last_error": None,
                "reads": 0, "sends": 0}
        items.append(item)
        save(items)
    return item


def remove(app_id):
    with _lock:
        items = load()
        rest = [a for a in items if a["id"] != app_id]
        save(rest)
        return len(rest) != len(items)


# ---- validation ------------------------------------------------------------------

def check_https(url, hosts=None):
    p = urlparse(url or "")
    if p.scheme != "https" or not p.hostname:
        raise AppError("The address must start with https://")
    if hosts and not any(p.hostname == h or p.hostname.endswith("." + h) for h in hosts):
        raise AppError("This address does not belong to " + " / ".join(hosts))
    return url


def check_config(kind, config, secret):
    spec = CATALOG[kind]
    out = {}
    for f in spec["fields"]:
        v = str(config.get(f["key"]) or "").strip()
        if v:
            out[f["key"]] = v[:200]
    if kind == "webhook" and secret:
        check_https(secret)
    if kind == "slack" and secret:
        check_https(secret, ["hooks.slack.com"])
    if kind == "shopify":
        shop = out.get("shop", "").removeprefix("https://").strip("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", shop):
            raise AppError("Store address must look like your-store.myshopify.com")
        out["shop"] = shop
    if kind == "github" and out.get("default_repo") and not re.fullmatch(r"[\w.-]+/[\w.-]+", out["default_repo"]):
        raise AppError("Repository must look like owner/repo")
    if kind == "imap":
        if not re.fullmatch(r"[A-Za-z0-9.-]+", out.get("host", "")):
            raise AppError("IMAP server must be a host name, e.g. imap.gmail.com")
        if "@" not in out.get("user", ""):
            raise AppError("Email address is missing")
    return out


# ---- calls -----------------------------------------------------------------------

def client(**kw):
    kw.setdefault("timeout", TIMEOUT)
    if transport is not None:
        kw["transport"] = transport
    return httpx.AsyncClient(**kw)


def secret_for(app):
    from app.services import vault
    s = vault.get_secret(secret_name(app["id"]))
    if not s:
        raise AppError(f"{app['name']} has no saved token. Open App integrations and connect it again.")
    return s


def clip(text, n=12000):
    return text if len(text) <= n else text[:n] + "\n…(shortened)"


async def read(app, action, args):
    kind = app["type"]
    spec = CATALOG[kind]
    if action not in spec["reads"]:
        raise AppError(f"{app['name']} can: " + (", ".join(spec["reads"]) or "nothing to read")
                       + (". Use app_send for: " + ", ".join(spec["sends"]) if spec["sends"] else ""))
    token = secret_for(app)
    limit = max(1, min(int(args.get("limit") or 10), 50))
    if kind == "shopify":
        base = f"https://{app['config']['shop']}/admin/api/2025-01"
        h = {"X-Shopify-Access-Token": token}
        async with client(headers=h) as c:
            if action == "customers_count":
                r = await c.get(base + "/customers/count.json")
                r.raise_for_status()
                return f"Customers: {r.json().get('count')}"
            path = "/orders.json?status=any&limit=%d" % limit if action == "orders" else "/products.json?limit=%d" % limit
            r = await c.get(base + path)
            r.raise_for_status()
            rows = r.json().get(action, [])
        if action == "orders":
            return clip("\n".join(f"- {o.get('name')} · {o.get('created_at', '')[:10]} · {o.get('total_price')} "
                                  f"{o.get('currency')} · {o.get('financial_status')}/{o.get('fulfillment_status') or 'unfulfilled'}"
                                  for o in rows) or "No orders.")
        return clip("\n".join(f"- {p.get('title')} · {p.get('status')} · {len(p.get('variants') or [])} variants"
                              for p in rows) or "No products.")
    if kind == "github":
        repo = str(args.get("repo") or app["config"].get("default_repo") or "")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise AppError("Give repo as owner/repo")
        h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        async with client(headers=h, base_url="https://api.github.com") as c:
            params = {"per_page": limit, **({"state": "open"} if action != "releases" else {})}
            r = await c.get(f"/repos/{repo}/{action}", params=params)
            r.raise_for_status()
            rows = r.json()
        if action == "releases":
            return clip("\n".join(f"- {x.get('tag_name')} · {x.get('published_at', '')[:10]} · {x.get('html_url')}" for x in rows) or "No releases.")
        return clip("\n".join(f"- #{x.get('number')} {x.get('title')} · by {x.get('user', {}).get('login')} · {x.get('html_url')}"
                              for x in rows if action == "pulls" or "pull_request" not in x) or "Nothing open.")
    if kind == "notion":
        h = {"Authorization": f"Bearer {token}", "Notion-Version": "2022-06-28"}
        async with client(headers=h) as c:
            r = await c.post("https://api.notion.com/v1/search",
                             json={"query": str(args.get("query") or "")[:200], "page_size": limit})
            r.raise_for_status()
            rows = r.json().get("results", [])

        def title(x):
            for v in (x.get("properties") or {}).values():
                if v.get("type") == "title":
                    return "".join(t.get("plain_text", "") for t in v.get("title", []))
            return "".join(t.get("plain_text", "") for t in x.get("title", []) or []) or "(untitled)"
        return clip("\n".join(f"- {title(x)} · {x.get('object')} · {x.get('url')}" for x in rows) or "Nothing found.")
    if kind == "imap":
        return await asyncio.to_thread(read_mail, app, token, action == "unread", limit)
    raise AppError("Nothing to read")


def _decode(value):
    parts = email.header.decode_header(value or "")
    return "".join(p.decode(c or "utf-8", "replace") if isinstance(p, bytes) else p for p, c in parts)


def read_mail(app, password, unread_only, limit):
    """Read-only: the mailbox is opened with readonly=True, so nothing is
    marked as read, moved or deleted."""
    host, user = app["config"]["host"], app["config"]["user"]
    try:
        socket.getaddrinfo(host, 993)
        with imaplib.IMAP4_SSL(host, 993, ssl_context=ssl.create_default_context(), timeout=20) as m:
            m.login(user, password)
            m.select("INBOX", readonly=True)
            typ, data = m.search(None, "UNSEEN" if unread_only else "ALL")
            ids = (data[0] or b"").split()[-limit:][::-1]
            out = []
            for i in ids:
                typ, msg = m.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)] BODY.PEEK[TEXT]<0.600>)")
                head = email.message_from_bytes(msg[0][1])
                text = msg[1][1].decode("utf-8", "replace") if len(msg) > 1 and isinstance(msg[1], tuple) else ""
                out.append(f"- From: {_decode(head.get('From'))}\n  Subject: {_decode(head.get('Subject'))}\n"
                           f"  Date: {head.get('Date')}\n  Start: {' '.join(text.split())[:300]}")
    except (OSError, imaplib.IMAP4.error) as exc:
        raise AppError(f"Mailbox error: {exc}")
    return clip("\n".join(out) or ("No unread emails." if unread_only else "The inbox is empty."))


async def send(app, args):
    kind = app["type"]
    if not CATALOG[kind]["sends"]:
        raise AppError(f"{app['name']} is read-only. Use app_read.")
    url = secret_for(app)
    text = str(args.get("text") or "").strip()
    if not text:
        raise AppError("Missing argument: text")
    if kind == "slack":
        check_https(url, ["hooks.slack.com"])
        body = {"text": text[:4000]}
    else:
        check_https(url)
        body = {"text": text[:20000], "source": "Mac Local AI OS", "sent_at": now()}
        data = args.get("data")
        if isinstance(data, dict):
            body["data"] = data
    async with client() as c:
        r = await c.post(url, json=body)
    if r.status_code >= 400:
        raise AppError(f"{app['name']} answered HTTP {r.status_code}")
    return f"Sent to {app['name']} (HTTP {r.status_code})."


async def test(app):
    """A harmless check: reads something small; webhooks are only validated
    (calling them would start the automation)."""
    try:
        kind = app["type"]
        secret = secret_for(app)
        if kind in ("webhook", "slack"):
            check_https(secret, ["hooks.slack.com"] if kind == "slack" else None)
            msg = "Address looks right. It is only called when you approve a message."
        elif kind == "shopify":
            msg = await read(app, "customers_count", {})
        elif kind == "github":
            async with client(headers={"Authorization": f"Bearer {secret}"}) as c:
                r = await c.get("https://api.github.com/user")
                r.raise_for_status()
                msg = f"Signed in as {r.json().get('login')}"
        elif kind == "notion":
            out = await read(app, "search", {"query": "", "limit": 3})
            msg = f"OK, {out.count(chr(10)) + 1 if out != 'Nothing found.' else 0} pages visible"
        else:
            await read(app, "unread", {"limit": 1})
            msg = "OK, mailbox opened (read-only)"
        update(app["id"], last_check=now(), last_ok=True, last_error=None)
        return {"ok": True, "message": msg}
    except (AppError, httpx.HTTPError) as exc:
        err = describe(exc)
        update(app["id"], last_check=now(), last_ok=False, last_error=err)
        return {"ok": False, "message": err}


def describe(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return f"HTTP {code}" + {401: " (token not accepted)", 403: " (no permission)", 404: " (not found)"}.get(code, "")
    if isinstance(exc, httpx.HTTPError):
        return "Cannot reach the service"
    return str(exc)


def describe_for_agents():
    items = [a for a in load() if a.get("enabled", True)]
    if not items:
        return "No apps are connected yet."
    return "Connected apps: " + "; ".join(
        f"{a['name']} (type {a['type']}; read: {', '.join(CATALOG[a['type']]['reads']) or '-'}; "
        f"send: {', '.join(CATALOG[a['type']]['sends']) or '-'})" for a in items)

