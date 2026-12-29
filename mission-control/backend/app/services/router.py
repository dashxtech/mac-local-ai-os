"""162H: provider routing for Ask AI.

Rules, in order:
1. Sensitive data (keys, passwords, tokens, private keys) never leaves the
   Mac: auto routing picks the local model, and an explicit cloud choice
   needs `allow_sensitive`.
2. If the local model is down, fall back to an installed CLI provider.
3. Heavy code work (long code, review/refactor requests) goes to
   Claude Code, then Codex, when installed.
4. Everything else stays local.
"""
import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone

from app.core.config import DATA_DIR

SENSITIVE_PATTERNS = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("OpenAI style key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("Slack token", re.compile(r"\bxox[abpors]-[A-Za-z0-9-]{10,}")),
    ("password", re.compile(
        r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|token)\s*[:=]\s*\S{6,}")),
    ("Cisco secret", re.compile(
        r"(?im)^\s*(enable secret|username \S+ (secret|password)|"
        r"snmp-server community)\s+(?:\d{1,2}\s+)?\S+")),
    ("Juniper secret", re.compile(r'(?i)encrypted-password\s+"?\$')),
]

CODE_HINTS = re.compile(
    r"(?i)\b(refactor|code review|review (this|my) code|debug|stack ?trace|"
    r"traceback|unit tests?|pull request|implement|function|class)\b"
)


@dataclass
class Route:
    provider: str
    reason: str


def sensitive_findings(text):
    # A masked value ([[SECRET_1]] etc.) is not a secret any more.
    return sorted({name for name, rx in SENSITIVE_PATTERNS
                   if any("[[" not in m.group(0) for m in rx.finditer(text))})


def looks_like_heavy_code(text):
    fences = text.count("```")
    return (fences >= 2 and len(text) > 4000) or (
        bool(CODE_HINTS.search(text)) and len(text) > 12000
    )


def choose(text, available, local_fallbacks=()):
    """available: dict provider_id -> bool (installed / reachable).

    local_fallbacks: other local providers (LAN/loopback connections),
    used before the cloud when Splash is down.
    """
    findings = sensitive_findings(text)
    local_up = [p for p in local_fallbacks if available.get(p)]

    if findings:
        if available.get("splash"):
            return Route("splash", "sensitive data stays local: "
                         + ", ".join(findings))
        if local_up:
            return Route(local_up[0], "sensitive data stays local: "
                         + ", ".join(findings))
        return None

    if not available.get("splash"):
        if local_up:
            return Route(local_up[0], "Splash unavailable, other local model")
        for pid in ("claude_code", "codex", "antigravity", "grok"):
            if available.get(pid):
                return Route(pid, "local model unavailable")
        return None

    if looks_like_heavy_code(text):
        for pid in ("claude_code", "codex"):
            if available.get(pid):
                return Route(pid, "large code task")

    return Route("splash", "default: local model")


# ---- 172: explainable routing (fit scores, task type, your rules) -----------

SETTINGS_FILE = DATA_DIR / "router-settings.json"
LOG_FILE = DATA_DIR / "router-log.jsonl"
LOG_KEEP = 500
_log_lock = threading.Lock()

CATEGORIES = {
    "chat": "Chat & questions",
    "live": "Live info (time, weather, news)",
    "writing": "Writing",
    "code": "Code",
    "research": "Research & current facts",
}
WEB_CATEGORIES = ("live", "research")
DEFAULT_SETTINGS = {
    # Local first: the Mac model answers unless a rule or a large code
    # task says otherwise. Off = the best fit wins.
    "prefer_local": True,
    # Cloud API connections (OpenAI, Anthropic, Gemini ...) cost money per
    # token, so auto routing only uses them when this is on.
    "allow_cloud_auto": False,
    # Per task type: "auto" or a provider id ("splash", "claude_code", ...).
    "preferences": {k: "auto" for k in CATEGORIES},
    # Hub: every ask becomes a Supervisor job (off = only real tasks do).
    "always_supervisor": False,
}

WRITING_HINTS = re.compile(
    r"(?i)\b(write|rewrite|draft|email|e-mail|letter|post|tweet|article|blog|essay|"
    r"summar(y|ise|ize)|translate|proofread|tone|caption|newsletter|copy)\b")
RESEARCH_HINTS = re.compile(
    r"(?i)\b(latest|today|this week|news|current(ly)?|price|cve|vulnerabilit(y|ies)|"
    r"advisor(y|ies)|release notes?|search (the )?web|look up|find out|compare|research|"
    r"sources?|cite)\b")
# Needs data from right now: the answer gets a live web search first.
# English plus Polish word stems (Polish words change their endings).
LIVE_HINTS = re.compile(
    r"(?i)\b(what time|time (is it|in|now)|time zone now|weather|temperature|forecast|rain(ing)?|"
    r"snow(ing)?|news|headlines|today|tonight|tomorrow|right now|this (week|morning|evening)|"
    r"exchange rate|stock price|price of|how much is|score|results? of the|who won|"
    r"latest version|current version|open now|traffic|"
    r"godzin\w*|zegar\w*|pogod\w*|temperatur\w*|prognoz\w*|deszcz\w*|śnieg\w*|"
    r"wiadomośc\w*|wiadomosc\w*|dzisiaj|dziś|dzis|jutro|teraz|aktualn\w*|obecn\w*|"
    r"kurs\w*|notowa\w*|wynik\w*|najnowsz\w*|ile kosztuj\w*|cen[aęy]\w*|"
    r"sprawd[zź]|sprawdzisz|wyszukaj|poszukaj)\b")
CODE_WORDS = re.compile(
    r"(?i)\b(code|python|javascript|typescript|swift|bash|script|regex|sql|api|bug|"
    r"compile|error|exception|refactor|debug|function|class|repo|git|unit tests?)\b")
# A website or link in the ask: a chat model cannot open it, an agent can.
URL_RX = re.compile(
    r"(?i)\bhttps?://[^\s]+|\b(?:[a-z0-9-]+\.)+(?:com|pl|net|org|io|dev|ai|app|co|tech|tools|eu|de|uk|"
    r"us|info|biz|xyz|cloud|site|online|store|shop|me|tv|gov|edu)\b(?:/[^\s]*)?")
SECURITY_WORDS = re.compile(
    r"(?i)\b(secur\w*|bezpiecz\w*|vulnerab\w*|podatn\w*|pentest\w*|audit\w*|audyt\w*|"
    r"headers?|nagłówk\w*|naglowk\w*|ssl|tls|cert\w*|hack\w*|exploit\w*|cve)\b")
AGENT_HINTS = [
    ("names a website: an agent opens it with web tools", URL_RX),
    ("needs fresh facts from the web", re.compile(
        r"(?i)\b(cve|advisor(y|ies)|search (the )?web|look up|find out|"
        r"check (the )?(price|status|version)|release notes?)\b")),
    ("works with files or commands", re.compile(
        r"(?i)\b(create (a )?file|save (it )?(to|as)|folder|directory|run (the )?(command|script|tests?)|"
        r"repo(sitory)?|commit|ssh|install)\b")),
    ("several steps or teammates", re.compile(
        r"(?i)\b(delegate|team|agents?|supervisor|step by step|and then|every (day|morning|week))\b")),
    ("prepares a draft for your OK", re.compile(
        r"(?i)\b(draft|send (an? )?(email|e-mail|message|dm|post)|reply to|post (it|this) on)\b")),
]

# How well each engine family fits each task type (0-100), before rules.
BASE_FIT = {
    "local":       {"chat": 88, "live": 82, "writing": 78, "code": 66, "research": 62},
    "claude_code": {"chat": 60, "live": 66, "writing": 90, "code": 88, "research": 72},
    "codex":       {"chat": 55, "live": 58, "writing": 70, "code": 86, "research": 64},
    "antigravity": {"chat": 60, "live": 66, "writing": 82, "code": 86, "research": 78},
    "grok":        {"chat": 58, "live": 58, "writing": 72, "code": 84, "research": 62},
    "cloud":       {"chat": 76, "live": 78, "writing": 86, "code": 80, "research": 80},
}
LOCAL_BONUS = 25
HEAVY_CODE_FIT = {"claude_code": 100, "codex": 96, "antigravity": 92, "grok": 90}
STRENGTHS = {
    "local": "runs on your own hardware: private and free",
    "claude_code": "strong writer and coder, uses your Claude plan",
    "codex": "strong coder, uses your ChatGPT plan",
    "antigravity": "Google's agent CLI, uses your Google account (AI Pro / Ultra)",
    "grok": "xAI's coding CLI, uses your Grok account (SuperGrok)",
    "cloud": "cloud API, paid per token",
}


def now():
    return datetime.now(timezone.utc).isoformat()


def load_settings():
    data = {}
    try:
        data = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        pass
    out = json.loads(json.dumps(DEFAULT_SETTINGS))
    if isinstance(data, dict):
        for k in ("prefer_local", "allow_cloud_auto", "always_supervisor"):
            if isinstance(data.get(k), bool):
                out[k] = data[k]
        prefs = data.get("preferences")
        if isinstance(prefs, dict):
            for k in CATEGORIES:
                v = prefs.get(k)
                if isinstance(v, str) and v:
                    out["preferences"][k] = v[:60]
    return out


def save_settings(settings):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=1))
    os.replace(tmp, SETTINGS_FILE)
    return load_settings()


