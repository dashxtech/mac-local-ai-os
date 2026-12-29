"""Secret masking: before text leaves this Mac for a cloud model (Claude
Code, Codex, Antigravity, paid APIs), secrets and company data are replaced by
stable placeholders such as [[SECRET_1]], [[IP_3]] or [[TERM_2]]. The answer
is mapped back on the Mac, so configs keep their real values while the cloud
never sees them. Local engines get the text unchanged.

Only counts are logged, never the values. The map lives in memory for one
chat turn or one agent task.
"""
import ipaddress
import json
import os
import re
import threading
from collections import Counter

from app.core.config import DATA_DIR

FILE = DATA_DIR / "masking-settings.json"
CATEGORIES = {
    "secrets": "Passwords, API keys and tokens",
    "network": "Network device secrets (Cisco, Juniper, Palo Alto, SNMP, VPN keys)",
    "keys": "Private keys and certificates' keys",
    "ips": "Internal IP addresses",
    "emails": "Email addresses",
    "hosts": "Internal host names (.local, .lan, .corp, .internal and your domains)",
    "terms": "Your own words (company names, customers, domains)",
    "finance": "Bank accounts (IBAN) and payment card numbers (checksum verified)",
    "ids": "ID numbers: PESEL, NIP, US SSN (checksum verified)",
    "phones": "Phone numbers",
    "custom": "Your own patterns (rules below)",
    "people": "People, addresses and customers found by the local model (smart check)",
}
DEFAULTS = {"enabled": True,
            "categories": {"secrets": True, "network": True, "keys": True, "ips": False,
                           "emails": False, "hosts": False, "terms": True, "finance": True,
                           "ids": True, "phones": False, "custom": True, "people": False},
            "terms": [], "agents_off": [], "rules": [],
            # review: show what goes to the cloud before sending (off | found | always)
            "review": "off",
            # smart check: on failure nothing is sent (fail closed) unless this is off
            "fail_closed": True}
LABEL = {"secrets": "SECRET", "network": "SECRET", "keys": "PRIVATE_KEY", "ips": "IP",
         "emails": "EMAIL", "hosts": "HOST", "terms": "TERM", "finance": "ACCOUNT", "ids": "ID",
         "phones": "PHONE", "custom": "CUSTOM", "people": "NAME"}
PLACEHOLDER = re.compile(r"\[\[(SECRET|PRIVATE_KEY|IP|EMAIL|HOST|TERM|ACCOUNT|ID|PHONE|CUSTOM|NAME)_(\d{1,5})\]\]")
REVIEW = ("off", "found", "always")
MAX_RULES = 50
_lock = threading.Lock()

NOTE = ("Values written like [[SECRET_1]], [[IP_2]] or [[TERM_3]] are masked placeholders for "
        "private data. Keep them exactly as written (same brackets and number) wherever the "
        "value belongs; never guess or invent the real values.")


def load():
    try:
        data = json.loads(FILE.read_text())
    except (OSError, ValueError):
        data = {}
    out = {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}
    out["categories"] = {**DEFAULTS["categories"], **{k: bool(v) for k, v in (data.get("categories") or {}).items()
                                                      if k in CATEGORIES}}
    out["terms"] = [str(t).strip()[:200] for t in out.get("terms") or [] if str(t).strip()][:500]
    out["agents_off"] = [str(a) for a in out.get("agents_off") or []][:200]
    out["rules"] = [r for r in (clean_rule(x) for x in out.get("rules") or []) if r][:MAX_RULES]
    out["review"] = out["review"] if out.get("review") in REVIEW else "off"
    out["fail_closed"] = bool(out.get("fail_closed", True))
    return out


def clean_rule(r):
    """A user rule {name, pattern, enabled}; None when it is not a usable regex."""
    if not isinstance(r, dict):
        return None
    pattern = str(r.get("pattern") or "")
    if not pattern or len(pattern) > 300:
        return None
    try:
        rx = re.compile(pattern)
    except re.error:
        return None
    if rx.search("") is not None and rx.fullmatch("") is not None:
        return None          # matches empty text: would mask everywhere
    return {"name": str(r.get("name") or "Rule")[:60], "pattern": pattern, "enabled": bool(r.get("enabled", True))}


