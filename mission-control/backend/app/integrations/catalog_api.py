"""/api/v1/app-catalog - browse the App Catalog, install, sign in and remove apps."""
import html

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from app.integrations import catalog, mcp, mcp_api, mcp_oauth
from app.services import audit_log, vault
from app.services.model_operations import authorize

router = APIRouter(prefix="/api/v1/app-catalog", tags=["app-catalog"], dependencies=[Depends(authorize)])
# The browser comes back here from the provider's sign-in page, without our session
# header; the one-time state value is what proves the request belongs to a sign-in we started.
callback_router = APIRouter(prefix="/api/v1/app-catalog", tags=["app-catalog"])


class InstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = Field(min_length=1, max_length=40)
    inputs: dict[str, str] = Field(default_factory=dict)
    secret: str | None = Field(default=None, max_length=8000)
    client_id: str | None = Field(default=None, max_length=500)
    client_secret: str | None = Field(default=None, max_length=500)
    access: str = Field(default="ask", pattern="^(ask|read_only)$")


def _server_view(s):
    view = mcp_api.view(s)
    if s.get("auth") == "oauth":
        view["signed_in"] = mcp_oauth.signed_in(s["id"])
    return {k: view.get(k) for k in ("id", "name", "enabled", "transport", "catalog_method", "auth", "last_ok",
                                    "last_error", "last_check", "calls", "trusted", "trust_read_only",
                                    "has_secret", "signed_in")} | {"tools": len(s.get("tools") or [])}


def _method_view(m):
    out = {k: m.get(k) for k in ("id", "label", "transport", "auth", "secret_label", "secret_hint", "secret_url",
                                 "client_help", "client_url", "client_group", "note", "builtin")}
    out["inputs"] = m.get("inputs") or []
    out["where"] = ("this Mac" if m.get("transport") == "stdio" or "127.0.0.1" in (m.get("url") or "")
                    else "cloud" if m.get("transport") == "http" else "built in")
    if m.get("transport") == "stdio":
        out["program"] = " ".join([m["command"], *m.get("args", [])])
    out["missing"] = catalog.missing_requirements(m)
    if m.get("client_group"):
        out["has_client"] = bool(mcp_oauth.saved_client(m["client_group"]))
    return out


def _builtin_connected(app, connected):
    """Built-in App Integrations (Slack webhook, GitHub token...) connected for this app."""
    types = {m.get("builtin") for m in app["methods"] if m.get("transport") == "builtin"}
    return [{"id": c["id"], "name": c["name"], "type": c["type"], "enabled": c.get("enabled", True),
             "last_ok": c.get("last_ok"), "last_error": c.get("last_error")} for c in connected if c.get("type") in types]


@router.get("")
async def list_apps():
    from app.integrations import apps as builtin_apps
    data = catalog.load()
    inst = catalog.installed()
    connected = builtin_apps.load()
    apps = [{**{k: a.get(k) for k in ("id", "name", "vendor", "category", "summary", "homepage", "docs", "color")},
             "methods": [_method_view(m) for m in a["methods"]],
             "installed": [_server_view(s) for s in inst.get(a["id"], [])],
             "connected": _builtin_connected(a, connected)} for a in data["apps"]]
    return {"categories": data["categories"], "apps": apps, "redirect_uri": mcp_oauth.redirect_uri(),
            "updated": data.get("updated")}


async def _begin_sign_in(server, method, body=None):
    client = None
    if method["auth"] == "oauth_client":
        group = method.get("client_group") or server["catalog_id"]
        if body and (body.client_id or "").strip():
            mcp_oauth.save_client(group, body.client_id, body.client_secret)
        client = mcp_oauth.saved_client(group)
        if not client:
            raise catalog.CatalogError("Paste the OAuth client ID (and secret) first")
    try:
        return await mcp_oauth.start(server, method, client)
    except mcp_oauth.OAuthError as exc:
        raise catalog.CatalogError(str(exc))


@router.post("/{app_id}/install", status_code=201)
async def install(app_id: str, body: InstallBody):
    try:
        app = catalog.get(app_id)
        method = catalog.method_of(app, body.method)
        if method.get("transport") == "builtin":
            raise catalog.CatalogError("This app is connected with its built-in form, not installed as an MCP server")
        missing = catalog.missing_requirements(method)
        if missing:
            raise catalog.CatalogError(missing[0])
        if method["auth"] == "token" and not (body.secret or "").strip():
            raise catalog.CatalogError(f"Paste the {method.get('secret_label') or 'token'} first")
        server = catalog.build(app, method, body.inputs)
    except catalog.CatalogError as exc:
        raise HTTPException(422, str(exc))
    server["trust_read_only"] = body.access == "read_only"
    item = mcp.add(server)
    try:
        if method["auth"] == "token":
            mcp_api.store_secret(item["id"], body.secret)
        authorize_url = None
        if server["auth"] == "oauth":
            authorize_url = await _begin_sign_in(item, method, body)
    except (catalog.CatalogError, HTTPException) as exc:
        _forget(item["id"])
        raise HTTPException(422, str(exc.detail if isinstance(exc, HTTPException) else exc))
    audit_log.record("app_catalog.install", {"app": app_id, "method": method["id"], "server": item["id"]})
    if authorize_url:
        return {"server": _server_view(mcp.get(item["id"])), "authorize_url": authorize_url}
    test = await mcp.refresh(mcp.get(item["id"]))
    return {"server": _server_view(mcp.get(item["id"])), "test": test}


