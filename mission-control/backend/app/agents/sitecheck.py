"""172F: site_check - a polite, read-only look at one public website.

What it does: DNS lookup, HTTPS redirect, TLS certificate, response headers
(security headers, server software), page basics (title, description, Open
Graph, H1, images without alt text, scripts/frameworks), robots.txt,
sitemap.xml and whether a source map is exposed. About ten normal requests,
like one visitor. It never scans ports, mirrors the site or guesses paths.
"""
import asyncio
import re
import socket
import ssl
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import httpx

TRANSPORT = None  # tests
UA = "Mozilla/5.0 (Macintosh) MacLocalAIOS-sitecheck/1.0"
SEC_HEADERS = ["strict-transport-security", "content-security-policy", "x-content-type-options",
               "x-frame-options", "referrer-policy", "permissions-policy"]
FRAMEWORKS = [("Next.js", r"/_next/|__NEXT_DATA__"), ("Nuxt", r"/_nuxt/|__NUXT__"),
              ("React", r"react(-dom)?[.@/]|data-reactroot"), ("Vue", r"vue(\.runtime)?[.@/]|data-v-"),
              ("Angular", r"ng-version|angular[.@/]"), ("Svelte", r"svelte"),
              ("Vite", r"/assets/index-[\w-]+\.js"), ("WordPress", r"wp-content|wp-includes"),
              ("Wix", r"wix\.com|wixstatic"), ("Webflow", r"webflow"), ("Shopify", r"cdn\.shopify"),
              ("Squarespace", r"squarespace"), ("jQuery", r"jquery"), ("Bootstrap", r"bootstrap"),
              ("Tailwind", r"tailwind"), ("Google Analytics", r"googletagmanager|gtag\(|google-analytics"),
              ("Cloudflare", r"cdn-cgi|cloudflare")]


class SiteError(Exception):
    pass


def normalize(target):
    t = (target or "").strip()
    if not re.match(r"^https?://", t):
        t = "https://" + t
    p = urlparse(t)
    if not p.hostname or "." not in p.hostname:
        raise SiteError("Give a website address, e.g. example.com")
    return p.hostname.lower(), t


def _public(host):
    import ipaddress
    try:
        infos = socket.getaddrinfo(host, 443)
    except socket.gaierror:
        raise SiteError(f"{host} does not resolve (DNS)")
    ips = sorted({i[4][0] for i in infos})
    for ip in ips:
        a = ipaddress.ip_address(ip)
        if a.is_private or a.is_loopback or a.is_link_local or a.is_reserved:
            raise SiteError("Only public websites can be checked")
    return ips


