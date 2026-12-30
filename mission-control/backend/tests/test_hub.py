"""172: Hub stage - explainable routing, Model Router API, draft tools,
tool library, sub-agent limit, Gemini connection type."""
import json

import pytest

from tests.test_agents import agents, run, submit, task  # noqa: F401
from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import drafts, tools
from app.services import router as r
from app.services import router_api


@pytest.fixture
def route_files(tmp_path, monkeypatch):
    monkeypatch.setattr(r, "SETTINGS_FILE", tmp_path / "router-settings.json")
    monkeypatch.setattr(r, "LOG_FILE", tmp_path / "router-log.jsonl")
    return tmp_path


TEXTS = [
    "hello, how are you?",
    "write an email to my landlord about the heating",
    "what is the latest PAN-OS release and its CVEs?",
    "fix this python function: def f(x): return x+",
    "```py\n" + "x = 1\n" * 900 + "```\n```js\nlet y\n```",
    "my password=hunter2222 please check the config",
]
AVAIL = [
    {"splash": True, "claude_code": True, "codex": True},
    {"splash": False, "claude_code": True, "codex": True},
    {"splash": True, "codex": True},
    {"splash": False, "codex": True},
    {"splash": False, "conn:ollama": True, "claude_code": True},
]


def test_default_explain_matches_legacy_rules(route_files):
    for text in TEXTS:
        for avail in AVAIL:
            local = [p for p in avail if p.startswith("conn:")]
            legacy = r.choose(text, avail, local)
            res = r.explain(text, avail, local)
            if res["mode"] == "quick":
                # Quick web research prefers an engine with its own web search
                native = next((p for p in ("claude_code", "codex") if avail.get(p)), None)
                assert res["chosen"] == (native or (legacy and legacy.provider)) and res["web"]
                continue
            assert res["chosen"] == (legacy.provider if legacy else None), (text, avail)
            if legacy:
                assert res["reason"] == legacy.reason
                eligible = [c["fit"] for c in res["candidates"] if c["eligible"]]
                top = res["candidates"][0]
                assert top["id"] == res["chosen"] and top["fit"] == max(eligible)


def test_sensitive_blocks_cloud_and_classifies(route_files):
    res = r.explain("token: abcdefghijkl123", {"splash": True, "claude_code": True,
                                               "conn:openai": True}, cloud_ids=["conn:openai"])
    assert res["chosen"] == "splash" and res["sensitive"]
    cloud = {c["id"]: c for c in res["candidates"]}
    assert cloud["claude_code"]["fit"] == 0 and not cloud["claude_code"]["eligible"]
    assert "private data" in cloud["conn:openai"]["note"]
    assert r.classify("write a blog post about Macs")[0] == "writing"
    assert r.classify("latest news on CVE-2024-3400")[0] == "research"
    assert r.classify("hi")[0] == "chat"


def test_rules_prefer_local_off_and_cloud(route_files):
    avail = {"splash": True, "claude_code": True, "codex": True, "conn:gem": True}
    s = r.load_settings()
    s["preferences"]["code"] = "claude_code"
    res = r.explain("debug this python error", avail, settings=s, cloud_ids=["conn:gem"])
    assert res["chosen"] == "claude_code" and res["reason"].startswith("your rule")
    s = r.load_settings()
    s["prefer_local"] = False
    res = r.explain("write a cover letter", avail, settings=s, cloud_ids=["conn:gem"])
    assert res["chosen"] == "claude_code"  # cloud API skipped: allow_cloud_auto off
    gem = next(c for c in res["candidates"] if c["id"] == "conn:gem")
    assert not gem["eligible"] and "paid API" in gem["note"]
    s["allow_cloud_auto"] = True
    s["preferences"]["research"] = "conn:gem"
    res = r.explain("latest Mac news", avail, settings=s, cloud_ids=["conn:gem"])
    assert res["chosen"] == "conn:gem"
    # a rule pointing at an engine that is down falls back to normal routing
    res = r.explain("latest Mac news", {**avail, "conn:gem": False}, settings=s,
                    cloud_ids=["conn:gem"])
    assert res["chosen"] != "conn:gem"


