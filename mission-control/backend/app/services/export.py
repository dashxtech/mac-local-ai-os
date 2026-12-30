"""Export an answer or a task result to PDF, Word (.docx) or a printable page.

POST /api/v1/export {format: pdf|docx|html|md, title, markdown, subtitle}

The logo and product name are at the top. "Made with Mac Local AI OS by DashX"
at the bottom and the "About DashX" block are added only when the text lists its
sources with links (has_sources), so nobody takes an unsourced answer for a
statement by DashX. The Markdown (headings, lists, tables, code, links, bold/italic)
is turned into real Word formatting and a clean printed page.

Word files are written with the standard library only (a .docx is a zip of
XML files). PDFs are printed by the installed Chrome-based browser in a
temporary, empty profile (no network: the page has no outside resources).
"""
import base64
import html
import io
import re
import struct
import uuid
import zipfile
import zlib
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.services.model_operations import authorize

BRAND = {
    "product": "Mac Local AI OS by DashX",
    "company": "DashX Technologies",
    "tagline": "Private AI on your Mac: local models, your own subscriptions, your data stays yours.",
    "url": "https://dashxtech.com",
    "site": "dashxtech.com",
}
GENERATED = "Made with Mac Local AI OS by DashX · free, source code on GitHub"
ABOUT_TITLE = "About DashX"
ABOUT = ("DashX Technologies builds one platform for small and mid-size IT teams and MSPs: monitoring for "
         "servers, PCs and network gear, patch management with CVE tracking, and secure access without a VPN "
         "(single sign-on, MFA, DNS filtering and Wi-Fi access control). Mac Local AI OS is our free app for "
         "running AI on your own Mac. Learn more at dashxtech.com. 30-day free trial, no credit card needed.")
TOPIC_LINES = [
    (re.compile(r"(?i)\b(cve-\d|cves?\b|vulnerab|advisor(y|ies)|exploit|patch(es|ing)?\b|kev\b|cvss|podatno)"),
     "DashX tracks CVEs like these across your devices and shows which patches fix them."),
    (re.compile(r"(?i)\b(vpn|remote access|zero.?trust|firewall|network|sieci?|sso|mfa|wi-?fi|dns)\b"),
     "DashX Private Access opens internal apps without a VPN, with SSO and MFA."),
]
PRODUCT, TAGLINE, URL, SITE = BRAND["product"], BRAND["tagline"], BRAND["url"], BRAND["site"]

LOGO_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="40" height="40">'
            '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#3b82f6"/>'
            '<stop offset="1" stop-color="#6d5ef6"/></linearGradient></defs>'
            '<rect width="64" height="64" rx="15" fill="url(#g)"/>'
            '<path d="M21 21 L43 43 M43 21 L21 43" stroke="#fff" stroke-width="8" stroke-linecap="round"/></svg>')


class ExportError(Exception):
    pass


def _settings_file():
    from app.core.config import DATA_DIR
    from pathlib import Path
    return Path(DATA_DIR) / "export.json"


def settings():
    import json
    try:
        data = json.loads(_settings_file().read_text())
    except (OSError, ValueError):
        data = {}
    return {"dashx_note": data.get("dashx_note", True) is not False}


def save_settings(new):
    import json
    import os
    cur = {**settings(), **{k: bool(v) for k, v in new.items() if k in ("dashx_note",)}}
    f = _settings_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur))
    os.replace(tmp, f)
    return cur


LINK = re.compile(r"https?://[^\s<>()\]]+\.[^\s<>()\]]+")
_SOURCE_WORDS = (r"(?:sources?|references?|bibliography|works cited|źródła|źródło|zrodla|zrodlo|bibliografia|quellen?|quellenangaben"
                 r"|fuentes?|referencias|références|fonti|fontes|bronnen|zdroje|джерела|источники)")
SOURCE_LINE = re.compile(r"(?i)^\s*(?P<h>#{1,6}\s+)?(?:\d+[.)]\s+)?[^\w\s#|>-]{0,3}\s*[*_]{0,3}" + _SOURCE_WORDS
                         + r"(?:\s+(?:used|checked|read|cited|and links|online|internetowe|danych|i linki|wykorzystane|przeczytane))?"
                         r"(?:\s*\([^)]*\))?\s*(?P<c>:?)[*_]{0,3}\s*(?P<c2>:?)\s*(?P<rest>.*)$")


def has_sources(md):
    """True when the text has a list of its sources: a Sources heading or line with
    at least one http(s) link in it. A link somewhere else does not count."""
    inside, code = None, False            # None | "heading" | "line"
    for raw in (md or "").replace("\r\n", "\n").split("\n"):
        s = raw.strip()
        if s.startswith(("```", "~~~")):
            code = not code
            continue
        if code or not s:
            continue
        m = SOURCE_LINE.match(raw)
        if m and (not m["rest"] or m["c"] or m["c2"]):
            if LINK.search(m["rest"]):
                return True
            inside = "heading" if m["h"] else None if m["rest"] else "line"
            continue
        if re.match(r"^#{1,6}\s", s) or re.match(r"^([-*_])(\s*\1){2,}$", s):
            inside = None
        elif inside:
            if LINK.search(s):
                return True
            if inside == "line" and not LIST_ITEM.match(raw) and not s.startswith(("|", "[")):
                inside = None              # "Sources:" was followed by ordinary text
    return False