def _owned(sid):
    s = mcp.get(sid)
    if s is None or not s.get("catalog_id"):
        raise HTTPException(404, "Installed app not found")
    return s


@router.post("/installed/{sid}/sign-in")
async def sign_in_again(sid: str):
    s = _owned(sid)
    try:
        method = catalog.method_of(catalog.get(s["catalog_id"]), s.get("catalog_method") or "")
        if s.get("auth") != "oauth":
            raise catalog.CatalogError("This app does not use sign-in")
        return {"authorize_url": await _begin_sign_in(s, method)}
    except catalog.CatalogError as exc:
        raise HTTPException(422, str(exc))


class AccessBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access: str | None = Field(default=None, pattern="^(ask|read_only)$")
    enabled: bool | None = None


@router.put("/installed/{sid}")
async def change(sid: str, body: AccessBody):
    s = _owned(sid)
    fields = {}
    if body.enabled is not None:
        fields["enabled"] = body.enabled
    if body.access is not None:
        fields["trust_read_only"] = body.access == "read_only"
        ro = {t["name"] for t in s.get("tools") or [] if t.get("read_only")}
        fields["trusted"] = sorted(set(s.get("trusted") or []) | ro) if body.access == "read_only" \
            else sorted(set(s.get("trusted") or []) - ro)
    s = mcp.update(sid, **fields) if fields else s
    audit_log.record("app_catalog.change", {"server": sid, **{k: v for k, v in fields.items() if k != "trusted"}})
    return _server_view(s)


@router.post("/installed/{sid}/test")
async def test(sid: str):
    out = await mcp.refresh(_owned(sid))
    return {**out, "server": _server_view(mcp.get(sid))}


def _forget(sid):
    mcp.remove(sid)
    name = mcp.secret_name(sid)
    try:
        vault.delete_secret(name)
    except Exception:   # noqa: BLE001
        pass
    meta = vault.load_meta()
    if meta.pop(name, None) is not None:
        vault.save_meta(meta)
    mcp_oauth.forget(sid)


@router.delete("/installed/{sid}")
async def uninstall(sid: str):
    s = _owned(sid)
    _forget(sid)
    audit_log.record("app_catalog.remove", {"app": s["catalog_id"], "server": sid})
    return {"ok": True}


PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Mac Local AI OS</title>
<style>body{{font:16px -apple-system,system-ui,sans-serif;background:#0b1020;color:#e2e8f0;display:grid;place-items:center;height:100vh;margin:0}}
div{{max-width:460px;text-align:center;padding:32px;border:1px solid #334155;border-radius:16px;background:#111827}}
h1{{font-size:20px;color:{color}}}p{{color:#94a3b8}}</style></head><body><div><h1>{title}</h1><p>{text}</p></div>
<script>try{{window.opener&&window.opener.postMessage({{type:'laios-oauth',ok:{ok}}},'*')}}catch(e){{}}{close}</script></body></html>"""


def _page(ok, title, text):
    return HTMLResponse(PAGE.format(color="#4ade80" if ok else "#f87171", title=html.escape(title),
                                    text=html.escape(text), ok="true" if ok else "false",
                                    close="setTimeout(function(){window.close()},1500)" if ok else ""),
                        status_code=200 if ok else 400)


@callback_router.get("/oauth/callback")
async def oauth_callback(request: Request, state: str = "", code: str = "", error: str = "",
                         error_description: str = ""):
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Finish the sign-in in a browser on this Mac")
    if error:
        mcp_oauth.drop(state)
        return _page(False, "Sign-in cancelled", error_description or error)
    try:
        sid = await mcp_oauth.finish(state, code)
    except mcp_oauth.OAuthError as exc:
        return _page(False, "Sign-in failed", str(exc))
    s = mcp.get(sid)
    if s:
        await mcp.refresh(s)
    audit_log.record("app_catalog.sign_in", {"server": sid})
    return _page(True, "Connected", f"{s['name'] if s else 'The app'} is connected to Mac Local AI OS. You can close this tab.")