def test_suggest_mode():
    assert r.suggest_mode("hi there")[0] == "chat"
    mode, why = r.suggest_mode("draft an email to Anna and look up the latest prices")
    assert mode == "agent" and len(why) >= 2


def test_router_api_and_log(client, route_files, monkeypatch):  # noqa: F811
    client.app.include_router(router_api.router)
    res = client.post("/api/v1/ai/route", headers=HEADERS,
                      json={"text": "hello my api_key=abcdef123456"}).json()
    assert res["chosen"] == "splash" and res["sensitive"]
    got = client.get("/api/v1/router/settings", headers=HEADERS).json()
    assert got["settings"]["prefer_local"] is True
    assert any(e["id"] == "splash" for e in got["engines"])
    # a tool that is not on this Mac is "not installed", not "not working"
    from app.providers.cli import CLI_PROVIDERS
    monkeypatch.setattr(CLI_PROVIDERS["grok"], "path", lambda: None)
    got = client.get("/api/v1/router/settings", headers=HEADERS).json()
    installed = {e["id"]: e["installed"] for e in got["engines"]}
    assert installed["grok"] is False and installed["splash"] is True
    bad = client.put("/api/v1/router/settings", headers=HEADERS,
                     json={"preferences": {"code": "rm -rf"}})
    assert bad.status_code == 422
    bad = client.put("/api/v1/router/settings", headers=HEADERS,
                     json={"preferences": {"cooking": "splash"}})
    assert bad.status_code == 422
    ok = client.put("/api/v1/router/settings", headers=HEADERS,
                    json={"prefer_local": True, "preferences": {"code": "codex"}})
    assert ok.json()["settings"]["preferences"]["code"] == "codex"
    assert r.load_settings()["preferences"]["writing"] == "auto"

    # an auto chat is logged without the prompt text
    resp = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "auto", "messages": [{"role": "user", "content": "tell me a joke"}]})
    assert resp.status_code == 200
    assert "event: route" in resp.text and '"candidates"' in resp.text
    log = (route_files / "router-log.jsonl").read_text()
    assert "joke" not in log
    d = client.get("/api/v1/router/decisions", headers=HEADERS).json()
    assert d["decisions"][0]["chosen"] == "splash" and d["summary"]["local"] >= 1


def test_draft_tools_wait_for_ok_and_can_be_edited(agents, tmp_path, monkeypatch):  # noqa: F811
    c, script, runtime, _ = agents
    monkeypatch.setattr(drafts, "DRAFTS_FILE", tmp_path / "drafts.json")
    writer = next(a for a in c.get("/api/v1/agents", headers=HEADERS).json()["agents"]
                  if a["id"] == "writer")
    assert "draft_email" in writer["tools"]
    for mode in ("all", "dangerous", "none"):
        assert tools.needs_approval({"approval_mode": mode}, "draft_email", {"body": "x"})
    script.replies["writer"] = [
        {"tool": "draft_email", "args": {"to": "anna@example.com", "subject": "Hi",
                                         "body": "Draft one"}},
        {"final": "Draft ready."},
    ]
    tid = submit(c, "writer", "Email Anna")
    run(runtime)
    assert task(c, tid)["status"] == "waiting_approval"
    assert drafts.load() == []
    a = c.get("/api/v1/agents/approvals", headers=HEADERS).json()["approvals"][0]
    bad = c.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS,
                 json={"decision": "approve", "args": {"body": ""}})
    assert bad.status_code == 422
    ok = c.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS,
                json={"decision": "approve", "args": {"to": "anna@example.com",
                                                      "subject": "Hello", "body": "Edited"}})
    assert ok.status_code == 200
    run(runtime)
    assert task(c, tid)["status"] == "completed"
    saved = c.get("/api/v1/agents/drafts", headers=HEADERS).json()["drafts"]
    assert saved[0]["body"] == "Edited" and saved[0]["subject"] == "Hello"
    did = saved[0]["id"]
    assert c.post(f"/api/v1/agents/drafts/{did}", headers=HEADERS,
                  json={"status": "used"}).json()["status"] == "used"
    assert c.delete(f"/api/v1/agents/drafts/{did}", headers=HEADERS).status_code == 200
    assert c.delete(f"/api/v1/agents/drafts/{did}", headers=HEADERS).status_code == 404


