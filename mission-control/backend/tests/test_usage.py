"""Phase 9 (170): usage ledger, costs, budgets, subscriptions, marketplace."""
import base64
import json
import os
import time
from datetime import date

import pytest

from tests.test_gateway_persistence import HEADERS, chat, client, fake, new_conversation  # noqa: F401
from app.agents import store as astore, tools as atools
from app.monitoring import history
from app.services import audit_log
from app.usage import api, budgets, currency, ed25519, ledger, marketplace as mk, subscriptions
from app.workflows import engine as weng, store as wstore

PKG_SRC = os.path.join(os.path.dirname(__file__), "..", "..", "marketplace")


@pytest.fixture
def usage(client, tmp_path, monkeypatch):  # noqa: F811
    ledger.close()
    monkeypatch.setattr(ledger, "DB_FILE", tmp_path / "usage.sqlite3")
    monkeypatch.setattr(ledger, "PRICING_FILE", tmp_path / "pricing.json")
    monkeypatch.setattr(budgets, "FILE", tmp_path / "budgets.json")
    monkeypatch.setattr(budgets, "STATE", tmp_path / "budgets-state.json")
    monkeypatch.setattr(subscriptions, "FILE", tmp_path / "subs.json")
    monkeypatch.setattr(currency, "FILE", tmp_path / "currency.json")
    monkeypatch.setattr(history, "SETTINGS_FILE", tmp_path / "history-settings.json", raising=False)
    monkeypatch.setattr(ledger, "energy_settings", lambda: (1.0, "PLN", 0.0))
    monkeypatch.setattr(ledger, "avg_power", lambda s, e: 100.0)
    monkeypatch.setattr(astore, "DB_PATH", tmp_path / "agents.sqlite3")
    monkeypatch.setattr(wstore, "DB_PATH", tmp_path / "workflows.sqlite3")
    monkeypatch.setattr(atools, "DATA_DIR", tmp_path)
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    engine = weng.Engine()
    monkeypatch.setattr(weng, "engine", engine)
    monkeypatch.setattr(mk, "IMPORT_DIR", tmp_path / "packages")
    monkeypatch.setattr(mk, "STATE_FILE", tmp_path / "installed.json")
    monkeypatch.setattr(mk, "KEYS_FILE", tmp_path / "keys.json")
    for r in api.ROUTERS:
        client.app.include_router(r)
    yield client, tmp_path
    ledger.close()
    astore.close()
    wstore.close()


# ---- costs -------------------------------------------------------------------------

def test_cost_kinds(usage):
    ledger.save_pricing([{"pattern": "gpt-5*", "provider": "*", "input": 2.0, "output": 10.0}])
    assert ledger.cost_of("conn:openai", "gpt-5-mini", False, 1_000_000, 100_000) == (3.0, "api", "USD")
    assert ledger.cost_of("conn:x", "other", False, 10, 10)[1] == "unpriced"
    assert ledger.cost_of("conn:x", "other", False, 10, 10, reported=0.25)[:2] == (0.25, "api")
    assert ledger.cost_of("claude-code", "sonnet", False, 10, 10)[:2] == (0.0, "subscription")
    # local: 100 W for 36 s = 1 Wh = 0.001 kWh at 1 PLN
    assert ledger.cost_of("splash", "qwen", True, 10, 10, start=time.time(), duration=36) == (0.001, "energy", "PLN")


def test_nodes_count_as_local(usage):
    base = ledger.summary(7)
    for i, (provider, local) in enumerate((("conn:node-debian", True), ("conn:node-auto", False))):
        ledger.record("agent", provider, "gemma", local, {"prompt_tokens": 100, "completion_tokens": 50}, 36,
                      agent_id="n", reported_cost=0.5 * i)
    # a row saved before nodes counted as local
    ledger.db().execute("INSERT INTO events (ts, source, provider, model, local, prompt_tokens, completion_tokens, "
                        "duration, cost, cost_kind) VALUES (?,'agent','conn:node-old','gemma',0,1,1,1,0.3,'unpriced')",
                        (time.time(),))
    s = ledger.summary(7)
    assert s["local"]["requests"] - base["local"]["requests"] == 3
    assert s["cloud"] == base["cloud"]
    assert s["total"]["cost"] == base["total"]["cost"]
    assert not any("conn:node-" in m for m in s["unpriced_models"])
    assert all(p["local"] for p in ledger.performance(7) if p["provider"].startswith("conn:node-"))
    assert ledger.spent(time.time() - 60, provider="conn:node-old")["cost"] == 0