def markdown_file(md):
    foot = f"\n\n---\n{GENERATED} · {URL}" if has_sources(md) else ""
    return md.strip() + foot + "\n"


def topic_line(*texts):
    blob = " ".join(t or "" for t in texts)[:20000]
    for rx, line in TOPIC_LINES:
        if rx.search(blob):
            return line
    return None


# ---- a clean title ----------------------------------------------------------------------

GENERIC = re.compile(r"(?i)^(summary|overview|answer|result|results|what'?s new.*|details|notes?|sources|"
                     r"not verified|podsumowanie|wnioski|odpowiedź)$")


def split_title(md):
    """A leading "# Title" line becomes the document title (and leaves the body)."""
    lines = (md or "").lstrip().split("\n")
    if lines and re.match(r"^#\s+\S", lines[0]):
        return lines[0].lstrip("#").strip().strip("*"), "\n".join(lines[1:]).lstrip()
    return None, md


def tidy_title(text, limit=90):
    t = " ".join(re.sub(r"[*_`#>]", "", text or "").split()).strip(" .:-")
    if len(t) > limit:
        cut = t[:limit].rsplit(" ", 1)[0].rstrip(",;:-")
        t = cut + "…"
    return t[:1].upper() + t[1:] if t else t


def fallback_title(question, md):
    for b in blocks(md)[:12]:
        if b[0] == "h" and not GENERIC.match(b[2].strip().strip("*").strip()) and not re.match(r"^\s*\d", b[2]):
            return tidy_title(b[2])
    first = re.split(r"(?<=[.?!])\s", " ".join((question or "").split()), maxsplit=1)[0]
    return tidy_title(first) or "Answer"


TITLE_SYSTEM = ("You name documents. Reply with ONLY a short title (3 to 9 words) for the answer below, "
                "in the language of the answer, in title case, with the main subject and date range if there "
                "is one. No quotes, no ending period.")


async def make_title(question, md):
    """-> (title, body). Order: the answer's own "# Title"; a local model
    names it (never a cloud model); the first real heading; the question."""
    own, body = split_title(md)
    if own:
        return tidy_title(own), body
    try:
        import asyncio
        from app.services.ai_gateway import research_judge
        judge, done = await research_judge(None, None, False)
    except Exception:  # noqa: BLE001
        judge, done = None, None
    if judge is not None:
        try:
            import asyncio
            out = await asyncio.wait_for(judge([
                {"role": "system", "content": TITLE_SYSTEM},
                {"role": "user", "content": "Question: " + (question or "")[:600] + "\n\nAnswer:\n" + md[:2500]}]), 12)
            out = re.sub(r"(?s)<think>.*?</think>", "", out or "").strip().split("\n")[0].strip(" \"'#*")
            if 3 <= len(out) <= 120 and not re.search(r"(?i)\b(title|here is)\b:", out):
                return tidy_title(out), md
        except Exception:  # noqa: BLE001
            pass
        finally:
            done()
    return fallback_title(question, md), md


# ---- Markdown -> blocks -----------------------------------------------------------------

def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
LIST_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$")


