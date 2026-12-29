"""169: agents use real CVE sources (vendor + NVD) instead of model memory."""
import asyncio
import json

import httpx
import pytest

from app.agents import intel


def nvd_item(cid, score, matches, desc="desc"):
    return {"cve": {"id": cid, "published": "2025-02-12T00:00:00", "descriptions": [{"lang": "en", "value": desc}],
                    "metrics": {"cvssMetricV31": [{"cvssData": {"baseScore": score, "baseSeverity": "HIGH"}}]},
                    "configurations": [{"nodes": [{"cpeMatch": matches}]}]}}


def m(crit, **kw):
    return {"vulnerable": True, "criteria": crit, **kw}


P = "cpe:2.3:o:paloaltonetworks:pan-os"


def handler(request):
    if "nvd.nist.gov" in request.url.host:
        assert "virtualMatchString=cpe:2.3:o:paloaltonetworks:pan-os:11.2.16" in str(request.url)
        return httpx.Response(200, json={"vulnerabilities": [
            nvd_item("CVE-2025-1111", 8.8, [m(P + ":*:*:*:*:*:*:*:*", versionStartIncluding="11.2.0", versionEndExcluding="11.2.17")]),
            nvd_item("CVE-2025-2222", 9.1, [m(P + ":*:*:*:*:*:*:*:*", versionStartIncluding="11.2.0", versionEndExcluding="11.2.10")]),
            nvd_item("CVE-2024-3333", 7.5, [m(P + ":11.2.16:h1:*:*:*:*:*:*")]),
        ]})
    if "paloaltonetworks.com" in request.url.host:
        assert "version=PAN-OS+11.2.16-h1" in str(request.url)
        return httpx.Response(200, json=[{"ID": "CVE-2025-1111", "title": "PAN-OS: DoS in DNS proxy",
                                          "baseScore": 8.7, "severity": "HIGH", "date": "2025-03-01"}])
    return httpx.Response(404)


@pytest.fixture
def mock(monkeypatch):
    monkeypatch.setattr(intel, "TRANSPORT", httpx.MockTransport(handler))


def test_version_keys_and_ranges():
    assert intel.vkey("11.2.16-h1") > intel.vkey("11.2.16") > intel.vkey("11.2.4-h3")
    assert intel.in_range("11.2.16-h1", m(P, versionStartIncluding="11.2.0", versionEndExcluding="11.2.17")) is True
    assert intel.in_range("11.2.16-h1", m(P, versionEndExcluding="11.2.10")) is False
    assert intel.in_range("11.2.16-h1", m(P + ":11.2.16:h1:*")) is True
    assert intel.in_range("11.2.16-h1", m(P + ":11.2.16:h2:*")) is False


def test_cve_lookup_merges_vendor_and_nvd(mock):
    r = asyncio.run(intel.cve_lookup("PAN-OS", "11.2.16-h1"))
    ids = [c["id"] for c in r["cves"]]
    assert ids == ["CVE-2025-1111", "CVE-2024-3333"]  # 2222 fixed before 11.2.16 -> dropped
    first = r["cves"][0]
    assert "vendor" in first["source"] and "NVD" in first["source"] and first["affected"] is True
    text = intel.format_cves(r)
    assert "https://security.paloaltonetworks.com/CVE-2025-1111" in text and "Report only the CVEs" in text
    assert "AFFECT 11.2.16-h1 (" in text
    assert "not an exact version" in intel.format_cves({**r, "version": "11.2.x"})


def test_lookup_reports_source_failures(monkeypatch):
    monkeypatch.setattr(intel, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(429)))
    r = asyncio.run(intel.cve_lookup("FortiOS", "7.4.3"))
    assert r["cves"] == [] and any("rate limit" in e for e in r["errors"])
    assert "ERROR" in intel.format_cves(r)


def test_web_search_parses_results(search_file, monkeypatch):
    html = ('<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fsecurity.paloaltonetworks.com%2FCVE-2025-1111&rut=x">'
            'PAN-OS <b>CVE</b></a><a class="result__snippet" href="#">A <b>DoS</b> issue</a>')
    monkeypatch.setattr(intel, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, text=html)))
    hits = asyncio.run(intel.web_search("pan-os cve"))
    assert hits == [{"title": "PAN-OS CVE", "url": "https://security.paloaltonetworks.com/CVE-2025-1111", "snippet": "A DoS issue"}]


def test_builtin_agents_upgraded(tmp_path, monkeypatch):
    from app.agents import defaults, runtime as rt, store
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "a.sqlite3")
    old = {a["id"]: a for a in defaults.DEFAULT_AGENTS}
    sec = dict(old["security"], tools=defaults.READ + ["run_shell", "git_diff", "http_get", "remember"],
               instructions=next(iter(defaults.previous_instructions("security"))))
    res = dict(old["research"], instructions="My own words.", tools=defaults.READ + ["http_get"])
    for a in (sec, res):
        store.save_agent({"temperature": 0.3, "max_tokens": 4096, "provider": "splash",
                          "approval_mode": "dangerous", "max_steps": 20, "builtin": True, **a})
    (tmp_path / "agents-migrations.json").write_text(json.dumps(["166-search-knowledge"]))
    rt.seed_defaults()
    s, r = store.get_agent("security"), store.get_agent("research")
    assert "cve_lookup" in s["tools"] and "web_search" in s["tools"] and "cve_lookup" in s["instructions"]
    assert "cve_lookup" in r["tools"] and r["instructions"] == "My own words."  # user edits kept
    store.close()