def check_rule(pattern):
    """Error text for a rule pattern, or None when it is fine."""
    if not pattern or len(pattern) > 300:
        return "Patterns are 1 to 300 characters"
    try:
        rx = re.compile(pattern)
    except re.error as exc:
        return f"Not a valid pattern: {exc}"
    if rx.fullmatch("") is not None:
        return "This pattern also matches empty text"
    return None


def save(data):
    cur = load()
    new = {"enabled": bool(data.get("enabled", cur["enabled"])),
           "categories": {**cur["categories"], **{k: bool(v) for k, v in (data.get("categories") or {}).items()
                                                  if k in CATEGORIES}},
           "terms": data.get("terms", cur["terms"]), "agents_off": data.get("agents_off", cur["agents_off"]),
           "rules": data.get("rules", cur["rules"]),
           "review": data.get("review", cur["review"]) if data.get("review", cur["review"]) in REVIEW else cur["review"],
           "fail_closed": bool(data.get("fail_closed", cur["fail_closed"]))}
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(new, indent=1))
    os.chmod(tmp, 0o600)        # company terms are private too
    os.replace(tmp, FILE)
    return load()


# ---- checksums (so ordinary numbers are not masked) ----------------------------------

def _digits(v):
    return re.sub(r"\D", "", v)


