"""Real data sources for agents: CVE lookup (vendor advisories + NVD) and web search
(SearXNG when configured, DuckDuckGo otherwise).

Agents must not answer vulnerability questions from model memory: these tools
return verifiable records with source URLs that the agent has to cite.
"""
import json
import os
import re
from html import unescape
from urllib.parse import quote, quote_plus, unquote, urlparse, parse_qs

import httpx

UA = {"User-Agent": "LocalAIOS-agent/1.0 (+https://github.com/)"}
TRANSPORT = None  # tests inject a mock transport

NVD_URL = "https://services.nvd.nist.gov/rest/json/cves/2.0"
PAN_URL = "https://security.paloaltonetworks.com/json/"

# product keyword -> (CPE prefix, vendor advisory source)
CPE = {
    "pan-os": ("cpe:2.3:o:paloaltonetworks:pan-os", "paloalto"),
    "panos": ("cpe:2.3:o:paloaltonetworks:pan-os", "paloalto"),
    "globalprotect": ("cpe:2.3:a:paloaltonetworks:globalprotect", "paloalto"),
    "fortios": ("cpe:2.3:o:fortinet:fortios", None),
    "fortigate": ("cpe:2.3:o:fortinet:fortios", None),
    "junos": ("cpe:2.3:o:juniper:junos", None),
    "ios xe": ("cpe:2.3:o:cisco:ios_xe", None),
    "ios-xe": ("cpe:2.3:o:cisco:ios_xe", None),
    "nx-os": ("cpe:2.3:o:cisco:nx-os", None),
    "asa": ("cpe:2.3:a:cisco:adaptive_security_appliance_software", None),
    "esxi": ("cpe:2.3:o:vmware:esxi", None),
    "vcenter": ("cpe:2.3:a:vmware:vcenter_server", None),
    "openssh": ("cpe:2.3:a:openbsd:openssh", None),
    "openssl": ("cpe:2.3:a:openssl:openssl", None),
    "proxmox": ("cpe:2.3:a:proxmox:virtual_environment", None),
    "nginx": ("cpe:2.3:a:f5:nginx", None),
    "apache http server": ("cpe:2.3:a:apache:http_server", None),
}
PAN_PRODUCTS = {"pan-os": "PAN-OS", "panos": "PAN-OS", "globalprotect": "GlobalProtect App"}


class IntelError(Exception):
    pass


def client(timeout=25):
    kw = {"timeout": timeout, "headers": UA, "follow_redirects": True}
    if TRANSPORT is not None:
        kw["transport"] = TRANSPORT
    return httpx.AsyncClient(**kw)


# ---- versions --------------------------------------------------------------------

def vkey(v):
    """'11.2.16-h1' -> comparable tuple; hotfix -hN sorts after the base release."""
    v = str(v or "").strip().lower()
    m = re.match(r"^([0-9]+(?:\.[0-9]+)*)(?:[-_:]?h(\d+))?", v)
    if not m:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    nums = nums + (0,) * (4 - len(nums))
    return nums + (int(m.group(2)) if m.group(2) else 0,)


def in_range(version, match):
    """NVD cpeMatch entry -> True/False/None (unknown) for this version."""
    v = vkey(version)
    if v is None:
        return None
    crit = match.get("criteria", "")
    parts = crit.split(":")
    cpe_ver = parts[5] if len(parts) > 5 else "*"
    update = parts[6] if len(parts) > 6 else "*"
    bounds = [(k, match.get(k)) for k in ("versionStartIncluding", "versionStartExcluding",
                                          "versionEndIncluding", "versionEndExcluding") if match.get(k)]
    if cpe_ver not in ("*", "-") and not bounds:
        full = cpe_ver + (f"-{update}" if update not in ("*", "-", "") else "")
        exact = vkey(full)
        if update in ("*", ""):
            return vkey(cpe_ver)[:4] == v[:4]
        return exact == v
    if not bounds:
        return None
    for k, b in bounds:
        bk = vkey(b)
        if bk is None:
            return None
        if k == "versionStartIncluding" and v < bk or k == "versionStartExcluding" and v <= bk:
            return False
        if k == "versionEndIncluding" and v > bk or k == "versionEndExcluding" and v >= bk:
            return False
    return True