def blocks(md):
    """A small Markdown reader for what AI answers use: headings, paragraphs,
    bullet and numbered lists (nested), tables, code blocks, quotes, rules."""
    lines = (md or "").replace("\r\n", "\n").split("\n")
    out, i, para = [], 0, []

    def flush():
        if para:
            out.append(("p", " ".join(x.strip() for x in para)))
            para.clear()

    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            flush()
            fence, code = s[:3], []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                code.append(lines[i])
                i += 1
            out.append(("code", "\n".join(code)))
            i += 1
            continue
        if not s:
            flush()
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*$", s)
        if m:
            flush()
            out.append(("h", len(m.group(1)), m.group(2)))
            i += 1
            continue
        if re.match(r"^([-*_])(\s*\1){2,}$", s):
            flush()
            out.append(("hr",))
            i += 1
            continue
        if "|" in s and i + 1 < len(lines) and TABLE_RULE.match(lines[i + 1]) and "-" in lines[i + 1]:
            flush()
            head = _cells(s)
            rows = []
            i += 2
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(_cells(lines[i]))
                i += 1
            out.append(("table", head, rows))
            continue
        if s.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                quote.append(lines[i].strip()[1:].strip())
                i += 1
            out.append(("quote", " ".join(quote)))
            continue
        m = LIST_ITEM.match(line)
        if m:
            flush()
            items = []
            ordered = m.group(2)[0].isdigit()
            while i < len(lines):
                m = LIST_ITEM.match(lines[i])
                if m and not m.group(1) and m.group(2)[0].isdigit() != ordered:
                    break                       # a numbered list right after bullets is a new list
                if m:
                    level = min(len(m.group(1).replace("\t", "    ")) // 2, 4)
                    items.append([level, m.group(2)[0].isdigit(), m.group(3)])
                elif lines[i].strip() and lines[i].startswith((" ", "\t")) and items:
                    items[-1][2] += " " + lines[i].strip()       # wrapped item text
                else:
                    break
                i += 1
            out.append(("list", ordered, [tuple(x) for x in items]))
            continue
        para.append(line)
        i += 1
    flush()
    return out


INLINE = re.compile(r"(\*\*(?P<b>.+?)\*\*|__(?P<b2>.+?)__|`(?P<c>[^`]+)`|\[(?P<lt>[^\]]+)\]\((?P<lu>[^)\s]+)\)"
                    r"|(?<![\w*])\*(?P<i>[^*\s][^*]*?)\*(?!\w)|(?<![\w_])_(?P<i2>[^_\s][^_]*?)_(?!\w)"
                    r"|(?P<url>https?://[^\s<>()\]]+[^\s<>()\].,;:!?'\"]))")


def inline(text, style=frozenset()):
    """-> [(text, {'b','i','code'}, link or None)]"""
    out, pos = [], 0
    for m in INLINE.finditer(text or ""):
        if m.start() > pos:
            out.append((text[pos:m.start()], style, None))
        g = m.groupdict()
        if g["b"] or g["b2"]:
            out += inline(g["b"] or g["b2"], style | {"b"})
        elif g["c"]:
            out.append((g["c"], style | {"code"}, None))
        elif g["lt"]:
            url = g["lu"] if re.match(r"^(https?://|mailto:)", g["lu"]) else None
            out += [(t, s | ({"link"} if url else set()), url) for t, s, _ in inline(g["lt"], style)]
        elif g["i"] or g["i2"]:
            out += inline(g["i"] or g["i2"], style | {"i"})
        elif g["url"]:
            out.append((g["url"], style | {"link"}, g["url"]))
        pos = m.end()
    if pos < len(text or ""):
        out.append((text[pos:], style, None))
    return out


# ---- HTML (printable page, and the source of the PDF) -------------------------------------

def _inline_html(text):
    parts = []
    for t, st, link in inline(text):
        h = html.escape(t)
        if "code" in st:
            h = f"<code>{h}</code>"
        if "b" in st:
            h = f"<strong>{h}</strong>"
        if "i" in st:
            h = f"<em>{h}</em>"
        if link:
            h = f'<a href="{html.escape(link, quote=True)}">{h}</a>'
        parts.append(h)
    return "".join(parts)


def _list_html(ordered, items):
    out, stack = [], []
    for level, item_ordered, text in items:
        while len(stack) < level + 1:
            tag = "ol" if (item_ordered if stack else ordered) else "ul"
            out.append(f"<{tag}>")
            stack.append(tag)
        while len(stack) > level + 1:
            out.append(f"</{stack.pop()}>")
        out.append(f"<li>{_inline_html(text)}</li>")
    while stack:
        out.append(f"</{stack.pop()}>")
    return "".join(out)


def body_html(md):
    out = []
    for b in blocks(md):
        kind = b[0]
        if kind == "h":
            lvl = min(b[1] + 1, 6)         # the document title is h1
            out.append(f"<h{lvl}>{_inline_html(b[2])}</h{lvl}>")
        elif kind == "p":
            out.append(f"<p>{_inline_html(b[1])}</p>")
        elif kind == "code":
            out.append(f"<pre><code>{html.escape(b[1])}</code></pre>")
        elif kind == "quote":
            out.append(f"<blockquote>{_inline_html(b[1])}</blockquote>")
        elif kind == "hr":
            out.append("<hr>")
        elif kind == "list":
            out.append(_list_html(b[1], b[2]))
        elif kind == "table":
            head, rows = b[1], b[2]
            n = len(head)
            out.append("<table><thead><tr>" + "".join(f"<th>{_inline_html(c)}</th>" for c in head)
                       + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{_inline_html(c)}</td>" for c in (r + [""] * n)[:n])
                                 + "</tr>" for r in rows) + "</tbody></table>")
    return "\n".join(out)