def test_node_chats_count_as_local(usage, monkeypatch):
    import sqlite3
    from app.services import conversation_store
    _, tmp = usage
    path = tmp / "chats.sqlite3"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE messages (provider, model, stats_json, created_at, status, role)")
        con.execute("INSERT INTO messages VALUES ('conn:node-debian','gemma',?,?,'complete','assistant')",
                    (json.dumps({"prompt_tokens": 300, "tokens": 57, "duration": 5}),
                     time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())))
    con.close()
    monkeypatch.setattr(conversation_store, "DB_PATH", path)
    s = ledger.summary(7)
    assert (s["local"]["requests"], s["cloud"]["requests"], s["unpriced_models"]) == (1, 0, [])
    assert s["total"]["cost"] == 0


def test_ledger_summary_includes_chats_and_agents(usage):
    c, _ = usage
    base = ledger.summary(7)  # the chat database is shared with other tests
    before = base["total"]["requests"]
    cid = new_conversation(c)
    assert chat(c, cid, "hi").status_code == 200
    ledger.record("agent", "splash", "qwen", True, {"prompt_tokens": 100, "completion_tokens": 50}, 3.6,
                  agent_id="developer", project="web")
    ledger.save_pricing([{"pattern": "*", "provider": "conn:cloud", "input": 1, "output": 1}])
    ledger.record("workflow", "conn:cloud", "big", False, {"prompt_tokens": 500_000, "completion_tokens": 500_000}, 2,
                  workflow_id="wf1", ok=False)
    s = c.get("/api/v1/costs?days=7", headers=HEADERS).json()
    assert s["total"]["requests"] == before + 3
    assert {b["key"] for b in s["by_source"]} >= {"chat", "agent", "workflow"}
    assert s["cloud"]["api_cost"] - base["cloud"]["api_cost"] == pytest.approx(1.0, abs=1e-3)
    assert s["cloud"]["errors"] - base["cloud"]["errors"] == 1
    assert s["local"]["energy_cost"] > 0 and s["local"]["requests"] - base["local"]["requests"] == 2
    assert [b["key"] for b in s["by_agent"]] == ["developer"]
    perf = c.get("/api/v1/costs/performance?days=7", headers=HEADERS).json()
    assert any(p["model"] == "big" and p["success_rate"] == 0 for p in perf["models"])


def test_pricing_api_validates(usage):
    c, _ = usage
    r = c.put("/api/v1/costs/pricing", headers=HEADERS, json=[{"pattern": "claude-*", "input": 3, "output": 15}])
    assert r.status_code == 200
    assert c.get("/api/v1/costs/pricing", headers=HEADERS).json()["models"][0]["output"] == 15
    assert c.put("/api/v1/costs/pricing", headers=HEADERS, json=[{"pattern": "", "input": 1}]).status_code == 422


# ---- budgets -----------------------------------------------------------------------

def test_budget_warn_and_block(usage):
    c, _ = usage
    sent = []
    budgets.NOTIFY = lambda *a: sent.append(a)
    try:
        r = c.put("/api/v1/costs/budgets", headers=HEADERS, json=[
            {"name": "Dev agent", "scope": "agent", "target": "developer", "period": "day", "limit_tokens": 1000,
             "action": "block"},
            {"name": "All", "scope": "global", "period": "month", "limit_tokens": 100000, "action": "warn"}])
        assert r.status_code == 200, r.text
        budgets.check(agent_id="developer")
        ledger.record("agent", "splash", "q", True, {"prompt_tokens": 500, "completion_tokens": 350}, 1, agent_id="developer")
        budgets.check(agent_id="developer")  # 85 %: warns
        assert len(sent) == 1 and "80" in sent[0][0]
        budgets.check(agent_id="developer")
        assert len(sent) == 1  # only once per period
        ledger.record("agent", "splash", "q", True, {"prompt_tokens": 200}, 1, agent_id="developer")
        with pytest.raises(budgets.BudgetExceeded):
            budgets.check(agent_id="developer")
        budgets.check(agent_id="reviewer")  # other agents are not affected
        st = {b["name"]: b for b in c.get("/api/v1/costs/budgets", headers=HEADERS).json()["budgets"]}
        assert st["Dev agent"]["exceeded"] and not st["All"]["exceeded"]
    finally:
        budgets.NOTIFY = None


