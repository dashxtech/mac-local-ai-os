"""OAuth sign-in for remote MCP servers (MCP authorization spec).

Flow for "Sign in with ..." in the App Catalog:

1. discover(): ask the MCP URL without a token. The 401 answer (or the
   /.well-known/oauth-protected-resource document) names the authorization
   server; its metadata gives the authorize, token and registration URLs.
2. Register this app as a client (Dynamic Client Registration, RFC 7591),
   unless the user pasted their own client ID / secret (Google, Asana).
3. Open the authorize URL in the browser with PKCE (S256) and a random
   state. The provider sends the browser back to /api/v1/app-catalog/oauth/
   callback on this Mac, which swaps the code for tokens.
4. Tokens live in the vault as "mcp-<id>-oauth" (JSON); access tokens are
   refreshed with the refresh token shortly before they expire.

Nothing secret is written to data files; pending sign-ins are kept in memory
for 15 minutes only.
"""
import base64
import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlparse

import httpx

from app.core.config import PORT

CALLBACK_PATH = "/api/v1/app-catalog/oauth/callback"
CLIENT_NAME = "Mac Local AI OS"
PENDING_TTL = 15 * 60
transport = None          # tests inject an httpx.MockTransport
_pending = {}
_lock = threading.Lock()


class OAuthError(Exception):
    pass


def redirect_uri():
    return f"http://localhost:{PORT}{CALLBACK_PATH}"


def token_name(sid):
    return f"mcp-{sid}-oauth"


def client_name(group):
    return f"mcp-oauthclient-{group}"


def _client(timeout=20):
    return httpx.AsyncClient(timeout=timeout, follow_redirects=True, transport=transport,
                             headers={"User-Agent": "mac-local-ai-os"})


def _vault():
    from app.services import vault
    return vault


def _save_secret(name, data, description):
    vault = _vault()
    raw = json.dumps(data)
    vault.put_secret(name, raw)
    meta = vault.load_meta()
    entry = meta.get(name, {"created_at": vault.now()})
    entry.update(masked="••••••", updated_at=vault.now(), description=description)
    meta[name] = entry
    vault.save_meta(meta)


def _load_secret(name):
    try:
        raw = _vault().get_secret(name)
        return json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return None
    except Exception:   # noqa: BLE001 - a broken keychain read means "not signed in"
        return None


def forget(sid):
    vault = _vault()
    name = token_name(sid)
    try:
        vault.delete_secret(name)
    except Exception:   # noqa: BLE001
        pass
    meta = vault.load_meta()
    if meta.pop(name, None) is not None:
        vault.save_meta(meta)


def save_client(group, client_id, client_secret):
    _save_secret(client_name(group), {"client_id": client_id.strip(), "client_secret": (client_secret or "").strip()},
                 f"OAuth client for {group} apps")


def saved_client(group):
    return _load_secret(client_name(group)) if group else None


# ---- discovery ------------------------------------------------------------------------

def _origin(url):
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc}"


def _wk(base, name):
    """RFC 8414 / 9728 well-known URLs: path-aware first, then the root."""
    u = urlparse(base)
    path = u.path.rstrip("/")
    out = []
    if path:
        out.append(f"{u.scheme}://{u.netloc}/.well-known/{name}{path}")
    out.append(f"{u.scheme}://{u.netloc}/.well-known/{name}")
    return out


async def _get_json(client, url):
    try:
        r = await client.get(url, headers={"Accept": "application/json"})
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    try:
        data = r.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


async def discover(mcp_url):
    """Returns the authorization-server metadata plus the resource scopes."""
    async with _client() as client:
        prm_url = None
        try:
            r = await client.post(mcp_url, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "mac-local-ai-os", "version": "1.0"}}},
                headers={"Accept": "application/json, text/event-stream"})
            m = re.search(r'resource_metadata="([^"]+)"', r.headers.get("www-authenticate", ""))
            if m:
                prm_url = m.group(1)
        except httpx.HTTPError as exc:
            raise OAuthError(f"Could not reach {urlparse(mcp_url).hostname} ({type(exc).__name__})")
        prm = None
        for url in ([prm_url] if prm_url else []) + _wk(mcp_url, "oauth-protected-resource"):
            prm = await _get_json(client, url)
            if prm:
                break
        servers = (prm or {}).get("authorization_servers") or [_origin(mcp_url)]
        issuer = str(servers[0])
        meta = None
        for url in _wk(issuer, "oauth-authorization-server") + _wk(issuer, "openid-configuration"):
            meta = await _get_json(client, url)
            if meta and meta.get("authorization_endpoint") and meta.get("token_endpoint"):
                break
            meta = None
        if not meta:
            raise OAuthError("This server does not offer a standard sign-in. Use a token instead.")
        for key in ("authorization_endpoint", "token_endpoint"):
            if urlparse(meta[key]).scheme != "https":
                raise OAuthError("The sign-in server must use https")
        return {"authorization_endpoint": meta["authorization_endpoint"], "token_endpoint": meta["token_endpoint"],
                "registration_endpoint": meta.get("registration_endpoint"),
                "scopes": (prm or {}).get("scopes_supported") or [],
                "resource": (prm or {}).get("resource") or mcp_url}