CSS = """
@page { size: A4; margin: 18mm 16mm 20mm 16mm; }
* { box-sizing: border-box; }
body { font-family: -apple-system, "Helvetica Neue", Helvetica, Arial, sans-serif; color: #1e293b;
       font-size: 10.5pt; line-height: 1.5; margin: 0; }
.brand { display: flex; align-items: center; gap: 12px; padding-bottom: 10px; border-bottom: 2px solid #4f6ef7; }
.brand .name { font-size: 13pt; font-weight: 700; color: #0f172a; }
.brand .tag { font-size: 8.5pt; color: #64748b; }
.brand .site { margin-left: auto; font-size: 9pt; color: #4f6ef7; text-decoration: none; font-weight: 600; }
h1 { font-size: 19pt; margin: 18px 0 4px; color: #0f172a; line-height: 1.25; }
.meta { color: #64748b; font-size: 9pt; margin-bottom: 14px; }
h2 { font-size: 14.5pt; margin: 20px 0 6px; color: #0f172a; }
h3 { font-size: 12.5pt; margin: 16px 0 6px; color: #1e3a8a; }
h4, h5, h6 { font-size: 11pt; margin: 14px 0 4px; }
p { margin: 6px 0; }
a { color: #2563eb; }
ul, ol { margin: 6px 0 6px 20px; padding: 0; }
li { margin: 2px 0; }
code { font-family: Menlo, "SF Mono", Consolas, monospace; font-size: 9pt; background: #f1f5f9;
       padding: 1px 4px; border-radius: 3px; }
pre { background: #f1f5f9; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 10px;
      white-space: pre-wrap; word-break: break-word; }
pre code { background: none; padding: 0; }
blockquote { margin: 8px 0; padding: 4px 12px; border-left: 3px solid #4f6ef7; color: #475569; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 12px; font-size: 9.5pt; page-break-inside: auto; }
th, td { border: 1px solid #cbd5e1; padding: 5px 7px; text-align: left; vertical-align: top; word-break: break-word; }
th { background: #eef2ff; color: #1e3a8a; }
tr { page-break-inside: avoid; }
hr { border: none; border-top: 1px solid #cbd5e1; margin: 14px 0; }
.question { font-size: 9pt; color: #64748b; margin: -8px 0 14px; padding: 6px 10px; background: #f8fafc;
            border-radius: 6px; border: 1px solid #e2e8f0; }
.question span { font-weight: 600; color: #475569; }
.about { margin-top: 26px; padding-top: 10px; border-top: 1px solid #cbd5e1; font-size: 8.5pt; color: #475569;
         page-break-inside: avoid; }
.about-title { font-size: 9.5pt; font-weight: 700; color: #1e3a8a; margin-bottom: 3px; }
.about p { margin: 3px 0; }
.about .hint { color: #1e3a8a; font-weight: 600; }
.foot { margin-top: 24px; padding-top: 8px; border-top: 1px solid #e2e8f0; font-size: 8.5pt; color: #64748b; }
@media screen { body { max-width: 820px; margin: 24px auto; padding: 0 20px; } }
"""


def about_html(note):
    if not note:
        return ""
    line = f'<p class="hint">{html.escape(note["line"])}</p>' if note.get("line") else ""
    return (f'<div class="about"><div class="about-title">{ABOUT_TITLE}</div>{line}'
            f'<p>{html.escape(ABOUT).replace("dashxtech.com", f"<a href=\"{URL}\">dashxtech.com</a>")}</p></div>')


def page_html(title, md, subtitle="", footer=True, question="", note=None):
    sourced = has_sources(md)
    when = datetime.now().astimezone().strftime("%d %B %Y, %H:%M")
    meta = " · ".join(x for x in (subtitle, when) if x)
    foot = (f'<div class="foot">{html.escape(GENERATED)} · <a href="{URL}">{SITE}</a></div>'
            if footer and sourced else "")
    asked = (f'<div class="question"><span>Question:</span> {html.escape(" ".join(question.split()))}</div>'
             if question and question.strip() and question.strip() != title else "")
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">'
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body>"
            f'<div class="brand">{LOGO_SVG}<div><div class="name">{html.escape(PRODUCT)}</div>'
            f'<div class="tag">{html.escape(TAGLINE)}</div></div>'
            f'<a class="site" href="{URL}">{SITE}</a></div>'
            f"<h1>{html.escape(title)}</h1><div class=\"meta\">{html.escape(meta)}</div>{asked}"
            f"{body_html(md)}{about_html(note if sourced else None)}{foot}</body></html>")


# ---- PDF (printed by the installed Chrome-based browser) -----------------------------------

def pdf_footer(md):
    made = f"{html.escape(GENERATED)} · {SITE}" if has_sources(md) else ""
    return ('<div style="width:100%;font-size:7.5pt;color:#64748b;padding:0 16mm;display:flex;'
            f'font-family:Helvetica,Arial,sans-serif"><span>{made}</span><span style="margin-left:auto">'
            'Page <span class="pageNumber"></span> of <span class="totalPages"></span></span></div>')


async def to_pdf(title, md, subtitle="", question="", note=None):
    from app.agents import browser
    if not browser.available():
        raise ExportError("PDF needs Google Chrome (or Chromium, Edge, Brave) on this Mac. "
                          "Use Print instead, or install Chrome.")
    s = browser.Session("export-" + uuid.uuid4().hex[:8])
    try:
        await s.start()
        tree = await s.send("Page.getFrameTree")
        await s.send("Page.setDocumentContent", {"frameId": tree["frameTree"]["frame"]["id"],
                                                 "html": page_html(title, md, subtitle, footer=False, question=question, note=note)})
        res = await s.send("Page.printToPDF", {
            "printBackground": True, "preferCSSPageSize": True, "displayHeaderFooter": True,
            "headerTemplate": "<span></span>", "footerTemplate": pdf_footer(md),
            "marginTop": 0.6, "marginBottom": 0.7, "marginLeft": 0.6, "marginRight": 0.6}, timeout=60)
        return base64.b64decode(res["data"])
    except browser.BrowserError as exc:
        raise ExportError(f"The browser could not make the PDF: {exc}")
    finally:
        await s.close()