def test_only_drafts_are_editable(agents):  # noqa: F811
    c, script, runtime, _ = agents
    script.replies["developer"] = [
        {"tool": "write_file", "args": {"path": "a.txt", "content": "hi"}}, {"final": "ok"}]
    submit(c, "developer", "write")
    run(runtime)
    a = c.get("/api/v1/agents/approvals", headers=HEADERS).json()["approvals"][0]
    r2 = c.post(f"/api/v1/agents/approvals/{a['id']}", headers=HEADERS,
                json={"decision": "approve", "args": {"path": "/etc/x", "content": "y"}})
    assert r2.status_code == 422


def test_tool_library_and_sub_agent_limit(agents):  # noqa: F811
    c, script, runtime, _ = agents
    lib = c.get("/api/v1/agents/tools", headers=HEADERS).json()
    by = {t["name"]: t for t in lib["tools"]}
    assert by["draft_post"]["category"] == "Drafts" and by["draft_post"]["asks_first"]
    assert "Supervisor" in by["delegate"]["used_by"]
    assert all(t["category"] != "Other" and t["summary"] for t in lib["tools"])
    body = {"name": "Inbox helper", "tools": ["delegate", "read_file"], "max_children": 1,
            "kind": "supervisor"}
    made = c.post("/api/v1/agents", headers=HEADERS, json=body)
    assert made.status_code == 201, made.text
    aid = made.json()["id"]
    assert made.json()["max_children"] == 1
    script.replies[aid] = [
        {"tool": "delegate", "args": {"assignments": [
            {"agent": "research", "task": "a"}, {"agent": "writer", "task": "b"}]}},
        {"final": "alone"},
    ]
    tid = submit(c, aid, "do two things")
    run(runtime)
    t = task(c, tid)
    assert t["status"] == "completed" and not t.get("children")
    last = [m for x, m in script.seen if x == aid][-1]
    assert "at most 1 agent" in last[-1]["content"]


def test_gemini_connection_type():
    from app.providers.http_api import ADAPTERS, DEFAULT_URLS, OpenAICompatProvider
    assert ADAPTERS["gemini"] is OpenAICompatProvider
    assert DEFAULT_URLS["gemini"].startswith("https://generativelanguage.googleapis.com/")


def test_supervisor_moves_to_claude_code_opus(tmp_path, monkeypatch):
    import json as _json
    from app.agents import defaults as d
    from app.agents import runtime as rt
    from app.agents import store as st
    from app.providers.cli import CLI_PROVIDERS
    monkeypatch.setattr(st, "DB_PATH", tmp_path / "agents.sqlite3")
    # fresh install without the Claude CLI: Supervisor starts on the local model
    monkeypatch.setattr(CLI_PROVIDERS["claude_code"], "available", lambda: False)
    rt.seed_defaults()
    sup = st.get_agent("supervisor")
    assert sup["provider"] == "splash" and not sup["model"]
    assert "pentest" in sup["instructions"] and "CVE" not in d.SUPERVISOR
    st.close()
    # an older install: old default text, saved before this change
    db = tmp_path / "old"
    db.mkdir()
    monkeypatch.setattr(st, "DB_PATH", db / "agents.sqlite3")
    done = [m for m, _ in rt.MIGRATIONS if m != "172-supervisor-opus"]
    (db / "agents-migrations.json").write_text(_json.dumps(done))
    rt.seed_defaults()
    a = st.get_agent("supervisor")
    st.save_agent({**a, "provider": "splash", "model": None,
                   "instructions": d.OLD_SUPERVISOR + d.COMMON,
                   "description": d.OLD_SUPERVISOR_DESCRIPTION})
    (db / "agents-migrations.json").write_text(_json.dumps(done))
    rt.seed_defaults()
    a = st.get_agent("supervisor")
    assert a["provider"] == "claude_code" and a["model"] == "claude-opus-5-5"
    assert a["instructions"] == d.SUPERVISOR + d.COMMON
    assert a["description"] == d.SUPERVISOR_DESCRIPTION
    # the user's own text is kept
    st.save_agent({**a, "instructions": "my own rules"})
    (db / "agents-migrations.json").write_text(_json.dumps(done))
    rt.seed_defaults()
    assert st.get_agent("supervisor")["instructions"] == "my own rules"
    st.close()