# ---- SearXNG ----------------------------------------------------------------------

@pytest.fixture
def search_file(tmp_path, monkeypatch):
    f = tmp_path / "search-settings.json"
    monkeypatch.setattr(intel, "_search_file", lambda: f)
    monkeypatch.setattr(intel, "open_webui_search", lambda: None)
    return f


SEARX_JSON = {"results": [
    {"title": "PAN-OS &amp; CVE", "url": "https://security.paloaltonetworks.com/CVE-2025-1111",
     "content": "A <b>DoS</b> issue", "engines": ["google", "bing"]},
    {"title": "bad", "url": "javascript:alert(1)"},
]}


def test_searxng_preferred_and_parsed(search_file, monkeypatch):
    seen = []

    def h(req):
        seen.append(str(req.url))
        if req.url.host == "192.168.1.20":
            return httpx.Response(200, json=SEARX_JSON)
        return httpx.Response(500)
    monkeypatch.setattr(intel, "TRANSPORT", httpx.MockTransport(h))
    s = intel.save_search_settings({"provider": "auto", "searxng_url": "192.168.1.20:8888/search", "language": "en"})
    assert s["searxng_url"] == "http://192.168.1.20:8888"
    r = asyncio.run(intel.search("pan-os cve"))
    assert r["provider"] == "searxng" and r["fallback"] is None
    assert r["results"] == [{"title": "PAN-OS & CVE", "url": "https://security.paloaltonetworks.com/CVE-2025-1111",
                             "snippet": "A DoS issue", "engines": ["google", "bing"]}]
    assert "format=json" in seen[0] and "language=en" in seen[0] and seen[0].startswith("http://192.168.1.20:8888/search?")
    assert "[Results from SearXNG]" in intel.format_search(r)


def test_searxng_fallback_and_strict(search_file, monkeypatch):
    ddg = '<a class="result__a" href="https://example.com/x">Example</a>'

    def h(req):
        if req.url.host == "searx.local":
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, text=ddg)
    monkeypatch.setattr(intel, "TRANSPORT", httpx.MockTransport(h))
    intel.save_search_settings({"provider": "auto", "searxng_url": "http://searx.local"})
    r = asyncio.run(intel.search("x"))
    assert r["provider"] == "duckduckgo" and "settings.yml" in r["fallback"]
    assert "SearXNG failed" in intel.format_search(r)
    intel.save_search_settings({"provider": "searxng"})
    with pytest.raises(intel.IntelError, match="json"):
        asyncio.run(intel.search("x"))
    intel.save_search_settings({"provider": "duckduckgo"})
    assert asyncio.run(intel.search("x"))["provider"] == "duckduckgo"


def test_search_settings_validation(search_file):
    assert intel.search_settings() == {"provider": "auto", "searxng_url": "", "language": "", "safesearch": 1,
                                     "backup_api": "none", "source": "default"}
    for bad in ({"provider": "google"}, {"provider": "searxng", "searxng_url": ""},
                {"searxng_url": "ftp://x"}, {"searxng_url": "http://u:p@x"}, {"language": "en; rm"},
                {"safesearch": 5}):
        with pytest.raises(intel.IntelError):
            intel.save_search_settings(bad)
    assert not search_file.exists()


def test_settings_taken_from_open_webui(tmp_path, monkeypatch):
    import sqlite3
    from app.services import presets
    db = tmp_path / "webui.db"
    con = sqlite3.connect(db)
    con.execute('CREATE TABLE config ("key" TEXT PRIMARY KEY, value JSON NOT NULL, updated_at BIGINT)')
    con.executemany("INSERT INTO config VALUES (?, ?, 0)", [
        ("web.search.engine", '"searxng"'), ("web.search.searxng_language", '"all"'),
        ("web.search.searxng_query_url", '"https://search.example.org/search?q=<query>"'),
        ("web.search.brave_search_api_key", '"secret"')])
    con.commit(); con.close()
    monkeypatch.setattr(presets, "OPEN_WEBUI_DBS", [None, db])
    f = tmp_path / "search-settings.json"
    monkeypatch.setattr(intel, "_search_file", lambda: f)
    ow = intel.open_webui_search()
    assert ow["searxng_url"] == "https://search.example.org" and ow["language"] == "all" and "secret" not in str(ow)
    s = intel.search_settings()
    assert s["source"] == "open-webui" and s["provider"] == "auto" and s["searxng_url"] == "https://search.example.org"
    intel.save_search_settings({"provider": "duckduckgo"})
    assert intel.search_settings()["source"] == "saved" and intel.search_settings()["provider"] == "duckduckgo"