def classify(text):
    """Task type + the signals that decided it (shown to the user)."""
    t = text or ""
    if looks_like_heavy_code(t):
        return "code", ["large code task"]
    scores = {
        "live": len(LIVE_HINTS.findall(t)),
        "code": len(CODE_WORDS.findall(t)) + (3 if "```" in t else 0),
        "writing": len(WRITING_HINTS.findall(t)),
        "research": len(RESEARCH_HINTS.findall(t)),
    }
    best = max(scores, key=lambda k: scores[k])
    if scores[best] == 0:
        return "chat", ["short question or conversation"]
    if scores["live"] and scores["live"] >= max(scores["code"], scores["writing"], scores["research"]):
        best = "live"
    label = {"code": "mentions code", "writing": "asks for writing",
             "research": "needs current facts",
             "live": "needs live data: searches the web first"}[best]
    return best, [label]


QUICK_LABELS = ("needs fresh facts from the web",)
NATIVE_WEB = ("claude_code", "codex")


def suggest_mode(text, settings=None, category=None, deep=False):
    """Auto mode: simple chat is answered in place. Questions that only need
    fresh facts (research, CVEs, a website) go to Quick: one Claude Code or
    Codex run that searches and reads the web itself, about 1-2 minutes.
    Real work (files, commands, code, drafts, several steps) and anything
    with Deep on go to the Supervisor, who plans and hands parts to the agents."""
    t = text or ""
    hits = [label for label, rx in AGENT_HINTS if rx.search(t)]
    category = category or classify(t)[0]
    work = [h for h in hits if h not in QUICK_LABELS]
    lookup = [h for h in hits if h in QUICK_LABELS]
    if category == "code" and not work:
        work.append("a coding task: the Developer agent can run and test it")
    if category == "research" and not lookup:
        lookup.append("a research task")
    if SECURITY_WORDS.search(t) and len(t.split()) > 3 and not (work or lookup):
        lookup.append("a security question")
    if (settings or {}).get("always_supervisor"):
        return "agent", ["you set: always send asks to the Supervisor"] + work + lookup
    if work:
        return "agent", work + lookup
    if lookup and deep:
        return "agent", ["Deep is on: the team researches and a Reviewer checks"] + lookup
    if lookup:
        return "quick", lookup
    return "chat", []