# ---- Word (.docx) ----------------------------------------------------------------------------

def logo_png(size=128):
    """The DashX mark as a PNG (Word shows PNG everywhere), drawn here so no
    image library is needed: gradient rounded square with a white X."""
    def lerp(a, b, t):
        return a + (b - a) * t
    c1, c2 = (0x3b, 0x82, 0xf6), (0x6d, 0x5e, 0xf6)
    rx, sc = 15 / 64 * size, size / 64
    w = 8 * sc / 2
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            # rounded-rectangle coverage
            dx = max(rx - px, 0, px - (size - rx))
            dy = max(rx - py, 0, py - (size - rx))
            d = (dx * dx + dy * dy) ** 0.5 - rx if (dx and dy) else -1
            alpha = max(0.0, min(1.0, 0.5 - d)) if (dx and dy) else 1.0
            t = (px + py) / (2 * size)
            col = [lerp(c1[k], c2[k], t) for k in range(3)]
            # the X: two capped strokes from (21,21) to (43,43) and (43,21) to (21,43)
            u, v = px / sc, py / sc
            best = 99.0
            for (ax, ay, bx, by) in ((21, 21, 43, 43), (43, 21, 21, 43)):
                vx, vy = bx - ax, by - ay
                tt = max(0.0, min(1.0, ((u - ax) * vx + (v - ay) * vy) / (vx * vx + vy * vy)))
                best = min(best, ((u - ax - tt * vx) ** 2 + (v - ay - tt * vy) ** 2) ** 0.5)
            white = max(0.0, min(1.0, (w / sc - best) * sc + 0.5))
            col = [lerp(c, 255, white) for c in col]
            raw += bytes([int(col[0]), int(col[1]), int(col[2]), int(alpha * 255)])

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def _x(text):
    return html.escape(text or "", quote=False)