# ---- sources -----------------------------------------------------------------------

def _score(metrics):
    for key in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2"):
        for m in metrics.get(key) or []:
            d = m.get("cvssData") or {}
            if d.get("baseScore") is not None:
                return d.get("baseScore"), d.get("baseSeverity") or m.get("baseSeverity")
    return None, None


async def nvd(product, version, cpe_prefix=None):
    params = {"resultsPerPage": "200"}
    if cpe_prefix and vkey(version):
        base = re.match(r"^[0-9.]+", version).group(0)
        params["virtualMatchString"] = f"{cpe_prefix}:{base}"
    else:
        params["keywordSearch"] = f"{product} {version}".strip()
    url = NVD_URL + "?" + "&".join(f"{k}={quote(v, safe=':*')}" for k, v in params.items())
    async with client(40) as c:
        r = await c.get(url)
    if r.status_code == 403 or r.status_code == 429:
        raise IntelError("NVD rate limit reached (5 requests / 30 s without an API key); try again shortly")
    if r.status_code != 200:
        raise IntelError(f"NVD returned HTTP {r.status_code}")
    out = []
    for item in r.json().get("vulnerabilities", []):
        cve = item.get("cve", {})
        score, sev = _score(cve.get("metrics") or {})
        desc = next((d["value"] for d in cve.get("descriptions", []) if d.get("lang") == "en"), "")
        verdicts = [in_range(version, m) for cfg in cve.get("configurations", []) for node in cfg.get("nodes", [])
                    for m in node.get("cpeMatch", []) if m.get("vulnerable") and
                    (not cpe_prefix or m.get("criteria", "").startswith(cpe_prefix))]
        affected = True if True in verdicts else (False if verdicts and all(v is False for v in verdicts) else None)
        out.append({"id": cve.get("id"), "score": score, "severity": sev, "published": (cve.get("published") or "")[:10],
                    "summary": desc[:300], "affected": affected, "source": "NVD",
                    "url": f"https://nvd.nist.gov/vuln/detail/{cve.get('id')}"})
    return url, out


def _find(obj, keys):
    """First value for any of keys in a nested JSON object."""
    if isinstance(obj, dict):
        for k in keys:
            if obj.get(k) not in (None, "", []):
                return obj[k]
        for v in obj.values():
            r = _find(v, keys)
            if r not in (None, "", []):
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, keys)
            if r not in (None, "", []):
                return r
    return None


async def paloalto(product_key, version):
    product = PAN_PRODUCTS[product_key]
    url = f"{PAN_URL}?product={quote_plus(product)}&version={quote_plus(product + ' ' + version)}"
    async with client() as c:
        r = await c.get(url)
    if r.status_code != 200:
        raise IntelError(f"Palo Alto advisories returned HTTP {r.status_code}")
    data = r.json()
    items = data if isinstance(data, list) else data.get("data") or data.get("advisories") or []
    out = []
    for a in items:
        cid = _find(a, ("cveId", "cve_id", "ID", "id"))
        if not cid:
            continue
        title = _find(a, ("title", "TITLE")) or ""
        score = _find(a, ("baseScore", "cvss_score", "score"))
        sev = _find(a, ("baseSeverity", "severity"))
        out.append({"id": str(cid), "score": score, "severity": sev, "summary": str(title)[:300],
                    "published": str(_find(a, ("datePublished", "published_date", "date")) or "")[:10],
                    "affected": True, "source": "Palo Alto Networks PSIRT (vendor, version-specific)",
                    "url": f"https://security.paloaltonetworks.com/{cid}"})
    return url, out


def product_key(product):
    p = product.lower().strip()
    for k in sorted(CPE, key=len, reverse=True):
        if k in p:
            return k
    return None


