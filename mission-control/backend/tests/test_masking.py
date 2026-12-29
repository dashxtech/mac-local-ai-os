"""Secret masking before cloud models: rules, round trip, streaming, agents, API."""
import asyncio
import json

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import masking

CISCO = """hostname core-sw1
enable secret 9 $9$abcDEFghiJKL$xyz123456789
username admin privilege 15 secret 5 $1$abcd$Q1w2e3r4t5y6
snmp-server community Publ1cRO RO
crypto isakmp key MyVpnKey123 address 10.0.0.1
 ip ospf authentication-key 7 0822455D0A16
 ip address 10.10.10.1 255.255.255.0
"""
JUNOS = """set system root-authentication encrypted-password "$6$abc$defghijklmnop"
set snmp community "s3cretComm" authorization read-only
set security ike policy p1 pre-shared-key ascii-text "$9$Hk5FCA0IhrK"
"""
PANOS = '<entry name="admin"><phash>$1$xyzxyzxy$abcdefghijk</phash></entry>'
ENV = 'DB_PASSWORD=SuperSecret99\napi_key: "sk-abcdefghijklmnopqrstuvwx"\nmail ops@acme.corp host fw1.acme.corp\n'
VALUES = ["$9$abcDEFghiJKL$xyz123456789", "$1$abcd$Q1w2e3r4t5y6", "Publ1cRO", "MyVpnKey123",
          "0822455D0A16", "$6$abc$defghijklmnop", "s3cretComm", "$9$Hk5FCA0IhrK",
          "$1$xyzxyzxy$abcdefghijk", "SuperSecret99", "sk-abcdefghijklmnopqrstuvwx"]


def masker(**over):
    s = {**masking.DEFAULTS, **over}
    s["categories"] = {**masking.DEFAULTS["categories"], **over.get("categories", {})}
    return masking.Masker(s)


def test_config_secrets_are_masked_and_restored():
    text = CISCO + JUNOS + PANOS + "\n" + ENV
    m = masker(terms=["Acme"])
    out = m.mask(text)
    for v in VALUES:
        assert v not in out, v
    assert "10.10.10.1" in out and "hostname core-sw1" in out      # IPs kept by default
    assert "[[TERM_1]]" in out and "acme" not in out.lower()
    assert m.unmask(out) == text
    assert m.summary()["total"] == len(VALUES) + 1


def test_same_value_same_placeholder_and_full_mode():
    m = masker(categories={"ips": True, "hosts": True})
    out = m.mask("peer 10.0.0.1 and again 10.0.0.1, public 8.8.8.8, host db1.corp.internal")
    assert out.count("[[IP_1]]") == 2 and "8.8.8.8" in out and "[[HOST_1]]" in out
    assert masking.settings_for("off") is None
    out = m.mask("ip address 10.9.9.1 255.255.255.0\naccess-list 10 permit 10.9.9.0 0.0.0.255\nntp server 224.0.1.1")
    assert "255.255.255.0" in out and "0.0.0.255" in out and "224.0.1.1" in out and "10.9.9.1" not in out


def test_stream_unmasker_handles_split_placeholders():
    m = masker()
    masked = m.mask("password = hunter2hunter")
    assert masked == "password = [[SECRET_1]]"
    su = masking.StreamUnmasker(m)
    chunks = ["the pass", "word is [", "[SECR", "ET_1", "]] ok [x]"]
    assert "".join(su.feed(c) for c in chunks) + su.flush() == "the password is hunter2hunter ok [x]"


def test_agent_cloud_calls_are_masked(monkeypatch):
    from app.agents import llm
    from app.services import policies
    seen = {}

    class Cloud:
        name = "Cloud"

        async def models(self):
            return [{"id": "m"}]

        async def completion(self, payload):
            seen["payload"] = json.dumps(payload)
            return {"choices": [{"message": {"content": 'Use {"final": "secret is [[SECRET_1]]"}'}}]}

    monkeypatch.setattr(llm, "resolve", lambda pid: (Cloud(), False))
    monkeypatch.setattr(policies, "allowed", lambda pid, local: (True, ""))
    ctx = {"agent_id": "security", "task_id": "t-mask-1"}
    text, usage, cost = asyncio.run(llm._complete(
        {"id": "security", "provider": "conn:cloud"},
        [{"role": "system", "content": "You are an agent."},
         {"role": "user", "content": "snmp-server community Hidd3nComm RO"}], {}, ctx))
    assert "Hidd3nComm" not in seen["payload"] and "[[SECRET_1]]" in seen["payload"]
    assert "Hidd3nComm" in text
    assert ctx["mask_report"]["active"] and ctx["mask_report"]["new"] == 1

    # per task "off" and per agent off
    ctx = {"agent_id": "security", "task_id": "t-mask-2", "masking": "off"}
    asyncio.run(llm._complete({"id": "security", "provider": "conn:cloud"},
                              [{"role": "user", "content": "hello"}], {}, ctx))
    assert ctx["mask_report"]["active"] is False


def test_settings_api_and_preview(client):  # noqa: F811
    client.app.include_router(masking.router)
    r = client.put("/api/v1/security/masking", headers=HEADERS,
                   json={"terms": ["Contoso"], "categories": {"ips": True}, "agents_off": ["writer"]})
    assert r.status_code == 200 and r.json()["categories"]["ips"] is True
    p = client.post("/api/v1/security/masking/preview", headers=HEADERS,
                    json={"text": "Contoso fw 192.168.1.1 password: abcdef12"}).json()
    assert p["text"] == "[[TERM_1]] fw [[IP_1]] password: [[SECRET_1]]" and p["total"] == 3
    assert masking.for_cloud("writer") is None
    assert "Contoso" not in (masking.FILE.read_text() and json.dumps(client.get(
        "/api/v1/security/masking", headers=HEADERS).json()["labels"]))
    client.put("/api/v1/security/masking", headers=HEADERS,
               json={"terms": [], "categories": {"ips": False}, "agents_off": []})
