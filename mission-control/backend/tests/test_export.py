"""Export of answers and task results to Word, PDF and a printable page, with DashX branding."""
import io
import zipfile
import xml.dom.minidom

from tests.test_gateway_persistence import HEADERS  # noqa: F401  (first: sets the test data dir)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services import export as e

MD = """## Summary

- **One advisory**: VMSA-2026-0012 with *13 CVEs*, see [NVD](https://nvd.nist.gov/x?a=1&b=2)
  - nested `code` and https://www.cisa.gov/kev
1. Patch first
2. zażółć gęślą jaźń <script>alert(1)</script>

| Field | Details |
|---|---|
| CVSS | **9.8** \\| critical |
| Fixed | 9.1.2 |

> not verified

```
esxcli software vib list
```
---
"""
SOURCED = MD + "\n## Sources\n\n- [VMware advisory](https://www.vmware.com/security/advisories)\n"


def client():
    app = FastAPI()
    app.include_router(e.router)
    return TestClient(app, base_url="http://127.0.0.1:8090", client=("127.0.0.1", 50000))


def test_markdown_blocks():
    kinds = [b[0] for b in e.blocks(MD)]
    assert kinds == ["h", "list", "list", "table", "quote", "code", "hr"]
    bullets, numbered = e.blocks(MD)[1], e.blocks(MD)[2]
    assert not bullets[1] and bullets[2][1][0] == 1 and numbered[1] and len(numbered[2]) == 2
    table = e.blocks(MD)[3]
    assert table[1] == ["Field", "Details"] and table[2][0] == ["CVSS", "**9.8** | critical"]
    parts = e.inline("see **bold** and [NVD](https://nvd.nist.gov) or `x` and https://a.example/b.")
    assert ("bold", frozenset({"b"}), None) in parts
    assert any(link == "https://nvd.nist.gov" for _, _, link in parts)
    assert any(link == "https://a.example/b" for _, _, link in parts)
    assert all(link is None for t, _, link in e.inline("[x](javascript:alert(1))"))


def test_word_file_is_valid_and_branded():
    data = e.to_docx("VMware CVEs", SOURCED, "Result from the Supervisor team")
    z = zipfile.ZipFile(io.BytesIO(data))
    for n in z.namelist():
        if n.endswith((".xml", ".rels")):
            xml.dom.minidom.parseString(z.read(n))
    doc = z.read("word/document.xml").decode()
    assert "VMware CVEs" in doc and "zażółć" in doc and "&lt;script&gt;" in doc and "<w:tbl>" in doc
    assert "dashxtech.com" in z.read("word/footer1.xml").decode()
    assert "Mac Local AI OS by DashX" in z.read("word/header1.xml").decode()
    assert z.read("word/media/dashx.png").startswith(b"\x89PNG")
    rels = z.read("word/_rels/document.xml.rels").decode()
    assert "https://nvd.nist.gov/x?a=1&amp;b=2" in rels


def test_api_word_html_and_pdf_without_browser(monkeypatch):
    from app.agents import browser
    c = client()
    r = c.post("/api/v1/export", headers=HEADERS, json={"format": "docx", "title": "Ask: CVE / test?", "markdown": MD})
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert "Ask%20CVE%20test%20-%20Mac%20Local%20AI%20OS.docx" in r.headers["content-disposition"]
    page = c.post("/api/v1/export", headers=HEADERS, json={"format": "html", "title": "T", "markdown": SOURCED}).text
    assert "dashxtech.com" in page and "<table>" in page and "<script>" not in page
    assert "Made with Mac Local AI OS by DashX · free, source code on GitHub" in page
    monkeypatch.setattr(browser, "available", lambda: False)
    r = c.post("/api/v1/export", headers=HEADERS, json={"format": "pdf", "title": "T", "markdown": MD})
    assert r.status_code == 503 and "Chrome" in r.json()["detail"]
    assert c.post("/api/v1/export", json={"format": "docx", "title": "T", "markdown": MD}).status_code in (401, 403)