async def cve_lookup(product, version):
    key = product_key(product)
    cpe_prefix, vendor = CPE.get(key, (None, None)) if key else (None, None)
    results, sources, errors = {}, [], []
    if vendor == "paloalto":
        try:
            url, items = await paloalto(key, version)
            sources.append(url)
            for i in items:
                results[i["id"]] = i
        except (IntelError, httpx.HTTPError, ValueError) as exc:
            errors.append(f"Vendor advisories: {exc}")
    try:
        url, items = await nvd(product, version, cpe_prefix)
        sources.append(url)
        for i in items:
            if i["id"] in results:
                results[i["id"]]["source"] += " + NVD"
                results[i["id"]]["score"] = results[i["id"]]["score"] or i["score"]
                results[i["id"]]["severity"] = results[i["id"]]["severity"] or i["severity"]
            elif i["affected"] is not False:
                results[i["id"]] = i
    except (IntelError, httpx.HTTPError, ValueError) as exc:
        errors.append(f"NVD: {exc}")
    return {"product": product, "version": version, "cpe": cpe_prefix, "sources": sources, "errors": errors,
            "cves": sorted(results.values(), key=lambda x: -(float(x["score"]) if x.get("score") else 0))}


def format_cves(r, limit=25):
    """Compact, version-specific answer: what affects THIS version, what is unclear."""
    v = r["version"]
    lines = [f"CVE lookup for {r['product']} {v}"]
    if re.search(r"(^|[.\s])[xX*](\b|$)", v) or not re.search(r"\d+\.\d+", v):
        lines.append(f"WARNING: '{v}' is not an exact version. Call cve_lookup again with the exact "
                     "version (for example 11.2.16-h4) to know what really affects it.")
    lines.append("Sources queried: " + (", ".join(r["sources"]) or "none"))
    for e in r["errors"]:
        lines.append("ERROR " + e)
    hit = [c for c in r["cves"] if c["affected"] is True]
    unclear = [c for c in r["cves"] if c["affected"] is None]

    def row(c):
        return (f"- {c['id']} | CVSS {c.get('score') or '?'} {c.get('severity') or ''} | "
                f"{c.get('published') or ''} | {str(c['summary'])[:180]} | {c['source']} | {c['url']}")

    lines.append(f"\nAFFECT {v} ({len(hit)}):" if hit else f"\nNo CVE in these sources is listed as affecting {v}.")
    lines += [row(c) for c in hit[:limit]]
    if len(hit) > limit:
        lines.append(f"... {len(hit) - limit} more affecting CVEs (lower scores)")
    if unclear:
        lines.append(f"\nVersion range unclear, check the advisory ({len(unclear)}):")
        lines += [row(c) for c in unclear[:10]]
        if len(unclear) > 10:
            lines.append(f"... {len(unclear) - 10} more unclear")
    lines.append("\nCVEs already fixed in this version are not listed. Report only the CVEs above, say whether "
                 f"each one affects {v}, and cite the URLs. If a source failed, say so.")
    return "\n".join(lines)


# ---- web search ------------------------------------------------------------------------
#
# Provider order (data/search-settings.json, editable in Security > Web search):
#   auto        SearXNG when a URL is set, DuckDuckGo if SearXNG fails (default)
#   searxng     only SearXNG (queries never leave your network except via SearXNG)
#   duckduckgo  only DuckDuckGo HTML, straight from this Mac

PROVIDERS = ("auto", "searxng", "duckduckgo")


def _search_file():
    from app.core.config import DATA_DIR
    return DATA_DIR / "search-settings.json"