def test_budget_blocks_chat(usage):
    c, _ = usage
    budgets.save([{"name": "Splash", "scope": "provider", "target": "splash", "period": "day", "limit_tokens": 10,
                   "action": "block"}])
    ledger.record("agent", "splash", "q", True, {"prompt_tokens": 50}, 1)
    assert chat(c, None, "hi").status_code == 402


def test_budget_needs_target_and_limit(usage):
    with pytest.raises(ValueError):
        budgets.save([{"name": "x", "scope": "agent", "limit_cost": 1}])
    with pytest.raises(ValueError):
        budgets.save([{"name": "x", "scope": "global"}])


# ---- subscriptions ----------------------------------------------------------------

def test_subscription_renewal_and_reminder(usage):
    c, _ = usage
    r = c.put("/api/v1/subscriptions", headers=HEADERS, json=[
        {"name": "Claude Max", "provider": "claude-code", "price": 100, "currency": "USD", "cycle": "month",
         "renews_on": "2026-01-31", "remind_days": 3},
        {"name": "Yearly", "price": 120, "currency": "USD", "cycle": "year", "renews_on": "2025-06-01"}])
    assert r.status_code == 200, r.text
    ov = subscriptions.overview(today=date(2026, 3, 1))
    subs = {s["name"]: s for s in ov["subscriptions"]}
    assert subs["Claude Max"]["next_renewal"] == "2026-03-31"  # rolled forward, keeps the 31st
    feb = subscriptions.overview(today=date(2026, 2, 10))["subscriptions"][0]
    assert feb["next_renewal"] == "2026-02-28"  # short month
    assert subs["Yearly"]["next_renewal"] == "2026-06-01"
    assert ov["monthly_total"]["USD"] == 110
    assert any(x["id"] == "claude-code" and x["tracked"] for x in ov["clis"])
    sent = []
    subscriptions.NOTIFY = lambda *a: sent.append(a)
    try:
        assert subscriptions.remind(today=date(2026, 3, 28)) and "3 days" in sent[0][0]
        assert not subscriptions.remind(today=date(2026, 3, 27))
    finally:
        subscriptions.NOTIFY = None
    bad = c.put("/api/v1/subscriptions", headers=HEADERS, json=[{"name": "x", "renews_on": "31-01-2026"}])
    assert bad.status_code == 422


# ---- marketplace ------------------------------------------------------------------

def test_ed25519_rfc8032_vector():
    sk = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    pk = ed25519.public_key(sk)
    assert pk.hex() == "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
    sig = ed25519.sign(sk, b"")
    assert sig.hex().startswith("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155")
    assert ed25519.verify(pk, b"", sig) and not ed25519.verify(pk, b"x", sig)


def pkg(**over):
    p = {"format": "laios-package/1", "id": "test-pack", "name": "Test pack", "version": "1.0.0", "kind": "bundle",
         "publisher": "me", "contents": {
             "agents": [{"ref": "helper", "name": "Helper", "instructions": "Help.", "tools": ["read_file", "run_shell"]}],
             "workflows": [{"name": "Use helper", "definition": {
                 "nodes": [{"id": "start", "type": "trigger", "config": {}},
                           {"id": "go", "type": "agent", "config": {"agent_id": "pkg:helper", "prompt": "hi"}}],
                 "edges": [{"from": "start", "to": "go"}]}}],
             "skills": [{"id": "be-brief", "name": "Be brief", "instructions": "Max 3 sentences.", "tools": ["web_search"]}]}}
    p.update(over)
    return p