def test_claude_code_passes_model():
    from app.providers.cli import CLI_PROVIDERS
    cc = CLI_PROVIDERS["claude_code"]
    cmd = cc.command("claude", "claude-opus-5-5", "sys", "/tmp")
    assert cmd[cmd.index("--model") + 1] == "claude-opus-5-5"
    assert "claude-opus-5-5" in cc.models_list


def test_cli_model_lists_come_from_the_cli_files(tmp_path, monkeypatch):
    import asyncio
    import json as _json
    from app.providers.cli import CLI_PROVIDERS
    codex = tmp_path / "codex"
    codex.mkdir()
    (codex / "config.toml").write_text('model = "gpt-5.5-codex"\n')
    (codex / "models_cache.json").write_text(_json.dumps({"models": [
        {"slug": "gpt-5.5", "priority": 2}, {"slug": "gpt-5.5-codex", "priority": 1},
        {"slug": "secret-internal", "visibility": "hide"}, {"slug": "bad slug!"}]}))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    ids = [m["id"] for m in asyncio.run(CLI_PROVIDERS["codex"].models())]
    assert ids == ["default", "gpt-5.5-codex", "gpt-5.5"]
    claude = tmp_path / "claude"
    claude.mkdir()
    (claude / "settings.json").write_text(_json.dumps({"model": "claude-opus-5-5[1m]"}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    ms = asyncio.run(CLI_PROVIDERS["claude_code"].models())
    names = {m["id"]: m["name"] for m in ms}
    assert names["claude-opus-5-5"] == "Opus 5.5" and "claude-opus-5-5[1m]" in names


def test_live_questions_search_the_web_first(client, route_files, monkeypatch, fake):  # noqa: F811
    from app.agents import intel
    from app.services import live
    assert r.classify("sprawdz ktora jest godzina teraz w warszawie i jaka jest pogoda")[0] == "live"
    assert r.classify("what's the weather in Berlin tomorrow?")[0] == "live"
    assert r.classify("fix this python function error")[0] == "code"
    assert r.classify("hello, how are you?")[0] == "chat"
    res = r.explain("jaka jest pogoda w Warszawie?", {"splash": True, "claude_code": True})
    assert res["chosen"] == "splash" and res["web"]
    assert not r.explain("pogoda token: abcdefghijkl123", {"splash": True})["web"]
    assert r.suggest_mode("what is the weather today")[0] == "chat"

    async def fake_search(q, limit=8, settings=None):
        assert "pogoda" in q
        return {"provider": "searxng", "fallback": None, "results": [
            {"title": "Pogoda Warszawa", "url": "https://example.com/w", "snippet": "3°C, cloudy"}]}
    monkeypatch.setattr(intel, "search", fake_search)

    async def no_page(url, chars=None):
        return ""
    monkeypatch.setattr(live, "_page", no_page)
    with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
            "provider": "auto", "messages": [{"role": "user", "content": "jaka jest pogoda w Warszawie?"}],
            "stream": True}) as resp:
        body = "".join(resp.iter_text())
    assert resp.status_code == 200, body
    assert "event: research" in body and "Searching: jaka jest pogoda" in body
    assert "event: web" in body and '"query"' in body and '"provider": "searxng"' in body
    assert "event: sources" in body and "https://example.com/w" in body
    assert any("You check web search results" in q["messages"][0]["content"] for q in fake.requests)
    sent = fake.requests[-1]["messages"][0]["content"]
    assert "Current time for the user" in sent and "Europe/Warsaw" in sent and "3°C, cloudy" in sent and "[1] Pogoda Warszawa" in sent