def open_webui_search():
    """SearXNG settings saved in Open WebUI (Admin > Settings > Web Search), or None."""
    import sqlite3
    from app.services.presets import OPEN_WEBUI_DBS
    db = next((p for p in OPEN_WEBUI_DBS if p and p.is_file()), None)
    if not db:
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        try:
            rows = dict(con.execute(
                "SELECT key, value FROM config WHERE key IN ("
                "'web.search.searxng_query_url', 'web.search.searxng_language', 'web.search.engine')").fetchall())
        finally:
            con.close()
        val = {k: json.loads(v) if isinstance(v, str) else v for k, v in rows.items()}
    except (sqlite3.Error, ValueError):
        return None
    query_url = str(val.get("web.search.searxng_query_url") or "").strip()
    if not query_url:
        return None
    try:
        url = normalize_searxng_url(query_url.split("?")[0])
    except IntelError:
        return None
    lang = str(val.get("web.search.searxng_language") or "")
    if lang and not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z]{2})?|all", lang):
        lang = ""
    return {"searxng_url": url, "language": lang, "engine": str(val.get("web.search.engine") or ""),
            "db": str(db)}


def search_settings():
    try:
        s = json.loads(_search_file().read_text())
        s["source"] = "saved"
    except (OSError, ValueError):
        # Nothing saved yet: reuse the SearXNG that Open WebUI already uses.
        ow = open_webui_search()
        s = {"provider": "auto", "searxng_url": ow["searxng_url"], "language": ow["language"],
             "source": "open-webui"} if ow else {"source": "default"}
    provider = s.get("provider") if s.get("provider") in PROVIDERS else "auto"
    return {"provider": provider, "searxng_url": str(s.get("searxng_url") or ""),
            "language": str(s.get("language") or ""), "source": s["source"],
            "backup_api": s.get("backup_api") if s.get("backup_api") in API_KEYS else "none",
            "safesearch": int(s.get("safesearch", 1)) if str(s.get("safesearch", 1)).isdigit() else 1}


def normalize_searxng_url(url):
    url = str(url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise IntelError("SearXNG address must look like http://host:8888")
    if p.query or p.fragment:
        raise IntelError("SearXNG address must not contain ? or #")
    path = p.path
    if path.endswith("/search"):
        path = path[: -len("/search")]
    return f"{p.scheme}://{p.netloc}{path}"


def save_search_settings(data):
    cur = search_settings()
    provider = data.get("provider", cur["provider"])
    if provider not in PROVIDERS:
        raise IntelError("Unknown search provider")
    url = normalize_searxng_url(data.get("searxng_url", cur["searxng_url"]))
    if provider == "searxng" and not url:
        raise IntelError("Enter the SearXNG address first")
    lang = str(data.get("language", cur["language"]) or "").strip()
    if lang and not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z]{2})?|all", lang):
        raise IntelError("Language must be a code such as en, pl or en-US")
    safe = int(data.get("safesearch", cur["safesearch"]))
    if safe not in (0, 1, 2):
        raise IntelError("Safe search must be 0, 1 or 2")
    backup = data.get("backup_api", cur.get("backup_api", "none")) or "none"
    if backup != "none" and backup not in API_KEYS:
        raise IntelError("Unknown backup search API")
    out = {"provider": provider, "searxng_url": url, "language": lang, "safesearch": safe, "backup_api": backup}
    f = _search_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(out, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, f)
    return out