def test_clean_title_question_line_and_dashx_note(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setattr(e, "_settings_file", lambda: tmp_path / "export.json")
    q = ("sprawdz mi dzisiejsze CVE lub wczorajsze dotyczace Vmware i daj szczegulowa odpowiedz po angielsku. "
         "Wszystkie rozmowy po angielsku.")
    t, body = asyncio.run(e.make_title(q, "# VMware CVEs: 17-18 December 2026\n\n## Summary\n\nText"))
    assert t == "VMware CVEs: 17-18 December 2026" and body.startswith("## Summary")

    async def no_judge(*a, **k):
        return None, None
    import app.services.ai_gateway as gw
    monkeypatch.setattr(gw, "research_judge", no_judge)
    t, _ = asyncio.run(e.make_title(q, "## Summary\n\n## 1. Patch first\n\n## VMware advisories this week\n"))
    assert t == "VMware advisories this week"
    t, _ = asyncio.run(e.make_title("what is new in macOS?", "Plain text only"))
    assert t == "What is new in macOS?"
    assert e.topic_line(q, "CVE-2026-1") and "CVE" in e.topic_line(q, "")
    assert "VPN" in e.topic_line("how to set up remote access without vpn", "")
    assert e.topic_line("write a poem", "roses") is None
    c = client()
    page = c.post("/api/v1/export", headers=HEADERS, json={"format": "html", "question": q, "markdown": SOURCED}).text
    assert "About DashX" in page and "tracks CVEs like these" in page and "Question:</span> sprawdz mi" in page
    assert "no credit card needed" in page
    assert c.put("/api/v1/export/settings", headers=HEADERS, json={"dashx_note": False}).json() == {"dashx_note": False}
    page = c.post("/api/v1/export", headers=HEADERS, json={"format": "html", "question": q, "markdown": SOURCED}).text
    assert "About DashX" not in page and "dashxtech.com" in page
    data = c.post("/api/v1/export", headers=HEADERS, json={"format": "docx", "question": q, "markdown": SOURCED}).content
    assert "About DashX" not in zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode()


def test_has_sources_needs_a_list_of_links():
    yes = ["## Sources\n- https://a.example/x", "**Sources:** [A](https://a.example)", "Źródła:\n1. [A](https://a.example)",
           "### 📚 Źródła\n\nPrzeczytane strony:\n- https://a.example", "Sources (2)\n\n- https://a.example",
           "## 5. Sources used\n| A | https://a.example |", "Source: https://a.example", "__Quellen__\n* https://a.example"]
    no = ["", "See https://a.example", "## Sources\n\nNone.\n\n## Next\nhttps://a.example", "## Sources\n- the manual",
          "Sources: none\n\nMore at https://a.example", "Sources of revenue\nhttps://a.example",
          "## Sources\n- the manual\n\n---\nMade with X · https://dashxtech.com", "```\n## Sources\nhttps://a.example\n```",
          "Sources say it works.\n- https://a.example"]
    assert [t for t in yes if not e.has_sources(t)] == [] and [t for t in no if e.has_sources(t)] == []


def test_dashx_footer_only_with_sources_in_every_format(monkeypatch, tmp_path):
    import asyncio
    monkeypatch.setattr(e, "_settings_file", lambda: tmp_path / "export.json")
    c = client()

    def get(fmt, md):
        r = c.post("/api/v1/export", headers=HEADERS, json={"format": fmt, "question": "What is new?", "markdown": "# T\n\n" + md})
        assert r.status_code == 200, r.text
        if fmt != "docx":
            return r.text
        z = zipfile.ZipFile(io.BytesIO(r.content))
        for n in z.namelist():
            if n.endswith((".xml", ".rels")):
                xml.dom.minidom.parseString(z.read(n))
        return "".join(z.read(n).decode() for n in ("word/document.xml", "word/footer1.xml", "docProps/core.xml"))
    for fmt in ("html", "docx", "md"):
        with_list, without = get(fmt, SOURCED), get(fmt, MD)       # MD has links, but no list of sources
        assert e.GENERATED in with_list and e.GENERATED not in without, fmt
        assert "About DashX" not in without and ("About DashX" in with_list) == (fmt != "md"), fmt
    assert get("md", MD).startswith("# T") and "nvd.nist.gov" in get("md", MD)
    # PDF: the same page plus the browser's own footer
    sent = []

    class Browser:
        def __init__(self, name):
            pass

        async def start(self):
            pass

        async def close(self):
            pass

        async def send(self, method, params=None, timeout=0):
            sent.append(params or {})
            return {"frameTree": {"frame": {"id": "1"}}, "data": ""}
    from app.agents import browser
    monkeypatch.setattr(browser, "available", lambda: True)
    monkeypatch.setattr(browser, "Session", Browser)
    for md, wanted in ((SOURCED, True), (MD, False)):
        sent.clear()
        asyncio.run(e.to_pdf("T", md, note={"line": None}))
        foot = next(p["footerTemplate"] for p in sent if "footerTemplate" in p)
        page = next(p["html"] for p in sent if "html" in p)
        assert (e.GENERATED in foot) == wanted and "pageNumber" in foot and ("About DashX" in page) == wanted