def test_hub_answer_is_saved_with_route_and_sources(client, route_files, monkeypatch, fake):  # noqa: F811
    from app.agents import intel
    from app.services import live

    async def fake_search(q, limit=8, settings=None):
        return {"provider": "searxng", "fallback": None, "results": [
            {"title": "News", "url": "https://example.com/n", "snippet": "today"}]}
    monkeypatch.setattr(intel, "search", fake_search)

    async def no_page(url, chars=None):
        return ""
    monkeypatch.setattr(live, "_page", no_page)
    conv = client.post("/api/v1/ai/conversations", headers=HEADERS,
                       json={"model": "auto", "title": "weather"}).json()
    with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
            "provider": "auto", "conversation_id": conv["id"], "stream": True,
            "messages": [{"role": "user", "content": "what is the weather today?"}]}) as resp:
        "".join(resp.iter_text())
    msgs = client.get(f"/api/v1/ai/conversations/{conv['id']}", headers=HEADERS).json()["messages"]
    stats = msgs[-1]["stats"]
    assert stats["route"]["provider"] == "splash" and stats["route"]["web"]["results"] == 1
    assert stats["sources"][0]["source"] == "https://example.com/n"


def test_clock_computes_times_for_named_places(tmp_path, monkeypatch):
    from datetime import datetime, timezone as tzu
    from app.services import clock
    monkeypatch.setattr(clock, "FILE", tmp_path / "time.json")
    monkeypatch.setenv("TZ", "America/Chicago")
    found = dict((z, l) for l, z in clock.zones_in("sprawdz ktora jest godzina teraz w warszawie"))
    assert "Europe/Warsaw" in found
    assert "America/New_York" in [z for _, z in clock.zones_in("time in New York and Tokyo?")]
    assert "Asia/Tokyo" in [z for _, z in clock.zones_in("time in New York and Tokyo?")]
    assert clock.zones_in("napisz krótki program w pythonie") == []

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 17, 5, 21, tzinfo=tzu.utc).astimezone(tz) if tz else datetime(2026, 12, 17, 5, 21)
    monkeypatch.setattr(clock, "datetime", Fixed)
    text = clock.context("ktora godzina w Warszawie?")
    assert "Wednesday, 16 December 2026, 23:21 (America/Chicago, CST, UTC-06:00)" in text
    assert "Thursday, 17 December 2026, 06:21 (Europe/Warsaw, CET, UTC+01:00)" in text
    clock.save("Europe/Warsaw")
    assert "for the user: Thursday, 17 December 2026, 06:21 (Europe/Warsaw" in clock.context("")
    import pytest as _p
    with _p.raises(Exception):
        clock.save("Mars/Olympus")