def wrap(p):
    import hashlib
    return {"package": p, "sha256": hashlib.sha256(mk.canonical(p)).hexdigest()}


def test_verify_checksum_signature_and_contents(usage):
    doc = wrap(pkg())
    _, rep = mk.verify(doc)
    assert rep["trust"] == "unsigned"
    assert "run shell commands (sandboxed)" in rep["permissions"]
    tampered = json.loads(json.dumps(doc))
    tampered["package"]["contents"]["agents"][0]["tools"].append("ssh")
    with pytest.raises(mk.PackageError, match="Checksum"):
        mk.verify(tampered)
    with pytest.raises(mk.PackageError, match="unknown tools"):
        mk.verify(wrap(pkg(contents={"agents": [{"ref": "x1", "name": "X", "tools": ["format_disk"]}]})))
    with pytest.raises(mk.PackageError, match="step type"):
        mk.verify(wrap(pkg(contents={"workflows": [{"name": "W", "definition": {"nodes": [{"id": "a", "type": "rm"}], "edges": []}}]})))
    secret = bytes(range(32))
    mk.add_key("me", base64.b64encode(ed25519.public_key(secret)).decode(), "Me")
    signed = mk.sign_file(doc, "me", secret)
    assert mk.verify(signed)[1]["trust"] == "verified"
    forged = mk.sign_file(doc, "me", bytes(32))
    with pytest.raises(mk.PackageError, match="Signature is invalid"):
        mk.verify(forged)
    unknown = mk.sign_file(doc, "nobody", secret)
    assert mk.verify(unknown)[1]["trust"] == "unsigned"


def test_install_update_uninstall(usage):
    c, _ = usage
    from app.agents import runtime
    runtime.seed_defaults()
    r = c.post("/api/v1/marketplace/import", headers=HEADERS, json=wrap(pkg()))
    assert r.status_code == 201, r.text
    item = next(i for i in c.get("/api/v1/marketplace", headers=HEADERS).json()["packages"] if i["id"] == "test-pack")
    assert item["trust"] == "unsigned" and not item["installed"]
    r = c.post("/api/v1/marketplace/test-pack/install", headers=HEADERS, json={"skill_agents": ["reviewer"]})
    assert r.status_code == 422 and "not signed" in r.json()["detail"]
    r = c.post("/api/v1/marketplace/test-pack/install", headers=HEADERS,
               json={"skill_agents": ["reviewer"], "allow_unsigned": True})
    assert r.status_code == 200, r.text
    rec = r.json()
    aid = rec["created"]["agents"]["helper"]
    wid = rec["created"]["workflows"]["use-helper"]
    assert astore.get_agent(aid)["name"] == "Helper"
    wf = wstore.get_workflow(wid)
    assert not wf["enabled"]
    defn = wf["definition"]
    assert defn["nodes"][1]["config"]["agent_id"] == aid
    rev = astore.get_agent("reviewer")
    assert "<!-- skill:be-brief -->" in rev["instructions"] and "web_search" in rev["tools"]
    # update: new version replaces the skill text instead of adding it twice
    p2 = pkg(version="1.1.0")
    p2["contents"]["skills"][0]["instructions"] = "Max 2 sentences."
    mk.import_package(wrap(p2))
    item = next(i for i in mk.catalog() if i["id"] == "test-pack")
    assert item["version"] == "1.1.0" and item["installed"] == "1.0.0" and item["update"]
    mk.install("test-pack", ["reviewer"], allow_unsigned=True)
    rev = astore.get_agent("reviewer")
    assert rev["instructions"].count("skill:be-brief -->") == 2 and "Max 2" in rev["instructions"]
    assert mk.state()["test-pack"]["created"]["agents"]["helper"] == aid  # same agent reused
    r = c.post("/api/v1/marketplace/test-pack/uninstall", headers=HEADERS)
    assert r.status_code == 200
    assert astore.get_agent(aid) is None and wstore.get_workflow(wid) is None
    assert "skill:be-brief" not in astore.get_agent("reviewer")["instructions"]