def luhn(v):
    d = _digits(v)
    if not 13 <= len(d) <= 19 or len(set(d)) == 1:
        return False
    total = 0
    for i, ch in enumerate(reversed(d)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def iban_ok(v):
    s = re.sub(r"\s", "", v).upper()
    if not 15 <= len(s) <= 34:
        return False
    num = "".join(str(int(c, 36)) for c in s[4:] + s[:4])
    return int(num) % 97 == 1


def pesel_ok(v):
    d = _digits(v)
    if len(d) != 11:
        return False
    w = [1, 3, 7, 9, 1, 3, 7, 9, 1, 3]
    month = int(d[2:4]) % 20
    return 1 <= month <= 12 and (10 - sum(int(a) * b for a, b in zip(d, w)) % 10) % 10 == int(d[10])


def nip_ok(v):
    d = _digits(v)
    if len(d) != 10:
        return False
    w = [6, 5, 7, 2, 3, 4, 5, 6, 7]
    c = sum(int(a) * b for a, b in zip(d, w)) % 11
    return c != 10 and c == int(d[9])


# ---- patterns: (category, regex, group holding the secret or 0 for the match[, check]) ------

V = r"""("[^"\n]{3,}"|'[^'\n]{3,}'|[^\s"'<>,;]{4,})"""
RULES = [
    ("keys", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----"), 0),
    ("secrets", re.compile(r"\b(?:sk-ant-[A-Za-z0-9_-]{20,}|sk-(?:proj-)?[A-Za-z0-9_-]{20,})"), 0),
    ("secrets", re.compile(r"\bAKIA[0-9A-Z]{16}\b|\bASIA[0-9A-Z]{16}\b"), 0),
    ("secrets", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b"), 0),
    ("secrets", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), 0),
    ("secrets", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), 0),
    ("secrets", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), 0),
    ("secrets", re.compile(r"(?i)\b(?:bearer|token)\s+([A-Za-z0-9._~+/-]{16,}=*)"), 1),
    ("secrets", re.compile(r"(?i)\b[a-z][a-z0-9+.-]{1,15}://[^\s:/@]+:([^\s@/]{3,})@"), 1),
    # Cisco / Juniper / Palo Alto / VPN / SNMP
    ("network", re.compile(r"(?im)\b(?:enable\s+secret|enable\s+password|secret|password)\s+(?:[0-9]\s+)?(\$[0-9a-z]+\$[^\s]+)"), 1),
    ("network", re.compile(r"(?im)^\s*(?:enable\s+(?:secret|password)|username\s+\S+(?:\s+privilege\s+\d+)?\s+(?:secret|password))\s+(?:[0-9]{1,2}\s+)?(\S+)"), 1),
    ("network", re.compile(r"(?im)\b(?:password|key)\s+7\s+([0-9A-F]{4,})\b"), 1),
    ("network", re.compile(r"(?im)\bsnmp-server\s+community\s+(\S+)"), 1),
    ("network", re.compile(r"(?im)\bsnmp-server\s+user\s+\S+\s+\S+\s+v3\s+auth\s+\S+\s+(\S+)(?:\s+priv\s+\S+(?:\s+\d+)?\s+(\S+))?"), 1),
    ("network", re.compile(r"(?im)\bcrypto\s+isakmp\s+key\s+(?:[0-9]\s+)?(\S+)"), 1),
    ("network", re.compile(r"(?im)\b(?:pre-shared-key|pre-shared-secret|psk|key-string|authentication-key|auth-key|"
                           r"md5\s+\d+\s+key|tacacs-server\s+key|radius-server\s+key|server-key|shared-secret)\s+(?:ascii-text\s+|[0-9]\s+)?" + V), 1),
    ("network", re.compile(r'"(\$9\$[^"\s]{4,})"|\b(\$9\$[^\s;"]{4,})'), 0),
    ("network", re.compile(r'(?i)\b(?:encrypted-password|plain-text-password-value)\s+"?([^";\s]{4,})"?'), 1),
    ("network", re.compile(r"(?im)\bcommunity\s+\"?([A-Za-z0-9_.!@#%^&*-]{3,})\"?\s+(?:authorization|ro\b|rw\b|clients|view)"), 1),
    ("network", re.compile(r"(?is)<(phash|password|key|pre-shared-key|secret|community|auth-password|priv-password|api-key)>\s*([^<\s][^<]{2,})\s*</\1>"), 2),
    # generic name = value secrets (config files, .env, YAML, JSON)
    ("secrets", re.compile(r"""(?i)(?<![A-Za-z0-9_])["']?(?:[A-Za-z0-9_.-]*(?:password|passwd|pwd|passphrase|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret|auth[_-]?key|credentials?))["']?\s*(?:=|:|=>)\s*""" + V), 1),
    ("finance", re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b"), 0, iban_ok),
    ("finance", re.compile(r"(?<![\d.-])(?:\d[ -]?){12,18}\d(?![\d-]|\.\d)"), 0, luhn),
    ("ids", re.compile(r"(?<![\d.-])\d{11}(?![\d-]|\.\d)"), 0, pesel_ok),
    ("ids", re.compile(r"(?<![\d.-])\d{3}-?\d{3}-?\d{2}-?\d{2}(?![\d-]|\.\d)|(?<![\d.-])\d{3}-\d{2}-\d{2}-\d{3}(?![\d-]|\.\d)"), 0, nip_ok),
    ("ids", re.compile(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"), 0),
    ("phones", re.compile(r"(?<![\w+])\+\d{1,3}[ .-]?(?:\(\d{1,4}\)[ .-]?)?\d{2,4}(?:[ .-]?\d{2,4}){1,3}(?![\w])"), 0),
    ("phones", re.compile(r"(?<![\w.+-])\d{3}[ -]\d{3}[ -]\d{3}(?![\w-]|\.\d)"), 0),
    ("emails", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), 0),
    ("hosts", re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:local|lan|corp|internal|intranet|home\.arpa|localdomain)\b", re.I), 0),
    ("ips", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?![\d.])"), 0),
]
SKIP_VALUES = re.compile(r"(?i)^(?:none|null|true|false|yes|no|required|optional|\*+|x+|changeme\?|<[^>]*>|\$\{[^}]*\}|\{\{[^}]*\}\}|\[\[[A-Z_]+_\d+\]\])$")


def private_ip(text):
    addr = text.split("/")[0]
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    # netmasks (255.x), wildcard masks (0.x), multicast and reserved ranges are not hosts
    if ip.is_loopback or ip.is_unspecified or ip.is_reserved or ip.is_multicast or addr.startswith("0."):
        return False
    return ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10")


class Masker:
    """One map per chat turn or agent task: the same value always gets the
    same placeholder, so the model still sees the structure."""

    def __init__(self, settings=None):
        self.s = settings or load()
        self.to_ph = {}
        self.to_val = {}
        self.n = Counter()
        self.counts = Counter()
        self.people = []        # from the smart check (local model), for this request only

    @property
    def active(self):
        return bool(self.s["enabled"])

    def total(self):
        return sum(self.counts.values())

    def _ph(self, cat, value):
        if value in self.to_ph:
            return self.to_ph[value]
        label = LABEL[cat]
        self.n[label] += 1
        ph = f"[[{label}_{self.n[label]}]]"
        self.to_ph[value] = ph
        self.to_val[ph] = value
        self.counts[cat] += 1
        return ph

    def add_people(self, names):
        for n in names or []:
            n = str(n).strip()
            if 3 <= len(n) <= 80 and n not in self.people and not PLACEHOLDER.search(n):
                self.people.append(n)

    def _words(self, text, cat, words):
        for term in sorted(words, key=len, reverse=True):
            if len(term) < 2:
                continue
            rx = re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", re.I)
            text = rx.sub(lambda m: m.group(0) if "[[" in m.group(0) else self._ph(cat, m.group(0)), text)
        return text

    def rules(self):
        cats = self.s["categories"]
        out = [r for r in RULES if cats.get(r[0])]
        if cats.get("custom"):
            for r in self.s.get("rules") or []:
                if r.get("enabled"):
                    try:
                        out.append(("custom", re.compile(r["pattern"]), 0))
                    except re.error:
                        continue
        return out

    def mask(self, text):
        if not self.active or not text or not isinstance(text, str):
            return text
        cats = self.s["categories"]
        if cats.get("terms"):
            text = self._words(text, "terms", self.s["terms"])
        if cats.get("people") and self.people:
            text = self._words(text, "people", self.people)
        for rule in self.rules():
            cat, rx, group = rule[:3]
            check = rule[3] if len(rule) > 3 else None

            def repl(m, cat=cat, group=group, check=check):
                if group == 0:
                    g = next((i for i in range(1, (m.lastindex or 0) + 1) if m.group(i)), 0)
                    value = m.group(g) if g and cat == "network" else m.group(0)
                    start, end = (m.start(g), m.end(g)) if g and cat == "network" else (m.start(), m.end())
                else:
                    value = m.group(group)
                    if value is None:
                        return m.group(0)
                    start, end = m.start(group), m.end(group)
                inner = value
                if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in "\"'":
                    inner = inner[1:-1]
                    start, end = start + 1, end - 1
                if SKIP_VALUES.match(inner) or PLACEHOLDER.fullmatch(inner) or "[[" in inner:
                    return m.group(0)
                if cat == "ips" and not private_ip(inner):
                    return m.group(0)
                if check is not None and not check(inner):
                    return m.group(0)
                if not inner.strip():
                    return m.group(0)
                whole = m.group(0)
                off = m.start()
                return whole[:start - off] + self._ph(cat, inner) + whole[end - off:]
            text = rx.sub(repl, text)
        return text

    def mask_messages(self, messages):
        out = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, str):
                c = self.mask(c)
            elif isinstance(c, list):
                c = [{**p, "text": self.mask(p["text"])} if isinstance(p, dict) and isinstance(p.get("text"), str) else p
                     for p in c]
            out.append({**m, "content": c})
        if self.total() and out:
            if out[0].get("role") == "system" and isinstance(out[0].get("content"), str):
                out[0] = {**out[0], "content": out[0]["content"] + "\n\n" + NOTE}
            else:
                out = [{"role": "system", "content": NOTE}, *out]
        return out

    def unmask(self, text):
        if not text or not self.to_val:
            return text
        return PLACEHOLDER.sub(lambda m: self.to_val.get(m.group(0), m.group(0)), text)

    def summary(self):
        return {"total": self.total(), "by_category": dict(self.counts)}

    def items(self):
        """What was masked, for the review shown on this Mac (never logged)."""
        cat_of = {}
        for ph in self.to_val:
            label = PLACEHOLDER.fullmatch(ph).group(1)
            cat_of[ph] = label
        return [{"placeholder": ph, "label": cat_of[ph], "value": v[:200]} for ph, v in self.to_val.items()]


class StreamUnmasker:
    """Unmasks streamed text; holds back a tail that may be half a placeholder."""

    def __init__(self, masker):
        self.m = masker
        self.buf = ""

    def feed(self, chunk):
        self.buf += chunk or ""
        cut = self.buf.rfind("[")
        if cut != -1 and "]]" not in self.buf[cut:] and len(self.buf) - cut < 24:
            # the last "[" might start "[[NAME_n]]": keep it (and a "[" before it)
            if cut > 0 and self.buf[cut - 1] == "[":
                cut -= 1
            out, self.buf = self.buf[:cut], self.buf[cut:]
        else:
            out, self.buf = self.buf, ""
        return self.m.unmask(out)

    def flush(self):
        out, self.buf = self.buf, ""
        return self.m.unmask(out)


MODES = ("default", "off", "full")


def settings_for(mode=None, agent_id=None):
    """Effective settings for one request. mode: "default" (global settings),
    "off" (no masking for this request) or "full" (also IPs and host names)."""
    s = load()
    if mode == "off" or not s["enabled"] or (mode != "full" and agent_id and agent_id in s["agents_off"]):
        return None
    if mode == "full":
        s = {**s, "categories": {**s["categories"], "ips": True, "hosts": True}}
    return s


def for_cloud(agent_id=None, mode=None):
    """A Masker when masking applies (setting on, agent not excluded, request
    not opted out); else None."""
    s = settings_for(mode, agent_id)
    return Masker(s) if s else None


# ---- smart check: a LOCAL model finds people, addresses and customers -------------

SMART_PROMPT = (
    "You protect privacy before text is sent to a cloud AI. List every personal name of a real person, "
    "postal/street address, and name of a customer or client company that appears in the text below. "
    "Copy each one exactly as written. Do not list technology, product or vendor names (Cisco, Python, AWS...), "
    "public figures in general knowledge questions, or placeholders like [[SECRET_1]]. "
    'Answer only with JSON: {"items": ["...", "..."]} and {"items": []} when there is nothing.')
SMART = None                 # tests: async fn(text) -> list of strings
SMART_LIMIT = 12_000
_smart_cache = {}


class SmartCheckFailed(Exception):
    pass


async def smart_scan(text):
    import asyncio
    import hashlib
    text = (text or "")[:SMART_LIMIT]
    if len(text.strip()) < 3:
        return []
    key = hashlib.sha256(text.encode()).hexdigest()
    if key in _smart_cache:
        return _smart_cache[key]
    if SMART is not None:
        found = await SMART(text)
    else:
        from app.services.ai_gateway import research_judge
        judge, release = await research_judge(None, None, False)
        if judge is None:
            raise SmartCheckFailed("no local model is ready")
        try:
            out = await asyncio.wait_for(judge([{"role": "system", "content": SMART_PROMPT},
                                                {"role": "user", "content": text}]), 60)
        except Exception as exc:  # noqa: BLE001
            raise SmartCheckFailed(str(exc) or exc.__class__.__name__) from exc
        finally:
            release()
        out = re.sub(r"(?s)<think>.*?</think>", "", out or "")
        m = re.search(r"\{.*\}", out, re.S)
        try:
            found = json.loads(m.group(0)).get("items") if m else None
        except ValueError:
            found = None
        if not isinstance(found, list):
            raise SmartCheckFailed("the local model gave no usable answer")
    names = []
    for n in found or []:
        n = str(n).strip()
        if 3 <= len(n) <= 80 and n.lower() in text.lower() and not PLACEHOLDER.search(n) and n not in names:
            names.append(n)
    if len(_smart_cache) > 200:
        _smart_cache.pop(next(iter(_smart_cache)))
    _smart_cache[key] = names
    return names


async def prepare(masker, text):
    """Runs the smart check for this request when it is on. Returns
    {"ran", "found"} or {"ran": False, "error"}; raises SmartCheckFailed when
    it could not run and fail-closed is on (then nothing may be sent)."""
    if masker is None or not masker.s["categories"].get("people"):
        return None
    try:
        names = await smart_scan(text)
    except SmartCheckFailed as exc:
        if masker.s.get("fail_closed", True):
            raise
        return {"ran": False, "error": str(exc)}
    masker.add_people(names)
    return {"ran": True, "found": len(names)}


# per agent task, so placeholders stay the same across all steps
_tasks = {}


def for_task(task_id, agent_id, mode=None):
    with _lock:
        if task_id in _tasks:
            return _tasks[task_id]
        m = for_cloud(agent_id, mode)
        if len(_tasks) > 200:
            _tasks.pop(next(iter(_tasks)))
        _tasks[task_id] = m
        return m


# ---- API (admin: the terms list is private) ----------------------------------

from fastapi import APIRouter, Depends, Request  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402

from app.services.model_operations import authorize  # noqa: E402

router = APIRouter(prefix="/api/v1/security/masking", tags=["masking"],
                   dependencies=[Depends(authorize)])


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    categories: dict[str, bool] | None = None
    terms: list[str] | None = Field(default=None, max_length=500)
    agents_off: list[str] | None = Field(default=None, max_length=200)
    rules: list[dict] | None = Field(default=None, max_length=MAX_RULES)
    review: str | None = Field(default=None, pattern=r"^(off|found|always)$")
    fail_closed: bool | None = None


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=200_000)
    mode: str = Field(default="default", pattern=r"^(default|off|full)$")
    smart: bool = False