def test_website_asks_go_to_an_agent_with_site_check(agents, monkeypatch):  # noqa: F811
    import httpx
    from app.agents import sitecheck
    assert r.suggest_mode("sprawdz strone dashxtech.com i powiedz co jest nie tak")[0] == "agent"
    assert r.explain("look at example.com", {"splash": True})["agent"] == "supervisor"
    assert r.suggest_mode("debug this python function, it throws an exception")[0] == "agent"
    assert r.suggest_mode("hi, how are you?")[0] == "chat"
    assert r.suggest_mode("jaka jest pogoda w Warszawie?")[0] == "chat"
    assert r.explain("hi", {"splash": True})["agent"] is None
    on = {**r.load_settings(), "always_supervisor": True}
    mode, why = r.suggest_mode("hi", on)
    assert mode == "agent" and why[0].startswith("you set")

    def handler(req):
        if req.url.scheme == "http":
            return httpx.Response(301, headers={"location": "https://example.com/"})
        if req.url.path == "/":
            return httpx.Response(200, headers={"content-type": "text/html", "server": "nginx",
                                                "strict-transport-security": "max-age=1",
                                                "set-cookie": "sid=1; Path=/"},
                                  text='<html lang="en"><title>Example</title><h1>Hi</h1><img src="a.png">'
                                       '<script src="/assets/index-abc.js"></script></html>')
        if req.url.path == "/assets/index-abc.js.map":
            return httpx.Response(200, text='{"version":3,"mappings":"AAAA"}')
        return httpx.Response(404)
    monkeypatch.setattr(sitecheck, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(sitecheck, "_public", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(sitecheck, "_cert", lambda host: {"ok": True, "issuer": "Let's Encrypt", "expires": "2027-01-01",
                                                          "days_left": 15, "tls": "TLSv1.3", "names": ["example.com"]})
    c, script, runtime, _ = agents
    research = next(a for a in c.get("/api/v1/agents", headers=HEADERS).json()["agents"] if a["id"] == "research")
    assert "site_check" in research["tools"]
    script.replies["research"] = [{"tool": "site_check", "args": {"url": "example.com"}}, {"final": "Report"}]
    tid = submit(c, "research", "what is wrong with example.com?")
    run(runtime)
    t = task(c, tid)
    assert t["status"] == "completed", t
    out = json.dumps(t)
    for want in ("http:// redirects to https://: True", "MISSING: content-security-policy", "server: nginx",
                 "sid (not Secure)", "1 without alt text", "Vite", "EXPOSED at https://example.com/assets/index-abc.js.map",
                 "robots.txt: HTTP 404"):
        assert want in out, want


def test_always_supervisor_setting_survives_router_page_saves(client, route_files):  # noqa: F811
    client.app.include_router(router_api.router)
    s = client.get("/api/v1/router/settings", headers=HEADERS).json()["settings"]
    assert s["always_supervisor"] is False
    client.put("/api/v1/router/settings", headers=HEADERS, json={**s, "always_supervisor": True})
    s2 = {k: v for k, v in s.items() if k != "always_supervisor"}
    out = client.put("/api/v1/router/settings", headers=HEADERS, json=s2).json()["settings"]
    assert out["always_supervisor"] is True
    assert client.post("/api/v1/ai/route", headers=HEADERS, json={"text": "hello"}).json()["mode"] == "agent"


def test_engine_picked_by_hand_gets_live_data(client, route_files, monkeypatch, fake):  # noqa: F811
    from app.agents import intel
    from app.services import live

    async def fake_search(q, limit=8, settings=None):
        return {"provider": "searxng", "fallback": None, "results": [
            {"title": "Weather Cedar Rapids", "url": "https://example.com/h", "snippet": "-3°C, snow"}]}
    monkeypatch.setattr(intel, "search", fake_search)

    async def no_page(url, chars=None):
        return ""
    monkeypatch.setattr(live, "_page", no_page)
    with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
            "provider": "splash", "stream": True,
            "messages": [{"role": "user", "content": "jaka jest pogoda w Cedar Rapids jutro?"}]}) as resp:
        body = "".join(resp.iter_text())
    assert resp.status_code == 200, body
    assert "event: research" in body and "https://example.com/h" in body
    assert "-3°C, snow" in fake.requests[-1]["messages"][0]["content"]


