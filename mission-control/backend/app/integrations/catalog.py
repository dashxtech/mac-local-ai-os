"""App Catalog: one-click install of popular apps through their official MCP servers.

The list lives in app_catalog.json next to this file (add apps there; no code
needed). Each app has one or more install methods:

* auth "none"         - nothing to fill in (public server or a local program).
* auth "token"        - an API key / token: sent as a Bearer header to a remote
                        server, or put into one environment variable of a local
                        program. Saved in the vault (Keychain) as "mcp-<id>".
* auth "oauth"        - "Sign in with ...": OAuth with automatic client
                        registration (see mcp_oauth.py).
* auth "oauth_client" - OAuth with the user's own client ID / secret (Google,
                        Asana do not allow automatic registration).
* transport "builtin" - handled by a built-in integration (app/integrations/apps.py: Slack webhook,
  GitHub/Notion/Shopify read-only tokens, IMAP inbox, webhooks), connected with its own form.

Installing creates a normal MCP server entry (Connections > MCP servers), so
agents reach it through mcp_list / mcp_call; every call waits for the user's
OK unless the user lets read-only tools run without asking.
"""
import json
import re
import shutil
from functools import lru_cache
from pathlib import Path

from app.integrations import mcp

FILE = Path(__file__).with_name("app_catalog.json")
AUTHS = {"none", "token", "oauth", "oauth_client"}
INPUT_KINDS = {"folder", "url", "text", "env"}
PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
REQUIREMENTS = {
    "node": ("npx", "Node.js (npx) is needed. The installer adds it; or install Node.js from nodejs.org."),
    "uv": ("uvx", "uv (uvx) is needed. The installer adds it; or run: curl -LsSf https://astral.sh/uv/install.sh | sh"),
}


class CatalogError(Exception):
    pass


def _check_app(app, categories):
    for key in ("id", "name", "category", "summary", "methods"):
        if not app.get(key):
            raise CatalogError(f"{app.get('id', '?')}: missing {key}")
    if not mcp.ID_RE.fullmatch(app["id"]):
        raise CatalogError(f"{app['id']}: bad id")
    if app["category"] not in categories:
        raise CatalogError(f"{app['id']}: unknown category {app['category']}")
    seen = set()
    for m in app["methods"]:
        if m.get("id") in seen or not m.get("id") or not m.get("label"):
            raise CatalogError(f"{app['id']}: each method needs a unique id and a label")
        seen.add(m["id"])
        if m.get("transport") == "builtin":
            from app.integrations.apps import CATALOG as BUILTIN
            if m.get("builtin") not in BUILTIN:
                raise CatalogError(f"{app['id']}/{m['id']}: unknown built-in integration {m.get('builtin')}")
            continue
        if m.get("auth") not in AUTHS:
            raise CatalogError(f"{app['id']}/{m['id']}: unknown auth {m.get('auth')}")
        if m.get("transport") == "http":
            if not m.get("url"):
                raise CatalogError(f"{app['id']}/{m['id']}: url missing")
        elif m.get("transport") == "stdio":
            if m.get("command") not in ("npx", "uvx"):
                raise CatalogError(f"{app['id']}/{m['id']}: only npx / uvx programs are allowed")
            if m.get("auth") == "token" and not mcp.ENV_RE.fullmatch(m.get("secret_env") or ""):
                raise CatalogError(f"{app['id']}/{m['id']}: secret_env missing")
            if m.get("auth") in ("oauth", "oauth_client"):
                raise CatalogError(f"{app['id']}/{m['id']}: sign-in needs a remote (http) server")
        else:
            raise CatalogError(f"{app['id']}/{m['id']}: transport must be http, stdio or builtin")
        keys = {i["key"] for i in m.get("inputs") or []}
        for i in m.get("inputs") or []:
            if i.get("kind") not in INPUT_KINDS:
                raise CatalogError(f"{app['id']}/{m['id']}: input kind {i.get('kind')}")
            if i["kind"] == "env" and not mcp.ENV_RE.fullmatch(i["key"]):
                raise CatalogError(f"{app['id']}/{m['id']}: env input must look like MY_SETTING")
        used = set(PLACEHOLDER.findall(" ".join([m.get("url") or ""] + list(m.get("args") or []))))
        if used - keys:
            raise CatalogError(f"{app['id']}/{m['id']}: no input for {sorted(used - keys)}")
        for r in m.get("requires") or []:
            if r not in REQUIREMENTS:
                raise CatalogError(f"{app['id']}/{m['id']}: unknown requirement {r}")


@lru_cache(maxsize=1)
def load():
    data = json.loads(FILE.read_text())
    cats = data["categories"]
    ids = set()
    for app in data["apps"]:
        _check_app(app, cats)
        if app["id"] in ids:
            raise CatalogError(f"duplicate app id {app['id']}")
        ids.add(app["id"])
    return data


def get(app_id):
    app = next((a for a in load()["apps"] if a["id"] == app_id), None)
    if app is None:
        raise CatalogError("No such app in the catalog")
    return app


def method_of(app, method_id):
    m = next((m for m in app["methods"] if m["id"] == method_id), None)
    if m is None:
        raise CatalogError(f"{app['name']} has no install option '{method_id}'")
    return m


def missing_requirements(method):
    from app.providers.cli import search_path
    path = search_path()
    return [REQUIREMENTS[r][1] for r in method.get("requires") or [] if not shutil.which(REQUIREMENTS[r][0], path=path)]


# ---- turning a catalog entry into an MCP server ----------------------------------------

def _input_value(spec, raw):
    value = str(raw or "").strip()
    if not value:
        raise CatalogError(f"Fill in: {spec['label']}")
    if len(value) > 500 or "\n" in value or "\x00" in value:
        raise CatalogError(f"{spec['label']} is not valid")
    if spec["kind"] == "folder":
        p = Path(value).expanduser()
        if not p.is_absolute():
            raise CatalogError(f"{spec['label']}: use a full path such as ~/Documents/Notes")
        if not p.is_dir():
            raise CatalogError(f"{spec['label']}: folder {value} does not exist")
        return str(p.resolve())
    if spec["kind"] == "url":
        from urllib.parse import urlparse
        u = urlparse(value)
        if u.scheme not in ("https", "http") or not u.hostname:
            raise CatalogError(f"{spec['label']}: enter a full address starting with https://")
    return value


def build(app, method, inputs):
    """The MCP server definition (validated by mcp.check) for this method."""
    inputs = inputs or {}
    values, env = {}, dict(method.get("env") or {})
    for spec in method.get("inputs") or []:
        v = _input_value(spec, inputs.get(spec["key"]))
        if spec["kind"] == "env":
            env[spec["key"]] = v
        else:
            values[spec["key"]] = v

    def fill(text):
        return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)

    body = {"name": app["name"], "transport": method["transport"]}
    if method["transport"] == "http":
        body.update(url=fill(method["url"]), header=method.get("header") or "Authorization")
    else:
        body.update(command=method["command"], args=[fill(a) for a in method.get("args") or []], env=env,
                    secret_env=method.get("secret_env") if method["auth"] == "token" else None)
    try:
        server = mcp.check(body)
    except mcp.McpError as exc:
        raise CatalogError(str(exc))
    server.update(catalog_id=app["id"], catalog_method=method["id"],
                  auth="oauth" if method["auth"] in ("oauth", "oauth_client") else method["auth"])
    return server


def installed():
    """{app id: [servers installed from it]}"""
    out = {}
    for s in mcp.load():
        if s.get("catalog_id"):
            out.setdefault(s["catalog_id"], []).append(s)
    return out