@router.get("")
async def get_settings():
    return {**load(), "labels": CATEGORIES}


@router.put("")
async def put_settings(body: Body, request: Request):
    from fastapi import HTTPException
    from app.services import audit_log
    data = {k: v for k, v in body.model_dump().items() if v is not None}
    for r in data.get("rules") or []:
        err = check_rule(str(r.get("pattern") or ""))
        if err:
            raise HTTPException(422, f"{r.get('name') or 'Rule'}: {err}")
    out = save(data)
    # counts only: the terms themselves are private
    audit_log.record("security.masking", {"enabled": out["enabled"],
                                          "categories": [k for k, v in out["categories"].items() if v],
                                          "terms": len(out["terms"]), "agents_off": out["agents_off"],
                                          "rules": len(out["rules"]), "review": out["review"],
                                          "fail_closed": out["fail_closed"]})
    return {**out, "labels": CATEGORIES}


@router.post("/preview")
async def preview(body: PreviewBody):
    """Shows what a cloud model would receive. Nothing leaves the Mac."""
    s = settings_for(body.mode)
    if s is None:
        return {"text": body.text, "total": 0, "by_category": {}, "active": False}
    m = Masker(s)
    smart = None
    if body.smart:
        try:
            smart = await prepare(m, body.text)
        except SmartCheckFailed as exc:
            smart = {"ran": False, "error": str(exc)}
    return {"text": m.mask(body.text), **m.summary(), "items": m.items(), "smart": smart, "active": True}


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=400_000)
    provider: str = Field(max_length=200)
    mode: str = Field(default="default", pattern=r"^(default|off|full)$")