def _cert(host):
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=8) as s:
            with ctx.wrap_socket(s, server_hostname=host) as t:
                c = t.getpeercert()
                version = t.version()
    except ssl.SSLCertVerificationError as exc:
        return {"ok": False, "error": f"certificate not trusted: {exc.verify_message}"}
    except (OSError, ssl.SSLError) as exc:
        return {"ok": False, "error": f"no TLS on port 443 ({type(exc).__name__})"}
    end = datetime.strptime(c["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    issuer = dict(x[0] for x in c.get("issuer", ()))
    names = [v for k, v in c.get("subjectAltName", ()) if k == "DNS"]
    return {"ok": True, "issuer": issuer.get("organizationName") or issuer.get("commonName"),
            "expires": end.date().isoformat(), "days_left": (end - datetime.now(timezone.utc)).days,
            "tls": version, "names": names[:6]}


def _client():
    kw = {"timeout": 12, "follow_redirects": False, "headers": {"User-Agent": UA}}
    if TRANSPORT is not None:
        kw["transport"] = TRANSPORT
    return httpx.AsyncClient(**kw)


async def _follow(c, url, limit=6):
    chain = []
    for _ in range(limit):
        t0 = time.monotonic()
        r = await c.get(url)
        chain.append({"url": url, "status": r.status_code, "ms": int((time.monotonic() - t0) * 1000)})
        if r.is_redirect and r.headers.get("location"):
            url = urljoin(url, r.headers["location"])
            if urlparse(url).hostname and urlparse(url).hostname != urlparse(chain[0]["url"]).hostname:
                _public(urlparse(url).hostname)
            continue
        return r, chain
    raise SiteError("Too many redirects")


def _meta(html, name):
    m = re.search(r'<meta[^>]+(?:name|property)=["\']%s["\'][^>]*content=["\']([^"\']*)' % re.escape(name), html, re.I) \
        or re.search(r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:name|property)=["\']%s["\']' % re.escape(name), html, re.I)
    return m.group(1).strip() if m else None


async def check(target):
    host, url = normalize(target)
    ips = await asyncio.to_thread(_public, host)
    out = {"host": host, "ips": ips}
    out["tls"] = await asyncio.to_thread(_cert, host)
    async with _client() as c:
        try:
            plain, plain_chain = await _follow(c, f"http://{host}/")
            out["http_redirects_to_https"] = str(plain.url).startswith("https://")
        except (httpx.HTTPError, SiteError):
            out["http_redirects_to_https"] = None
        try:
            r, chain = await _follow(c, url if url.startswith("https://") else f"https://{host}/")
        except httpx.HTTPError as exc:
            raise SiteError(f"https://{host} did not answer ({type(exc).__name__})")
        out["chain"] = chain
        h = {k.lower(): v for k, v in r.headers.items()}
        out["status"] = r.status_code
        out["final_url"] = str(r.url)
        out["headers"] = {k: h[k][:160] for k in SEC_HEADERS if k in h}
        out["missing_headers"] = [k for k in SEC_HEADERS if k not in h]
        out["server"] = {k: h[k][:80] for k in ("server", "x-powered-by", "via", "cf-ray", "x-vercel-id",
                                                "x-served-by", "x-cache") if k in h}
        out["cookies"] = [re.split(r"[=;]", v, 1)[0] + (" (Secure)" if "secure" in v.lower() else " (not Secure)")
                          + (" (HttpOnly)" if "httponly" in v.lower() else "")
                          for v in r.headers.get_list("set-cookie")][:8]
        html = r.text[:600_000] if "html" in h.get("content-type", "") else ""
        out["bytes"] = len(r.content)
        title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        imgs = re.findall(r"<img\b[^>]*>", html, re.I)
        scripts = re.findall(r'<script[^>]+src=["\']([^"\']+)', html, re.I)
        out["page"] = {
            "title": " ".join(title.group(1).split())[:150] if title else None,
            "description": _meta(html, "description"),
            "og_title": _meta(html, "og:title"), "og_image": _meta(html, "og:image"),
            "viewport": bool(_meta(html, "viewport")), "lang": (re.search(r'<html[^>]+lang=["\']([^"\']+)', html, re.I) or [None, None])[1],
            "h1": len(re.findall(r"<h1\b", html, re.I)), "h2": len(re.findall(r"<h2\b", html, re.I)),
            "images": len(imgs), "images_without_alt": sum(1 for i in imgs if not re.search(r'\balt=["\'][^"\']+', i, re.I)),
            "scripts": len(scripts), "favicon": bool(re.search(r'rel=["\'][^"\']*icon', html, re.I)),
            "frameworks": [n for n, rx in FRAMEWORKS if re.search(rx, html, re.I)],
            "text_chars": len(re.sub(r"(?s)<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", html)).split()),
        }
        base = f"https://{host}"
        extra = {}
        for path in ("/robots.txt", "/sitemap.xml"):
            try:
                x = await c.get(base + path)
                extra[path] = x.status_code
            except httpx.HTTPError:
                extra[path] = None
        first_js = next((urljoin(str(r.url), s) for s in scripts if urlparse(urljoin(str(r.url), s)).hostname == host), None)
        if first_js:
            try:
                x = await c.get(first_js + ".map")
                extra["source_map"] = {"url": first_js + ".map", "exposed": x.status_code == 200 and '"mappings"' in x.text[:5000]}
            except httpx.HTTPError:
                pass
        out["files"] = extra
    return out


def report(d):
    tls = d["tls"]
    p = d["page"]
    lines = [f"Site check of {d['host']} (read-only: about 6-10 normal requests).",
             f"- DNS: {', '.join(d['ips'])}",
             f"- HTTPS: final {d['final_url']} → HTTP {d['status']}; redirects: "
             + " → ".join(f"{c['status']}" for c in d["chain"]) + f"; first response {d['chain'][0]['ms']} ms",
             f"- http:// redirects to https://: {d['http_redirects_to_https']}",
             ("- TLS: " + (f"{tls['tls']}, issuer {tls['issuer']}, expires {tls['expires']} ({tls['days_left']} days), "
                           f"names {', '.join(tls['names'])}" if tls["ok"] else tls["error"])),
             "- Security headers present: " + (", ".join(f"{k}: {v}" for k, v in d["headers"].items()) or "none"),
             "- Security headers MISSING: " + (", ".join(d["missing_headers"]) or "none"),
             "- Server / hosting headers: " + (", ".join(f"{k}: {v}" for k, v in d["server"].items()) or "none shown"),
             "- Cookies: " + (", ".join(d["cookies"]) or "none set"),
             f"- Page: title {p['title']!r}; description {p['description']!r}; Open Graph title {p['og_title']!r}, "
             f"image {'yes' if p['og_image'] else 'no'}; viewport meta {'yes' if p['viewport'] else 'no'}; lang {p['lang']!r}; "
             f"favicon {'yes' if p['favicon'] else 'no'}",
             f"- Structure: {p['h1']} H1, {p['h2']} H2; {p['images']} images, {p['images_without_alt']} without alt text; "
             f"{p['scripts']} script files; {d['bytes']} bytes HTML; about {p['text_chars']} words of visible text"
             + (" (very little text: the page is probably rendered by JavaScript)" if p["text_chars"] < 80 else ""),
             "- Technology seen in the HTML: " + (", ".join(p["frameworks"]) or "nothing obvious"),
             f"- robots.txt: HTTP {d['files'].get('/robots.txt')}; sitemap.xml: HTTP {d['files'].get('/sitemap.xml')}"]
    sm = d["files"].get("source_map")
    if sm:
        lines.append(f"- Source map of the main script: {'EXPOSED at ' + sm['url'] if sm['exposed'] else 'not exposed'}")
    return "\n".join(lines)