def test_research_security_reviewer_get_more_steps_and_source_rules(tmp_path, monkeypatch):
    import json as _json
    from app.agents import defaults as d
    from app.agents import runtime as rt
    from app.agents import store as st
    monkeypatch.setattr(st, "DB_PATH", tmp_path / "agents.sqlite3")
    rt.seed_defaults()
    assert st.get_agent("research")["max_steps"] == 30 and "Accuracy first" in st.get_agent("research")["instructions"]
    # an older install: 20 steps and the text from before
    done = [m for m, _ in rt.MIGRATIONS if m != "177-sources"]
    for aid in ("research", "security", "reviewer"):
        a = st.get_agent(aid)
        st.save_agent({**a, "max_steps": 20,
                       "instructions": a["instructions"].replace(d.SOURCE_RULE, "").replace(d.REVIEW_RULE, "")})
    a = st.get_agent("security")
    st.save_agent({**a, "max_steps": 50, "instructions": "my own rules"})
    (tmp_path / "agents-migrations.json").write_text(_json.dumps(done))
    rt.seed_defaults()
    r, s, v = (st.get_agent(x) for x in ("research", "security", "reviewer"))
    assert r["max_steps"] == 30 and d.SOURCE_RULE in r["instructions"]
    assert v["max_steps"] == 12 and d.REVIEW_RULE in v["instructions"]
    assert s["max_steps"] == 50 and s["instructions"] == "my own rules"   # the user's choices stay
    st.close()


def test_quick_mode_uses_the_cli_web_tools(client, route_files, monkeypatch, fake):  # noqa: F811
    from app.providers.cli import CLI_PROVIDERS, delta
    cc, codex = CLI_PROVIDERS["claude_code"], CLI_PROVIDERS["codex"]
    # research asks: Quick (one Claude Code run) unless Deep or real work
    assert r.suggest_mode("what are the latest VMware CVEs this month?")[0] == "quick"
    assert r.suggest_mode("what are the latest VMware CVEs this month?", deep=True)[0] == "agent"
    assert r.suggest_mode("look up the CVE and save it to a file in my folder")[0] == "agent"
    res = r.explain("what are the latest VMware CVEs?", {"splash": True, "claude_code": True, "codex": True})
    assert res["mode"] == "quick" and res["chosen"] == "claude_code" and res["web"]
    assert r.explain("latest CVEs token: abcdefghijkl123", {"splash": True, "claude_code": True})["chosen"] == "splash"
    # command: only web search/fetch, never shell or files
    cmd = cc.web_command(cc.command("claude", None, "sys", "/tmp"))
    assert cmd[cmd.index("--tools") + 1] == "WebSearch,WebFetch"
    assert cmd[cmd.index("--allowedTools") + 1] == "WebSearch,WebFetch" and "--strict-mcp-config" in cmd
    assert int(cmd[cmd.index("--max-turns") + 1]) > 1 and "Bash" not in " ".join(cmd)
    cx = codex.web_command(codex.command("codex", None, "sys", "/tmp"))
    assert cx[:4] == ["codex", "exec", "-c", 'web_search="live"'] and "read-only" in cx
    # translate: searches are shown as thinking, the answer comes from the result
    state = {"text": False, "usage": None, "cost": None, "error": None, "web": True}
    out = list(cc.translate({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "WebSearch", "input": {"query": "VMware CVE December"}}]}}, state))
    out += list(cc.translate({"type": "stream_event", "event": {"type": "content_block_delta",
                              "delta": {"type": "text_delta", "text": "Let me check."}}}, state))
    out += list(cc.translate({"type": "result", "result": "Final answer [1]", "usage": {}}, state))
    text = "".join(out)
    assert "Searching the web: VMware CVE December" in text and '"content": "Final answer [1]"' in text
    assert '"content": "Let me check."' not in text

    seen = {}

    async def fake_stream(messages, model, images=None, web=False):
        seen["web"], seen["system"] = web, messages[0]["content"]
        yield delta(reasoning="Searching the web: x\n")
        yield delta(content="Answer with https://nvd.nist.gov")
        yield "data: [DONE]"
    monkeypatch.setattr(cc, "stream", fake_stream)
    monkeypatch.setattr(cc, "available", lambda: True)

    async def no_search(*a, **k):
        raise AssertionError("Quick mode must not run our own web research")
    from app.agents import intel
    monkeypatch.setattr(intel, "search", no_search)
    with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
            "provider": "claude_code", "allow_sensitive": True,
            "messages": [{"role": "user", "content": "what are the latest VMware CVEs this month?"}],
            "stream": True}) as resp:
        body = "".join(resp.iter_text())
    assert resp.status_code == 200, body
    assert seen["web"] is True and "primary sources" in seen["system"]
    assert '"native": true' in body and "nvd.nist.gov" in body