async def target(provider, text):
    """(provider id, name, is_local) for where a chat would go."""
    from app.services import ai_gateway as gw
    if provider == "auto":
        info = await gw.route_info(text)
        provider = info.get("chosen")
        if not provider:
            return None, "", True
    if provider == "splash":
        return provider, "Local model", True
    if provider in gw.CLI_PROVIDERS:
        return provider, gw.provider_label(provider), False
    p = gw.connection_store.get_provider(provider)
    return provider, gw.provider_label(provider), bool(p is None or p.local)


@router.post("/review")
async def review(body: ReviewBody):
    """Before a chat is sent from the app: where it goes and exactly what the
    cloud model would read. needed=True asks the app to show it first.
    Nothing leaves the Mac here."""
    pid, name, local = await target(body.provider, body.text)
    s = None if local else settings_for(body.mode)
    base = {"provider": pid, "provider_name": name, "cloud": not local, "review": load()["review"]}
    if s is None:
        return {**base, "active": False, "needed": (not local) and base["review"] == "always",
                "text": body.text, "total": 0, "by_category": {}, "items": [], "smart": None, "blocked": None}
    m = Masker(s)
    blocked = None
    try:
        smart = await prepare(m, body.text)
    except SmartCheckFailed as exc:
        smart, blocked = {"ran": False, "error": str(exc)}, (
            f"The privacy check could not run on this Mac ({exc}). Nothing will be sent to {name} "
            "until a local model is ready, or you turn off the smart check or fail-closed.")
    text = m.mask(body.text)
    needed = bool(blocked) or base["review"] == "always" or (base["review"] == "found" and m.total() > 0)
    return {**base, "active": True, "needed": needed, "text": text, **m.summary(), "items": m.items(),
            "smart": smart, "blocked": blocked}