async def register(registration_endpoint):
    if not registration_endpoint:
        raise OAuthError("This app needs your own OAuth client ID. Paste it in the form.")
    body = {"client_name": CLIENT_NAME, "redirect_uris": [redirect_uri()],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none", "client_uri": "https://dashxtech.com"}
    async with _client() as client:
        try:
            r = await client.post(registration_endpoint, json=body)
        except httpx.HTTPError as exc:
            raise OAuthError(f"Could not register with the sign-in server ({type(exc).__name__})")
    if r.status_code not in (200, 201):
        raise OAuthError(f"The sign-in server refused this app (HTTP {r.status_code}). Use a token instead.")
    data = r.json()
    if not data.get("client_id"):
        raise OAuthError("The sign-in server sent no client ID")
    return {"client_id": data["client_id"], "client_secret": data.get("client_secret") or ""}


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _sweep():
    cutoff = time.time() - PENDING_TTL
    for k in [k for k, v in _pending.items() if v["at"] < cutoff]:
        _pending.pop(k, None)


async def start(server, method, client=None):
    """Prepare a sign-in for a stored MCP server; returns the URL to open."""
    info = await discover(server["url"])
    if client is None:
        client = await register(info["registration_endpoint"])
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)
    scopes = method.get("scopes") or info["scopes"]
    params = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect_uri(),
              "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
              "resource": info["resource"]}
    if scopes:
        params["scope"] = " ".join(scopes)
    params.update({k: str(v) for k, v in (method.get("auth_params") or {}).items()})
    with _lock:
        _sweep()
        _pending[state] = {"at": time.time(), "sid": server["id"], "verifier": verifier, "client": client,
                           "token_endpoint": info["token_endpoint"], "resource": info["resource"]}
    sep = "&" if "?" in info["authorization_endpoint"] else "?"
    return info["authorization_endpoint"] + sep + urlencode(params)


def _store_tokens(sid, data, pending):
    if not data.get("access_token"):
        raise OAuthError("The sign-in server sent no access token")
    expires = data.get("expires_in")
    tok = {"access_token": data["access_token"], "refresh_token": data.get("refresh_token") or pending.get("refresh_token"),
           "expires_at": time.time() + float(expires) if expires else None,
           "token_endpoint": pending["token_endpoint"], "resource": pending.get("resource"),
           "client_id": pending["client"]["client_id"], "client_secret": pending["client"].get("client_secret") or ""}
    _save_secret(token_name(sid), tok, f"MCP sign-in: {sid}")
    return tok


async def _token_request(endpoint, form, client_secret):
    if client_secret:
        form["client_secret"] = client_secret
    async with _client() as client:
        try:
            r = await client.post(endpoint, data=form, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise OAuthError(f"Could not reach the sign-in server ({type(exc).__name__})")
    try:
        data = r.json()
    except ValueError:
        data = dict(x.split("=", 1) for x in r.text.split("&") if "=" in x)
    if r.status_code >= 400 or "error" in data:
        raise OAuthError(f"Sign-in failed: {data.get('error_description') or data.get('error') or r.status_code}")
    return data


async def finish(state, code):
    """Callback: swap the code for tokens. Returns the server id."""
    with _lock:
        _sweep()
        pending = _pending.pop(state or "", None)
    if not pending:
        raise OAuthError("This sign-in link expired or was already used. Start again from Marketplace > Apps.")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
            "client_id": pending["client"]["client_id"], "code_verifier": pending["verifier"],
            "resource": pending["resource"]}
    data = await _token_request(pending["token_endpoint"], form, pending["client"].get("client_secret"))
    _store_tokens(pending["sid"], data, pending)
    return pending["sid"]


async def refresh(sid, tok):
    if not tok.get("refresh_token"):
        raise OAuthError("The sign-in expired. Open Marketplace > Apps and sign in again.")
    form = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": tok["client_id"]}
    if tok.get("resource"):
        form["resource"] = tok["resource"]
    data = await _token_request(tok["token_endpoint"], form, tok.get("client_secret"))
    pending = {"token_endpoint": tok["token_endpoint"], "resource": tok.get("resource"),
               "client": {"client_id": tok["client_id"], "client_secret": tok.get("client_secret")},
               "refresh_token": tok["refresh_token"]}
    return _store_tokens(sid, data, pending)


async def access_token(sid, force_refresh=False):
    """A valid access token for this server, or None when not signed in."""
    tok = _load_secret(token_name(sid))
    if not tok:
        return None
    exp = tok.get("expires_at")
    if force_refresh or (exp and exp - time.time() < 60):
        tok = await refresh(sid, tok)
    return tok["access_token"]


def signed_in(sid):
    return bool(_load_secret(token_name(sid)))


def drop(state):
    with _lock:
        _pending.pop(state or "", None)