async def searxng_search(base_url, query, limit=8, language="", safesearch=1):
    """SearXNG JSON API. Needs `formats: [html, json]` under `search:` in settings.yml."""
    params = {"q": query, "format": "json", "safesearch": str(safesearch)}
    if language:
        params["language"] = language
    async with client(20) as c:
        try:
            r = await c.get(base_url + "/search", params=params, headers={"Accept": "application/json"})
        except httpx.HTTPError as exc:
            raise IntelError(f"SearXNG at {base_url} is not reachable ({type(exc).__name__})")
    if r.status_code == 403:
        raise IntelError("SearXNG refused JSON output: add 'json' to search.formats in its settings.yml")
    if r.status_code == 429:
        raise IntelError("SearXNG rate limiter blocked the request: disable limiter for this client")
    if r.status_code != 200:
        raise IntelError(f"SearXNG returned HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError:
        raise IntelError("SearXNG did not return JSON: add 'json' to search.formats in its settings.yml")
    out = []
    for item in data.get("results") or []:
        url = str(item.get("url") or "")
        if not url.startswith("http"):
            continue
        engines = item.get("engines") or ([item["engine"]] if item.get("engine") else [])
        out.append({"title": unescape(str(item.get("title") or url)).strip()[:200], "url": url,
                    "snippet": unescape(re.sub(r"<[^>]+>", "", str(item.get("content") or ""))).strip()[:300],
                    "engines": [str(e) for e in engines][:4]})
        if len(out) >= limit:
            break
    if not out and data.get("unresponsive_engines"):
        bad = ", ".join(str(e[0]) for e in data["unresponsive_engines"][:4] if e)
        raise IntelError(f"SearXNG engines did not answer: {bad}")
    return out


async def duckduckgo_search(query, limit=8):
    """DuckDuckGo HTML results (no API key needed)."""
    async with client(20) as c:
        r = await c.post("https://html.duckduckgo.com/html/", data={"q": query})
    if r.status_code in (202, 403, 429):   # its "are you a robot" page
        raise IntelError("DuckDuckGo is limiting searches from this network right now. Try again in a few minutes, "
                         "or add a backup search API in Security > Web search")
    if r.status_code != 200:
        raise IntelError(f"DuckDuckGo returned HTTP {r.status_code}")
    html = r.text
    out = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)', html, re.S):
        href, title, rest = m.groups()
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(unescape(href)).query).get("uddg", [href])[0])
        snip = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', rest, re.S)
        clean = lambda s: unescape(re.sub(r"<[^>]+>", "", s or "")).strip()  # noqa: E731
        if href.startswith("http") and "duckduckgo.com/y.js" not in href:
            out.append({"title": clean(title), "url": href, "snippet": clean(snip.group(1) if snip else "")[:300]})
        if len(out) >= limit:
            break
    return out


# ---- search APIs with a key (optional backup for SearXNG) --------------------------
# SearXNG's engines (Google, Yandex...) sometimes block or return nothing; a search
# API with your own key is a reliable backup. Keys live in the Keychain only.

API_KEYS = {"brave": "search-brave", "tavily": "search-tavily"}
API_NAMES = {"brave": "Brave Search API", "tavily": "Tavily"}
KEY = None   # tests: callable(api) -> key or None


# The same key may already be there: saved when the app was installed in Marketplace > Apps.
APP_KEY_ENV = {"brave": "BRAVE_API_KEY", "tavily": "TAVILY_API_KEY"}


def app_key(api):
    """The key of the Brave Search / Tavily app installed (and on) in Marketplace, or None."""
    from app.integrations import mcp
    for server in mcp.load():
        if server.get("enabled", True) and server.get("secret_env") == APP_KEY_ENV[api]:
            key = mcp.secret_for(server)
            if key:
                return key
    return None


def key_source(api):
    """"saved" (its own key), "app" (the Marketplace app's key) or None."""
    if KEY is not None:
        return "saved" if KEY(api) else None
    from app.services import vault
    try:
        if vault.get_secret(API_KEYS[api]):
            return "saved"
    except Exception:  # noqa: BLE001 - no Keychain entry
        pass
    return "app" if app_key(api) else None


def api_key(api):
    if KEY is not None:
        return KEY(api)
    from app.services import vault
    try:
        key = vault.get_secret(API_KEYS[api])
    except Exception:  # noqa: BLE001 - no Keychain entry
        key = None
    return key or app_key(api)