def family(pid, local_ids):
    if pid == "splash" or pid in local_ids:
        return "local"
    if pid in ("claude_code", "codex", "antigravity", "grok"):
        return pid
    return "cloud"


def explain(text, available, local_fallbacks=(), settings=None, names=None,
            cloud_ids=(), deep=False, ask=None):
    """Score every engine for this ask and pick one.

    text: everything the engine will get (scanned for private data).
    ask: the user's own new message, which alone decides the task type; the
    system prompt ("avoid long code") and older messages must not.

    available: provider id -> usable now (installed / reachable / allowed).
    local_fallbacks: other local providers (Ollama, LM Studio, nodes).
    cloud_ids: paid API connections; only chosen when allow_cloud_auto is on.
    Returns a dict with category, signals, sensitive findings, candidates
    (each with a fit score and a short note), the chosen provider and why.
    """
    settings = settings or load_settings()
    names = names or {}
    local_ids = set(local_fallbacks)
    ask = text if ask is None else ask
    category, signals = classify(ask)
    findings = sensitive_findings(text or "")
    heavy = looks_like_heavy_code(text or "")
    pids = list(dict.fromkeys(["splash", "claude_code", "codex", "antigravity", "grok", *local_fallbacks,
                                *cloud_ids, *available]))

    cands = []
    for pid in pids:
        fam = family(pid, local_ids)
        fit = BASE_FIT[fam][category]
        if heavy and pid in HEAVY_CODE_FIT:
            fit = HEAVY_CODE_FIT[pid]
        if fam == "local":
            if settings["prefer_local"]:
                fit += LOCAL_BONUS
            if pid != "splash":
                fit -= 8
        note = STRENGTHS[fam]
        eligible = bool(available.get(pid))
        if not eligible:
            note = "not available right now"
        if findings and fam != "local":
            fit, eligible, note = 0, False, "blocked: private data stays on your Mac"
        if fam == "cloud" and not settings["allow_cloud_auto"] and eligible:
            eligible, note = False, "paid API: auto routing skips it (see Model Router)"
        cands.append({"id": pid, "name": names.get(pid, pid), "family": fam,
                      "fit": max(0, min(100, fit)), "available": bool(available.get(pid)),
                      "eligible": eligible, "note": note})

    chosen, reason, rule = None, "", None
    pref = settings["preferences"].get(category, "auto")
    by_id = {c["id"]: c for c in cands}
    if pref != "auto" and by_id.get(pref, {}).get("eligible"):
        chosen = pref
        rule = f"{CATEGORIES[category]} → {names.get(pref, pref)}"
        reason = "your rule: " + rule
    elif settings["prefer_local"] and not settings["allow_cloud_auto"]:
        legacy = choose(text, {k: v for k, v in available.items() if k not in cloud_ids},
                        local_fallbacks)
        if legacy is not None:
            chosen, reason = legacy.provider, legacy.reason
    else:
        pool = [c for c in cands if c["eligible"]]
        if findings:
            pool = [c for c in pool if c["family"] == "local"]
        if pool:
            best = max(pool, key=lambda c: c["fit"])
            chosen = best["id"]
            reason = ("sensitive data stays local: " + ", ".join(findings)) if findings \
                else f"best fit for {CATEGORIES[category].lower()}"

    mode, mode_reasons = suggest_mode(ask, settings, category, deep)
    if mode == "quick" and pref == "auto" and not findings:
        # Quick: an engine that searches and reads the web itself in one run
        quick = next((pid for pid in NATIVE_WEB if by_id.get(pid, {}).get("eligible")), None)
        if quick:
            chosen = quick
            reason = f"quick web research: {names.get(quick, quick)} searches and reads the web itself"

    if chosen:
        # The pick is shown on top; its score is never below a skipped engine.
        top = max([c["fit"] for c in cands if c["eligible"]] or [0])
        c = by_id[chosen]
        c["fit"] = max(c["fit"], top)
        c["chosen"] = True
    cands.sort(key=lambda c: (not c.get("chosen"), not c["eligible"], -c["fit"]))
    return {"category": category, "category_label": CATEGORIES[category],
            "signals": signals, "sensitive": findings, "candidates": cands,
            "chosen": chosen, "chosen_name": names.get(chosen, chosen) if chosen else None,
            "reason": reason or "no engine is available", "rule": rule,
            "mode": mode, "mode_reasons": mode_reasons,
            "agent": "supervisor" if mode == "agent" else None,
            # live / research questions get a web search before the answer
            # (never when private data was found: the search words would leak)
            "web": (category in WEB_CATEGORIES or mode == "quick") and not findings}


def log_decision(result, source="ask"):
    """Keeps the last decisions for the Model Router page. The prompt text is
    never stored, only its type, the pick and the scores."""
    entry = {"at": now(), "source": source, "category": result["category"],
             "chosen": result["chosen"], "chosen_name": result.get("chosen_name"),
             "reason": result["reason"], "sensitive": bool(result["sensitive"]),
             "local": next((c["family"] == "local" for c in result["candidates"]
                            if c["id"] == result["chosen"]), False),
             "fits": {c["id"]: c["fit"] for c in result["candidates"][:6]}}
    with _log_lock:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a") as f:
            f.write(json.dumps(entry) + "\n")
        try:
            lines = LOG_FILE.read_text().splitlines()
            if len(lines) > LOG_KEEP + 100:
                tmp = LOG_FILE.with_suffix(".tmp")
                tmp.write_text("\n".join(lines[-LOG_KEEP:]) + "\n")
                os.replace(tmp, LOG_FILE)
        except OSError:
            pass
    return entry


def decisions(limit=50):
    try:
        lines = LOG_FILE.read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
        if len(out) >= limit:
            break
    return out