def test_builtin_packages_are_valid(usage):
    folder = os.path.join(PKG_SRC, "packages")
    if not os.path.isdir(folder):
        pytest.skip("marketplace folder not next to backend")
    for f in sorted(os.listdir(folder)):
        with open(os.path.join(folder, f)) as fh:
            p, rep = mk.verify(json.load(fh), builtin=True)
        assert rep["trust"] == "builtin", f
        for w in p["contents"].get("workflows") or []:
            weng.validate(w["definition"])


# ---- display currency ---------------------------------------------------------------

ECB = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
<Cube><Cube time="2026-12-16"><Cube currency="USD" rate="1.25"/><Cube currency="PLN" rate="4.25"/></Cube></Cube>
</gesmes:Envelope>"""


def test_ecb_rates_are_per_usd():
    r = currency.parse_ecb(ECB)
    assert r["USD"] == 1 and r["EUR"] == pytest.approx(0.8) and r["PLN"] == pytest.approx(3.4)


def test_summary_and_budgets_in_display_currency(usage):
    c, _ = usage
    ledger.save_pricing([{"pattern": "*", "provider": "conn:cloud", "input": 1, "output": 1}])
    ledger.record("agent", "conn:cloud", "m", False, {"prompt_tokens": 1_000_000}, 1, agent_id="dev")
    ledger.record("agent", "splash", "q", True, {"prompt_tokens": 10}, 36, agent_id="loc")  # 0.001 PLN energy
    s = c.get("/api/v1/costs?days=1", headers=HEADERS).json()
    assert s["currency"] == "USD" and "PLN" in s["missing_rates"]  # energy is in PLN, no rate yet
    r = c.put("/api/v1/costs/currency", headers=HEADERS, json={"display": "pln", "rates": {"PLN": 4}})
    assert r.status_code == 200 and r.json()["display"] == "PLN"
    s = c.get("/api/v1/costs?days=1", headers=HEADERS).json()
    ag = {b["key"]: b for b in s["by_agent"]}
    assert s["missing_rates"] == [] and ag["dev"]["api"] == pytest.approx(4.0) and ag["loc"]["energy"] == pytest.approx(0.001)
    budgets.save([{"name": "b", "scope": "agent", "target": "dev", "limit_cost": 8, "currency": "PLN", "action": "block"}])
    st = budgets.all_status()[0]
    assert st["spent_cost"] == pytest.approx(4.0) and st["used"] == pytest.approx(0.5)
    assert c.put("/api/v1/costs/currency", headers=HEADERS, json={"display": "EURO"}).status_code == 422
    assert c.put("/api/v1/costs/currency", headers=HEADERS, json={"rates": {"PLN": -1}}).status_code == 422


def test_claude_code_runs_are_subscription_not_spend(usage):
    before = ledger.summary(1)["total"]
    # the CLI reports an API-price estimate; on a subscription it is not money spent
    ledger.record("agent", "claude_code", "claude-opus-5-5", False, {"prompt_tokens": 1000, "completion_tokens": 200},
                  5.0, reported_cost=0.51, agent_id="supervisor")
    # an old row written before the fix (counted as api)
    ledger.db().execute("INSERT INTO events (ts, source, provider, model, local, prompt_tokens, completion_tokens, "
                        "duration, cost, cost_kind, ok) VALUES (?,?,?,?,?,?,?,?,?,?,1)",
                        (time.time(), "agent", "claude_code", "claude-opus-5-5", 0, 10, 10, 1.0, 0.2, "api"))
    # Codex reports no cost: the API value comes from your price table
    ledger.save_pricing([{"pattern": "*", "provider": "codex", "input": 1.0, "output": 10.0}])
    ledger.record("agent", "codex", "gpt-5-codex", False, {"prompt_tokens": 1_000_000, "completion_tokens": 0}, 3.0)
    s = ledger.summary(1)
    assert s["cloud"]["api_cost"] == before["api_cost"]
    assert s["total"]["subscription_requests"] - before["subscription_requests"] == 3
    assert abs(s["total"]["list_cost"] - before["list_cost"] - 1.71) < 1e-3   # totals are rounded to 4 places
    perf = {p["provider"]: p for p in ledger.performance(1)}
    assert perf["claude_code"]["subscription"] is True and perf["codex"]["subscription"] is True