async def brave_search(query, limit=8, key=None):
    key = key or api_key("brave")
    if not key:
        raise IntelError("No Brave Search API key saved")
    async with client(15) as c:
        r = await c.get("https://api.search.brave.com/res/v1/web/search",
                        params={"q": query, "count": min(limit, 20)},
                        headers={"X-Subscription-Token": key, "Accept": "application/json"})
    if r.status_code in (401, 403):
        raise IntelError("Brave Search did not accept the API key")
    if r.status_code == 429:
        raise IntelError("Brave Search: monthly or per-second limit reached")
    if r.status_code != 200:
        raise IntelError(f"Brave Search returned HTTP {r.status_code}")
    out = []
    for item in ((r.json().get("web") or {}).get("results") or [])[:limit]:
        url = str(item.get("url") or "")
        if url.startswith("http"):
            out.append({"title": unescape(re.sub(r"<[^>]+>", "", str(item.get("title") or url)))[:200], "url": url,
                        "snippet": unescape(re.sub(r"<[^>]+>", "", str(item.get("description") or "")))[:300]})
    return out


async def tavily_search(query, limit=8, key=None):
    key = key or api_key("tavily")
    if not key:
        raise IntelError("No Tavily API key saved")
    async with client(20) as c:
        r = await c.post("https://api.tavily.com/search", headers={"Authorization": f"Bearer {key}"},
                         json={"query": query, "max_results": min(limit, 10), "search_depth": "basic"})
    if r.status_code in (401, 403):
        raise IntelError("Tavily did not accept the API key")
    if r.status_code == 429:
        raise IntelError("Tavily: usage limit reached")
    if r.status_code != 200:
        raise IntelError(f"Tavily returned HTTP {r.status_code}")
    out = []
    for item in (r.json().get("results") or [])[:limit]:
        url = str(item.get("url") or "")
        if url.startswith("http"):
            out.append({"title": str(item.get("title") or url)[:200], "url": url,
                        "snippet": str(item.get("content") or "")[:600]})
    return out


API_SEARCH = {"brave": brave_search, "tavily": tavily_search}


async def search(query, limit=8, settings=None):
    """Runs the configured provider chain.

    auto: SearXNG -> backup search API (when a key is saved) -> DuckDuckGo. An empty
    SearXNG answer counts as a failure, because its engines are sometimes blocked.
    Returns {"provider": "searxng"|"brave"|"tavily"|"duckduckgo", "results": [...], "fallback": reason|None}.
    """
    s = settings or search_settings()
    use_searx = s["provider"] in ("auto", "searxng") and s["searxng_url"]
    if s["provider"] == "searxng" and not s["searxng_url"]:
        raise IntelError("Web search is set to SearXNG but no address is configured")
    fallback = None
    if use_searx:
        try:
            hits = await searxng_search(s["searxng_url"], query, limit, s["language"], s["safesearch"])
            if hits or s["provider"] == "searxng":
                return {"provider": "searxng", "results": hits, "fallback": None}
            fallback = "SearXNG failed: found nothing"
        except (IntelError, httpx.HTTPError) as exc:
            if s["provider"] == "searxng":
                raise IntelError(str(exc))
            fallback = "SearXNG failed: " + str(exc)
    backup = s.get("backup_api") or "none"
    if s["provider"] == "auto" and backup in API_SEARCH and api_key(backup):
        try:
            hits = await API_SEARCH[backup](query, limit)
            if hits:
                return {"provider": backup, "results": hits, "fallback": fallback}
            fallback = (fallback + "; " if fallback else "") + f"{API_NAMES[backup]} found nothing"
        except (IntelError, httpx.HTTPError) as exc:
            fallback = (fallback + "; " if fallback else "") + str(exc)
    hits = await duckduckgo_search(query, limit)
    return {"provider": "duckduckgo", "results": hits, "fallback": fallback}


async def web_search(query, limit=8):
    return (await search(query, limit))["results"]


def format_search(r):
    if not r["results"]:
        head = "No results."
    else:
        head = "\n".join(f"{i}. {h['title']}\n   {h['url']}\n   {h['snippet']}" for i, h in enumerate(r["results"], 1))
    src = {"searxng": "SearXNG", **API_NAMES}.get(r["provider"], "DuckDuckGo")
    note = f"[Results from {src}"
    if r.get("fallback"):
        note += f"; {r['fallback']}"
    return head + "\n" + note + "]"
