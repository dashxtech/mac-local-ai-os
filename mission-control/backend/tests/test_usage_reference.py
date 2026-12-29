"""Subscription runs get an API value even without a price table row."""
from app.usage import ledger


def test_reference_prices(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "PRICING_FILE", tmp_path / "pricing.json")
    assert ledger.list_value("codex", "gpt-5.4-codex", 1_000_000, 100_000) == 1.25 + 0.75
    assert ledger.list_value("codex", None, 1_000_000, 0) == 5.0
    assert ledger.list_value("antigravity", "gemini-3.6-flash", 1_000_000, 0) == 0.75
    assert ledger.list_value("antigravity", "default", 0, 1_000_000) == 12.0
    assert ledger.list_value("claude_code", "x", 10, 10, reported=2.5) == 2.5      # the CLI's own estimate wins
    ledger.save_pricing([{"pattern": "gpt-5.4*", "provider": "codex", "input": 1, "output": 1}])
    assert ledger.list_value("codex", "gpt-5.4-codex", 1_000_000, 0) == 1.0         # your table wins
    assert ledger.list_value("splash", "qwen", 1_000_000, 0) == 0.0
