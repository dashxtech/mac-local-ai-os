"""Calendar / Reminders / Notes tools: inputs go as arguments, approvals, output."""
import asyncio
import json

import pytest

from app.agents import apple, autoapprove, tools


@pytest.fixture
def osa(monkeypatch):
    calls = []
    replies = {}

    async def runner(argv):
        calls.append(argv)
        script = argv[4]
        for key, value in replies.items():
            if key in script:
                return 0, json.dumps(value)
        if any(w in script for w in ("reminders.push(", "events.push(", "notes.push(")):
            return 0, json.dumps({"ok": True, "title": argv[5][1:], "list": "Inbox"})
        return 0, "[]"
    monkeypatch.setattr(apple, "runner", runner)
    return type("O", (), {"calls": calls, "replies": replies})


def test_inputs_are_arguments_not_code(osa):
    evil = "x'); Application('Finder').delete(); ('"
    out = asyncio.run(tools.execute("apple_write", {"action": "add_reminder", "title": evil, "due": "2026-12-19 15:00"},
                                    {"id": "supervisor"}, "/tmp"))
    argv = osa.calls[-1]
    assert argv[:4] == ["/usr/bin/osascript", "-l", "JavaScript", "-e"]
    assert evil not in argv[4] and argv[5] == "a" + evil and argv[6] == "a2026-12-19T15:00:00"
    assert "Added" in out
    # an argument can never look like an osascript option
    asyncio.run(tools.execute("apple_read", {"action": "notes_search", "query": "-e do shell script"}, {"id": "x"}, "/tmp"))
    assert all(not a.startswith("-") for a in osa.calls[-1][5:])


def test_validation_and_event_default_end(osa):
    with pytest.raises(tools.ToolError):
        tools.check_args("apple_read", {"action": "add_note"})
    with pytest.raises(tools.ToolError):
        tools.check_args("apple_write", {"action": "add_event", "title": "Call", "start": "tomorrow"})
    with pytest.raises(tools.ToolError):
        tools.check_args("apple_write", {"action": "add_event", "title": "Call", "start": "2026-12-19 15:00", "end": "2026-12-19 14:00"})
    action, argv = apple.build("apple_write", {"action": "add_event", "title": "Call", "start": "2026-12-19 15:00"})
    assert argv[1:3] == ["2026-12-19T15:00:00", "2026-12-19T16:00:00"]
    agent = {"id": "supervisor", "approval_mode": "dangerous"}
    assert tools.needs_approval(agent, "apple_write", {}) and not tools.needs_approval(agent, "apple_read", {})
    assert not autoapprove.decide(agent, "apple_write", {}, "/tmp")[0]
    assert "apple_write" in tools.EDITABLE_TOOLS


def test_read_formatting(osa):
    osa.replies["Application('Calendar')"] = [{"calendar": "Work", "title": "Standup", "start": "2026-12-19T09:00:00",
                                               "end": "2026-12-19T09:15:00", "location": "", "all_day": False}]
    out = asyncio.run(apple.run("apple_read", {"action": "calendar_events", "days": 3}))
    assert out == "- 2026-12-19 09:00 – 09:15 Standup (Work)"
    assert osa.calls[-1][5:] == ["a3", "a40"]
    osa.replies.clear()
    osa.replies["Application('Notes')"] = {"error": "No note with that title"}
    with pytest.raises(apple.AppleError):
        asyncio.run(apple.run("apple_read", {"action": "note_read", "title": "Nope"}))
