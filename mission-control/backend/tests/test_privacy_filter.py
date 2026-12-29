"""Stronger privacy filter: checksum detectors, own rules, local smart check (fail closed), review before send."""
import asyncio

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from tests.test_masking import masker
from app.services import masking


@pytest.fixture(autouse=True)
def own_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(masking, "FILE", tmp_path / "masking.json")
    monkeypatch.setattr(masking, "SMART", None)
    masking._smart_cache.clear()


def test_checksums_keep_ordinary_numbers():
    m = masker(categories={"phones": True})
    out = m.mask("Card 4111 1111 1111 1111 vs order 4111 1111 1111 1112. IBAN PL61 1090 1014 0000 0712 1981 2874. "
                 "PESEL 44051401359 vs 44051401358, NIP 526-000-12-46, SSN 123-45-6789, call 601 234 567. "
                 "Version 1.2.3.4, 2026-12-18, port 8443.")
    assert out == ("Card [[ACCOUNT_2]] vs order 4111 1111 1111 1112. IBAN [[ACCOUNT_1]]. "
                   "PESEL [[ID_1]] vs 44051401358, NIP [[ID_2]], SSN [[ID_3]], call [[PHONE_1]]. "
                   "Version 1.2.3.4, 2026-12-18, port 8443.")
    assert m.unmask(out).startswith("Card 4111 1111 1111 1111")
    # phones are off by default
    assert "601 234 567" in masker().mask("call 601 234 567")


def test_own_rules():
    assert masking.check_rule("(") and masking.check_rule("a*") and masking.check_rule("INC-\\d+") is None
    m = masker(rules=[{"name": "Ticket", "pattern": r"INC-\d{6}", "enabled": True},
                      {"name": "Off", "pattern": "Falcon", "enabled": False}])
    assert m.mask("INC-123456 about Falcon") == "[[CUSTOM_1]] about Falcon"
    assert masking.clean_rule({"pattern": "x?"}) is None


def test_smart_check_masks_people_and_fails_closed():
    async def smart(text):
        return ["Jan Kowalski", "ul. Prosta 5, Warszawa", "made up name"]
    masking.SMART = smart
    m = masker(categories={"people": True})
    info = asyncio.run(masking.prepare(m, "Email from Jan Kowalski, ul. Prosta 5, Warszawa about the VPN"))
    assert info == {"ran": True, "found": 2}
    assert m.mask("Reply to Jan Kowalski (ul. Prosta 5, Warszawa)") == "Reply to [[NAME_2]] ([[NAME_1]])"

    async def broken(text):
        raise masking.SmartCheckFailed("no local model is ready")
    masking.SMART = broken
    masking._smart_cache.clear()
    with pytest.raises(masking.SmartCheckFailed):
        asyncio.run(masking.prepare(masker(categories={"people": True}), "Anna Nowak"))
    soft = masker(categories={"people": True}, fail_closed=False)
    assert asyncio.run(masking.prepare(soft, "Anna Nowak"))["ran"] is False
    assert asyncio.run(masking.prepare(masker(), "Anna Nowak")) is None     # smart check off


def test_review_endpoint(client, monkeypatch):  # noqa: F811
    client.app.include_router(masking.router)
    from app.services import ai_gateway as gw

    async def route_info(text):
        return {"chosen": "claude-code"}
    monkeypatch.setattr(gw, "route_info", route_info)
    monkeypatch.setitem(gw.CLI_PROVIDERS, "claude-code", gw.CLI_PROVIDERS.get("claude-code") or object())
    monkeypatch.setattr(gw, "provider_label", lambda pid: "Claude Code")
    r = client.post("/api/v1/security/masking/review", headers=HEADERS,
                    json={"text": "password: abcdef12", "provider": "splash"}).json()
    assert r["cloud"] is False and r["needed"] is False
    r = client.post("/api/v1/security/masking/review", headers=HEADERS,
                    json={"text": "password: abcdef12", "provider": "auto"}).json()
    assert r["cloud"] and r["provider"] == "claude-code" and r["needed"] is False and r["total"] == 1
    client.put("/api/v1/security/masking", headers=HEADERS, json={"review": "found"})
    r = client.post("/api/v1/security/masking/review", headers=HEADERS,
                    json={"text": "password: abcdef12", "provider": "claude-code"}).json()
    assert r["needed"] and r["text"] == "password: [[SECRET_1]]" and r["items"][0]["value"] == "abcdef12"
    r = client.post("/api/v1/security/masking/review", headers=HEADERS,
                    json={"text": "hello", "provider": "claude-code"}).json()
    assert r["needed"] is False
    bad = client.put("/api/v1/security/masking", headers=HEADERS, json={"rules": [{"name": "X", "pattern": "("}]})
    assert bad.status_code == 422 and "X:" in bad.json()["detail"]

    async def broken(text):
        raise masking.SmartCheckFailed("no local model is ready")
    masking.SMART = broken
    client.put("/api/v1/security/masking", headers=HEADERS, json={"categories": {"people": True}})
    r = client.post("/api/v1/security/masking/review", headers=HEADERS,
                    json={"text": "Anna Nowak", "provider": "claude-code"}).json()
    assert r["needed"] and "could not run" in r["blocked"]


def test_chat_is_refused_when_smart_check_fails(client, fake, monkeypatch):  # noqa: F811
    from app.services import connections
    masking.save({"categories": {"people": True}})

    async def broken(text):
        raise masking.SmartCheckFailed("no local model is ready")
    masking.SMART = broken
    cloud = type("P", (), {"local": False, "name": "Cloud API", "available": lambda self: True})()
    monkeypatch.setattr(connections, "get_provider", lambda pid, model=None: cloud if pid == "conn:cloud" else None)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "conn:cloud", "messages": [{"role": "user", "content": "Write to Anna Nowak"}]})
    assert r.status_code == 503 and "nothing was sent" in r.json()["detail"]