def test_repeat_quick_question_gets_the_earlier_chat_answer(client, route_files, monkeypatch, fake):  # noqa: F811
    from app.providers.cli import CLI_PROVIDERS, delta
    cc = CLI_PROVIDERS["claude_code"]
    seen = []

    async def fake_stream(messages, model, images=None, web=False):
        seen.append(messages[0]["content"])
        yield delta(content="VMSA-2026-0012 has 13 CVEs" if len(seen) == 1 else "Updated: nothing new")
        yield "data: [DONE]"
    monkeypatch.setattr(cc, "stream", fake_stream)
    monkeypatch.setattr(cc, "available", lambda: True)

    def ask(text):
        conv = client.post("/api/v1/ai/conversations", headers=HEADERS, json={"model": "claude_code"}).json()
        with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
                "provider": "claude_code", "allow_sensitive": True, "conversation_id": conv["id"],
                "messages": [{"role": "user", "content": text}], "stream": True}) as resp:
            return "".join(resp.iter_text())
    first = ask("sprawdz mi dzisiejsze CVE dotyczace Vmware i daj szczegulowa odpowiedz")
    assert "event: reuse" not in first
    second = ask("sprawdz mi dzisiejsze CVE lub wczorajsze dotyczace Vmware i daj szczegulowa odpowiedz")
    assert "event: reuse" in second
    assert "VMSA-2026-0012 has 13 CVEs" in seen[-1] and "What's new since then" in seen[-1]
    runs = client.get("/api/v1/ai/quick-runs", headers=HEADERS).json()["runs"]
    assert len(runs) == 2 and runs[0]["answer"] == "Updated: nothing new" and runs[0]["engine"] == "Claude Code"
    assert runs[0]["question"].startswith("sprawdz mi dzisiejsze CVE lub") and runs[0]["reuse"]["id"]
    assert runs[1]["reuse"] is None and runs[0]["seconds"] is not None


def test_only_the_new_message_decides_the_task_type(client, route_files, fake, monkeypatch):  # noqa: F811
    """The Telegram prompt says "code" twice: questions sent there were taken for
    coding tasks and answered from memory, without the web search."""
    from app.services import live
    from app.services import telegram as tg
    from tests.test_gateway_persistence import new_conversation
    asked = []

    async def fake_ctx(question, first=1, judge=None, on_step=None, brief=False, earlier=None):
        asked.append((question, earlier))
        return None, [], {"query": question, "provider": "searxng", "results": 0, "steps": []}
    monkeypatch.setattr(live, "web_context", fake_ctx)
    cid = new_conversation(client)

    def say(text):
        with client.stream("POST", "/api/v1/ai/chat", headers=HEADERS, json={
                "provider": "auto", "conversation_id": cid, "system_prompt": tg.TG_PROMPT, "stream": True,
                "messages": [{"role": "user", "content": text}]}) as resp:
            "".join(resp.iter_text())
    say("sprawdz mi prosze PentAGI i powiedz cos o tym")
    say("Jaka jutro pogoda w Warszawie?")
    say("a w Chicago?")                                  # belongs to the weather question
    assert [q for q, _ in asked] == ["sprawdz mi prosze PentAGI i powiedz cos o tym",
                                     "Jaka jutro pogoda w Warszawie?", "a w Chicago?"]
    assert asked[2][1][-1] == "Jaka jutro pogoda w Warszawie?"
    say("dziękuję, to wszystko")                         # older messages do not start a search
    assert len(asked) == 3
    # private data anywhere in the text still keeps the ask on this Mac
    res = r.explain("token: abcdefghijkl123\npogoda", {"splash": True, "claude_code": True}, ask="pogoda")
    assert res["chosen"] == "splash" and res["sensitive"] and not res["web"]