class _Doc:
    def __init__(self):
        self.links = {}          # url -> rId
        self.nums = []           # numbering instances: "bullet" | "decimal"

    def link_id(self, url):
        if url not in self.links:
            self.links[url] = f"rIdL{len(self.links) + 1}"
        return self.links[url]

    def runs(self, text, base=frozenset()):
        out = []
        for t, st, link in inline(text, frozenset(base)):
            props = ""
            if "b" in st:
                props += "<w:b/>"
            if "i" in st:
                props += "<w:i/>"
            if "code" in st:
                props += '<w:rFonts w:ascii="Menlo" w:hAnsi="Menlo" w:cs="Menlo"/><w:sz w:val="18"/><w:shd w:val="clear" w:color="auto" w:fill="F1F5F9"/>'
            if link:
                props += '<w:rStyle w:val="Hyperlink"/>'
            run = f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{_x(t)}</w:t></w:r>'
            if link:
                run = f'<w:hyperlink r:id="{self.link_id(link)}" w:history="1">{run}</w:hyperlink>'
            out.append(run)
        return "".join(out)

    def para(self, text, style=None, extra="", base=frozenset()):
        ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + extra
        return f"<w:p><w:pPr>{ppr}</w:pPr>{self.runs(text, base)}</w:p>"

    def num(self, kind):
        self.nums.append(kind)
        return len(self.nums)

    def body(self, title, md, subtitle, question="", note=None):
        when = datetime.now().astimezone().strftime("%d %B %Y, %H:%M")
        out = [self.para(title, "Title"),
               self.para(" · ".join(x for x in (subtitle, when) if x), "Subtitle")]
        q = " ".join((question or "").split())
        if q and q != title:
            out.append('<w:p><w:pPr><w:pStyle w:val="Question"/></w:pPr><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">'
                       f'Question: </w:t></w:r><w:r><w:t xml:space="preserve">{_x(q)}</w:t></w:r></w:p>')
        self._note = note if has_sources(md) else None
        for b in blocks(md):
            kind = b[0]
            if kind == "h":
                out.append(self.para(b[2], f"Heading{min(b[1], 4)}"))
            elif kind == "p":
                out.append(self.para(b[1]))
            elif kind == "quote":
                out.append(self.para(b[1], "Quote"))
            elif kind == "hr":
                out.append('<w:p><w:pPr><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="CBD5E1"/>'
                           "</w:pBdr></w:pPr></w:p>")
            elif kind == "code":
                for line in (b[1].split("\n") or [""]):
                    out.append('<w:p><w:pPr><w:pStyle w:val="Code"/></w:pPr><w:r><w:t xml:space="preserve">'
                               f"{_x(line)}</w:t></w:r></w:p>")
            elif kind == "list":
                ids = {}
                for level, item_ordered, text in b[2]:
                    kind_l = "decimal" if (item_ordered if level else b[1]) else "bullet"
                    if (level, kind_l) not in ids:
                        ids[(level, kind_l)] = self.num(kind_l)
                    out.append(self.para(text, "ListParagraph",
                                         f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{ids[(level, kind_l)]}"/></w:numPr>'))
            elif kind == "table":
                out.append(self.table(b[1], b[2]))
        if self._note:
            out.append('<w:p><w:pPr><w:pStyle w:val="About"/><w:pBdr><w:top w:val="single" w:sz="6" w:space="6" '
                       'w:color="CBD5E1"/></w:pBdr><w:spacing w:before="360"/></w:pPr><w:r><w:rPr><w:b/><w:color w:val="1E3A8A"/>'
                       f'<w:sz w:val="19"/></w:rPr><w:t>{ABOUT_TITLE}</w:t></w:r></w:p>')
            if self._note.get("line"):
                out.append(self.para(self._note["line"], "About", base={"b"}))
            out.append(self.para(ABOUT.replace("dashxtech.com", "[dashxtech.com](https://dashxtech.com)"), "About"))
        return "".join(out)

    def table(self, head, rows):
        n = max(1, len(head))
        # column widths follow the longest text in each column (A4 text width = 9638 twips)
        longest = [max([len(head[k]) if k < len(head) else 0] + [len(r[k]) if k < len(r) else 0 for r in rows])
                   for k in range(n)]
        share = [min(max(x, 6), 60) for x in longest]
        widths = [max(900, int(9638 * x / sum(share))) for x in share]
        grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)

        def cell(text, header, w):
            shade = '<w:shd w:val="clear" w:color="auto" w:fill="EEF2FF"/>' if header else ""
            return (f'<w:tc><w:tcPr><w:tcW w:w="{w}" w:type="dxa"/>{shade}</w:tcPr>'
                    + self.para(text, "TableText", base={"b"} if header else frozenset()) + "</w:tc>")
        trs = ['<w:tr><w:trPr><w:tblHeader/></w:trPr>'
               + "".join(cell(c, True, w) for c, w in zip((head + [""] * n)[:n], widths)) + "</w:tr>"]
        for r in rows:
            trs.append("<w:tr><w:trPr><w:cantSplit/></w:trPr>"
                       + "".join(cell(c, False, w) for c, w in zip((r + [""] * n)[:n], widths)) + "</w:tr>")
        return ('<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="5000" w:type="pct"/>'
                '<w:tblLayout w:type="autofit"/></w:tblPr>'
                f"<w:tblGrid>{grid}</w:tblGrid>{''.join(trs)}</w:tbl><w:p/>")


NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"')

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {NS}>
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/>
<w:color w:val="1E293B"/><w:sz w:val="21"/><w:szCs w:val="21"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="100" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:pPr><w:spacing w:before="120" w:after="40"/></w:pPr><w:rPr><w:b/><w:color w:val="0F172A"/><w:sz w:val="40"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/>
<w:pPr><w:spacing w:after="240"/></w:pPr><w:rPr><w:color w:val="64748B"/><w:sz w:val="18"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:pPr><w:keepNext/><w:spacing w:before="320" w:after="100"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:color w:val="0F172A"/><w:sz w:val="30"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:pPr><w:keepNext/><w:spacing w:before="260" w:after="80"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:color w:val="1E3A8A"/><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:pPr><w:keepNext/><w:spacing w:before="200" w:after="60"/><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:color w:val="1E3A8A"/><w:sz w:val="23"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading4"><w:name w:val="heading 4"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>
<w:pPr><w:keepNext/><w:spacing w:before="160" w:after="40"/><w:outlineLvl w:val="3"/></w:pPr><w:rPr><w:b/><w:sz w:val="21"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/>
<w:pPr><w:spacing w:after="40"/><w:ind w:left="720"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/><w:basedOn w:val="Normal"/>
<w:pPr><w:pBdr><w:left w:val="single" w:sz="18" w:space="8" w:color="4F6EF7"/></w:pBdr><w:ind w:left="240"/></w:pPr><w:rPr><w:color w:val="475569"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Code"><w:name w:val="Code"/><w:basedOn w:val="Normal"/>
<w:pPr><w:shd w:val="clear" w:color="auto" w:fill="F1F5F9"/><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>
<w:rPr><w:rFonts w:ascii="Menlo" w:hAnsi="Menlo" w:cs="Menlo"/><w:sz w:val="17"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="TableText"><w:name w:val="Table Text"/><w:basedOn w:val="Normal"/>
<w:pPr><w:spacing w:before="40" w:after="40" w:line="240" w:lineRule="auto"/></w:pPr><w:rPr><w:sz w:val="19"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Question"><w:name w:val="Question"/><w:basedOn w:val="Normal"/>
<w:pPr><w:shd w:val="clear" w:color="auto" w:fill="F8FAFC"/><w:spacing w:after="200"/></w:pPr><w:rPr><w:color w:val="64748B"/><w:sz w:val="18"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="About"><w:name w:val="About"/><w:basedOn w:val="Normal"/>
<w:pPr><w:keepNext/><w:spacing w:after="40"/></w:pPr><w:rPr><w:color w:val="475569"/><w:sz w:val="17"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Brand"><w:name w:val="Brand"/><w:basedOn w:val="Normal"/>
<w:pPr><w:spacing w:after="0"/></w:pPr><w:rPr><w:sz w:val="17"/><w:color w:val="64748B"/></w:rPr></w:style>
<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/><w:rPr><w:color w:val="2563EB"/><w:u w:val="single"/></w:rPr></w:style>
<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>
<w:top w:val="single" w:sz="4" w:color="CBD5E1"/><w:left w:val="single" w:sz="4" w:color="CBD5E1"/>
<w:bottom w:val="single" w:sz="4" w:color="CBD5E1"/><w:right w:val="single" w:sz="4" w:color="CBD5E1"/>
<w:insideH w:val="single" w:sz="4" w:color="CBD5E1"/><w:insideV w:val="single" w:sz="4" w:color="CBD5E1"/>
</w:tblBorders><w:tblCellMar><w:left w:w="100" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr></w:style>
</w:styles>"""


def _numbering(kinds):
    def abstract(aid, fmt):
        lv = []
        for lvl in range(5):
            text = "•◦▪•◦"[lvl] if fmt == "bullet" else f"%{lvl + 1}."
            lv.append(f'<w:lvl w:ilvl="{lvl}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/>'
                      f'<w:lvlText w:val="{text}"/><w:lvlJc w:val="left"/>'
                      f'<w:pPr><w:ind w:left="{720 + 360 * lvl}" w:hanging="360"/></w:pPr></w:lvl>')
        return f'<w:abstractNum w:abstractNumId="{aid}">{"".join(lv)}</w:abstractNum>'
    nums = "".join(
        f'<w:num w:numId="{i}"><w:abstractNumId w:val="{0 if k == "bullet" else 1}"/>'
        + ('<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride>' if k == "decimal" else "")
        + "</w:num>" for i, k in enumerate(kinds, 1))
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering {NS}>'
            f'{abstract(0, "bullet")}{abstract(1, "decimal")}{nums}</w:numbering>')


def _header_xml():
    size = 457200          # 0.5 inch in EMU
    drawing = (f'<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{size}" cy="{size}"/>'
               '<wp:docPr id="1" name="DashX logo"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
               '<pic:pic><pic:nvPicPr><pic:cNvPr id="1" name="dashx.png"/><pic:cNvPicPr/></pic:nvPicPr>'
               '<pic:blipFill><a:blip r:embed="rIdLogo"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
               f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{size}" cy="{size}"/></a:xfrm>'
               '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic>'
               "</wp:inline></w:drawing></w:r>")
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:hdr {NS}>'
            '<w:tbl><w:tblPr><w:tblW w:w="5000" w:type="pct"/><w:tblBorders><w:bottom w:val="single" w:sz="12" w:color="4F6EF7"/>'
            '</w:tblBorders><w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid><w:gridCol w:w="900"/><w:gridCol w:w="6238"/><w:gridCol w:w="2500"/></w:tblGrid>'
            f'<w:tr><w:tc><w:tcPr><w:tcW w:w="900" w:type="dxa"/><w:vAlign w:val="center"/></w:tcPr><w:p><w:pPr><w:spacing w:after="60"/></w:pPr>{drawing}</w:p></w:tc>'
            '<w:tc><w:tcPr><w:tcW w:w="6238" w:type="dxa"/><w:vAlign w:val="center"/></w:tcPr>'
            f'<w:p><w:pPr><w:spacing w:after="0"/></w:pPr><w:r><w:rPr><w:b/><w:color w:val="0F172A"/><w:sz w:val="24"/></w:rPr><w:t>{_x(PRODUCT)}</w:t></w:r></w:p>'
            f'<w:p><w:pPr><w:pStyle w:val="Brand"/></w:pPr><w:r><w:t>{_x(TAGLINE)}</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:tcPr><w:tcW w:w="2500" w:type="dxa"/><w:vAlign w:val="center"/></w:tcPr>'
            '<w:p><w:pPr><w:jc w:val="right"/><w:spacing w:after="0"/></w:pPr><w:hyperlink r:id="rIdSite" w:history="1">'
            f'<w:r><w:rPr><w:rStyle w:val="Hyperlink"/><w:b/><w:sz w:val="19"/></w:rPr><w:t>{SITE}</w:t></w:r></w:hyperlink></w:p></w:tc>'
            '</w:tr></w:tbl><w:p><w:pPr><w:spacing w:after="0"/></w:pPr></w:p></w:hdr>')


def _footer_xml(sourced=True):
    field = lambda code: (f'<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> {code} </w:instrText></w:r>'
                          '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>')
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {NS}>'
            '<w:p><w:pPr><w:pStyle w:val="Brand"/><w:pBdr><w:top w:val="single" w:sz="4" w:space="4" w:color="E2E8F0"/></w:pBdr>'
            '<w:tabs><w:tab w:val="right" w:pos="9638"/></w:tabs></w:pPr>'
            + (f'<w:r><w:t xml:space="preserve">{_x(GENERATED)} · </w:t></w:r>'
               f'<w:hyperlink r:id="rIdSite" w:history="1"><w:r><w:rPr><w:rStyle w:val="Hyperlink"/></w:rPr><w:t>{SITE}</w:t></w:r></w:hyperlink>'
               if sourced else "") +
            '<w:r><w:tab/><w:t xml:space="preserve">Page </w:t></w:r>' + field("PAGE")
            + '<w:r><w:t xml:space="preserve"> of </w:t></w:r>' + field("NUMPAGES") + "</w:p></w:ftr>")


def to_docx(title, md, subtitle="", question="", note=None):
    d = _Doc()
    body = d.body(title, md, subtitle, question, note)
    sect = ('<w:sectPr><w:headerReference w:type="default" r:id="rIdHdr"/><w:footerReference w:type="default" r:id="rIdFtr"/>'
            '<w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1300" w:right="1134" w:bottom="1200" w:left="1134" '
            'w:header="500" w:footer="500" w:gutter="0"/></w:sectPr>')
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {NS}><w:body>'
                f"{body}{sect}</w:body></w:document>")
    hl = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
    rels = "".join(f'<Relationship Id="{rid}" Type="{hl}" Target="{_x(url).replace(chr(34), "&quot;")}" TargetMode="External"/>'
                   for url, rid in d.links.items())
    base = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    doc_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rIdStyles" Type="{base}/styles" Target="styles.xml"/>'
                f'<Relationship Id="rIdNum" Type="{base}/numbering" Target="numbering.xml"/>'
                f'<Relationship Id="rIdHdr" Type="{base}/header" Target="header1.xml"/>'
                f'<Relationship Id="rIdFtr" Type="{base}/footer" Target="footer1.xml"/>'
                f"{rels}</Relationships>")
    part_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="rIdLogo" Type="{base}/image" Target="media/dashx.png"/>'
                 f'<Relationship Id="rIdSite" Type="{hl}" Target="{URL}" TargetMode="External"/>'
                 "</Relationships>")
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
          '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
          '<Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
          '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
          '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
          "</Types>")
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                 '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                 "</Relationships>")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    core = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f"<dc:title>{_x(title)}</dc:title><dc:creator>{_x(PRODUCT)}</dc:creator>"
            + (f"<dc:description>{_x(GENERATED)} · {SITE}</dc:description>" if has_sources(md) else "") +
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created></cp:coreProperties>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("docProps/core.xml", core)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", STYLES)
        z.writestr("word/numbering.xml", _numbering(d.nums or ["bullet"]))
        z.writestr("word/header1.xml", _header_xml())
        z.writestr("word/footer1.xml", _footer_xml(has_sources(md)))
        z.writestr("word/_rels/document.xml.rels", doc_rels)
        z.writestr("word/_rels/header1.xml.rels", part_rels)
        z.writestr("word/_rels/footer1.xml.rels", part_rels)
        z.writestr("word/media/dashx.png", _LOGO())
    return buf.getvalue()


_logo_cache = {}


def _LOGO():
    if "png" not in _logo_cache:
        _logo_cache["png"] = logo_png()
    return _logo_cache["png"]


# ---- API ---------------------------------------------------------------------------------------

def filename(title, ext):
    base = " ".join(re.sub(r"[^\w\- ]+", "", title or "", flags=re.UNICODE).split())[:60].strip() or "Answer"
    return f"{base} - Mac Local AI OS.{ext}"


router = APIRouter(tags=["export"], dependencies=[Depends(authorize)])


class ExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: str = Field(pattern=r"^(pdf|docx|html|md)$")
    title: str = Field(default="", max_length=300)
    # the user's full question: shown under the title; the title itself is made clean
    question: str = Field(default="", max_length=20_000)
    subtitle: str = Field(default="", max_length=300)
    markdown: str = Field(min_length=1, max_length=2_000_000)


class ExportSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dashx_note: bool | None = None


@router.get("/api/v1/export/settings")
async def get_export_settings():
    return settings()


@router.put("/api/v1/export/settings")
async def put_export_settings(body: ExportSettings):
    return save_settings({k: v for k, v in body.model_dump().items() if v is not None})


TYPES = {"pdf": "application/pdf", "md": "text/markdown; charset=utf-8", "html": "text/html; charset=utf-8",
         "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


@router.post("/api/v1/export")
async def export(body: ExportBody):
    question = body.question.strip() or body.title.strip()
    if body.format == "md":                 # the text as it is; no model names it
        title, md = tidy_title(question) or "Answer", body.markdown
    else:
        title, md = await make_title(question, body.markdown)
    note = {"line": topic_line(question, md)} if settings()["dashx_note"] else None
    try:
        if body.format == "pdf":
            data = await to_pdf(title, md, body.subtitle, question, note)
        elif body.format == "md":
            data = markdown_file(md).encode()
        elif body.format == "docx":
            data = to_docx(title, md, body.subtitle, question, note)
        else:
            data = page_html(title, md, body.subtitle, question=question, note=note).encode()
    except ExportError as exc:
        raise HTTPException(503, str(exc))
    name = filename(title, body.format)
    from urllib.parse import quote
    return Response(data, media_type=TYPES[body.format], headers={
        "Content-Disposition": f"attachment; filename=\"export.{body.format}\"; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "no-store"})
