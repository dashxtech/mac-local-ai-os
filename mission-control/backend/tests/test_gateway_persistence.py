"""Stage 162C.4D: AI Gateway persistence integration tests.

Runs without a real Splash server, collectors or the real database:
Splash is replaced by an httpx MockTransport and all data goes to a
temporary directory (LOCAL_AI_DATA_DIR / LOCAL_AI_CONFIG_DIR).
"""
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

_tmp = Path(os.environ["LOCAL_AI_CONFIG_DIR"]).parent      # made in conftest.py

ADMIN_KEY = secrets.token_hex(40)
_key = _tmp / "config" / "mission-control-admin-key"
_key.write_text(ADMIN_KEY)
_key.chmod(0o600)

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.services import ai_gateway  # noqa: E402
from app.services import conversation_store  # noqa: E402
from app.services import model_operations  # noqa: E402
from app.services.conversations import router as conversations_router  # noqa: E402

HEADERS = {"Authorization": f"Bearer {ADMIN_KEY}"}
MODEL = "test/qwen"


def sse(*chunks, done=True, usage=None):
    lines = []
    for text in chunks:
        lines.append("data: " + json.dumps(
            {"choices": [{"delta": {"content": text}}]}))
        lines.append("")
    final = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
    if usage:
        final["usage"] = usage
    lines.append("data: " + json.dumps(final))
    lines.append("")
    if done:
        lines.append("data: [DONE]")
        lines.append("")
    return ("\n".join(lines) + "\n").encode()


class FakeSplash:
    def __init__(self):
        self.requests = []
        self.reply = sse("Hello", " world",
                         usage={"completion_tokens": 2, "prompt_tokens": 5})
        self.status = 200
        self.json_reply = None

    def handler(self, request):
        self.requests.append(json.loads(request.content))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "boom"})
        if self.json_reply is not None:
            return httpx.Response(200, json=self.json_reply)
        return httpx.Response(
            200,
            content=self.reply,
            headers={"content-type": "text/event-stream"},
        )

    def client(self):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(self.handler),
            base_url="http://splash.test",
        )


@pytest.fixture
def fake(monkeypatch):
    fake = FakeSplash()

    async def models():
        return [{"id": MODEL}]

    async def runtime_status():
        return {"ready": True, "active_requests": 0}

    async def completion(payload):
        async with fake.client() as client:
            response = await client.post("/v1/chat/completions", json=payload)
            response.raise_for_status()
            return response.json()

    monkeypatch.setattr(ai_gateway.splash, "models", models)
    monkeypatch.setattr(ai_gateway.splash, "client", fake.client)
    monkeypatch.setattr(ai_gateway.splash, "completion", completion)
    monkeypatch.setattr(model_operations, "runtime_status", runtime_status)
    monkeypatch.setattr(
        model_operations, "inventory", lambda: {"operation_locked": False})
    return fake


@pytest.fixture
def client(fake):
    @asynccontextmanager
    async def lifespan(app):
        await conversation_store.initialize_database()
        yield

    app = FastAPI(lifespan=lifespan)
    app.include_router(ai_gateway.router)
    app.include_router(conversations_router)

    with TestClient(
        app,
        base_url="http://127.0.0.1:8090",
        client=("127.0.0.1", 50000),
    ) as c:
        yield c


def new_conversation(client):
    r = client.post("/api/v1/ai/conversations", headers=HEADERS,
                    json={"model": MODEL})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def chat(client, cid, prompt, stream=True):
    body = {
        "model": MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": stream,
    }
    if cid:
        body["conversation_id"] = cid
    return client.post("/api/v1/ai/chat", headers=HEADERS, json=body)


def stored(client, cid):
    r = client.get(f"/api/v1/ai/conversations/{cid}", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def test_stream_is_saved(client):
    cid = new_conversation(client)
    r = chat(client, cid, "Explain BGP route reflectors please")
    assert r.status_code == 200
    text = r.text
    assert text.startswith("event: conversation\n")
    first = json.loads(text.split("\n")[1][len("data: "):])
    assert first["conversation_id"] == cid
    assert "data: [DONE]" in text

    conv = stored(client, cid)
    assert conv["title"] == "Explain BGP route reflectors please"
    user, assistant = conv["messages"]
    assert user["role"] == "user" and user["status"] == "complete"
    assert assistant["content"] == "Hello world"
    assert assistant["status"] == "complete"
    assert assistant["id"] == first["assistant_message_id"]
    assert assistant["stats"]["tokens"] == 2
    assert assistant["stats"]["prompt_tokens"] == 5
    assert assistant["stats"]["finish"] == "stop"
    assert not model_operations.operation_lock.locked()


def test_second_turn_uses_saved_history(client, fake):
    cid = new_conversation(client)
    chat(client, cid, "first question")
    fake.reply = sse("second answer")
    chat(client, cid, "second question")

    sent = fake.requests[-1]["messages"]
    assert sent == [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "Hello world"},
        {"role": "user", "content": "second question"},
    ]
    conv = stored(client, cid)
    assert [m["position"] for m in conv["messages"]] == [0, 1, 2, 3]
    assert conv["messages"][3]["content"] == "second answer"


def test_looped_answer_is_shortened_for_the_model_only(client, fake):
    from app.services.conversation_messages import shorten_loops
    loop = "Search for `http://`, " + "`https`, " * 900 + "then read the code."
    fake.reply = sse(loop)
    cid = new_conversation(client)
    assert chat(client, cid, "How do I check it?").status_code == 200
    assert stored(client, cid)["messages"][-1]["content"] == loop       # saved as it was
    chat(client, cid, "And now?")
    sent = next(m["content"] for m in fake.requests[-1]["messages"] if m["role"] == "assistant")
    assert len(sent) < 100 and sent.startswith("Search for `http://`") and sent.endswith("then read the code.")
    table = "\n".join(f"| server{chr(97 + i)} | yes | no | row {i} |" for i in range(26))
    assert shorten_loops(table) == table


def test_frequency_penalty_is_sent_only_when_asked(client, fake):
    chat(client, None, "Hi")
    assert "frequency_penalty" not in fake.requests[-1]
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "model": MODEL, "messages": [{"role": "user", "content": "Hi"}],
        "stream": True, "frequency_penalty": 0.1})
    assert r.status_code == 200 and fake.requests[-1]["frequency_penalty"] == 0.1


def test_incomplete_stream_is_marked_failed(client, fake):
    cid = new_conversation(client)
    fake.reply = sse("partial", done=False)
    r = chat(client, cid, "question")
    assert "gateway_error" in r.text

    assistant = stored(client, cid)["messages"][1]
    assert assistant["status"] == "failed"
    assert assistant["content"] == "partial"
    assert not model_operations.operation_lock.locked()


def test_upstream_error_is_marked_failed(client, fake):
    cid = new_conversation(client)
    fake.status = 500
    r = chat(client, cid, "question")
    assert "gateway_error" in r.text

    assistant = stored(client, cid)["messages"][1]
    assert assistant["status"] == "failed"
    assert assistant["content"] == ""


def test_failed_turn_is_not_sent_as_context(client, fake):
    cid = new_conversation(client)
    fake.status = 500
    chat(client, cid, "lost question")
    fake.status = 200
    chat(client, cid, "next question")
    # The user message of the failed turn stays, its empty answer does not.
    assert fake.requests[-1]["messages"] == [
        {"role": "user", "content": "lost question"},
        {"role": "user", "content": "next question"},
    ]


def test_non_stream_is_saved(client, fake):
    cid = new_conversation(client)
    fake.json_reply = {
        "choices": [{"message": {"role": "assistant", "content": "ok"},
                     "finish_reason": "stop"}],
        "usage": {"completion_tokens": 1, "prompt_tokens": 3},
    }
    r = chat(client, cid, "ping", stream=False)
    assert r.status_code == 200, r.text
    assert r.json()["conversation"]["conversation_id"] == cid

    assistant = stored(client, cid)["messages"][1]
    assert assistant["content"] == "ok"
    assert assistant["status"] == "complete"


def test_without_conversation_nothing_is_stored(client, fake):
    r = chat(client, None, "stateless")
    assert r.status_code == 200
    assert not r.text.startswith("event: conversation")
    assert fake.requests[-1]["messages"] == [
        {"role": "user", "content": "stateless"}]
    listing = client.get("/api/v1/ai/conversations", headers=HEADERS).json()
    for conv in listing["conversations"]:
        for m in stored(client, conv["id"])["messages"]:
            assert m["content"] != "stateless"


def test_unknown_conversation_returns_404_and_releases_lock(client):
    r = chat(client, "00000000-0000-4000-8000-000000000000", "hi")
    assert r.status_code == 404
    assert not model_operations.operation_lock.locked()


def test_restart_marks_streaming_as_interrupted(client):
    import asyncio
    from app.services import conversation_messages

    cid = new_conversation(client)
    turn = asyncio.run(conversation_messages.begin_turn(
        cid, "left hanging", MODEL, 0.6, 100))
    asyncio.run(conversation_messages.checkpoint_response(
        cid, turn["assistant_message_id"], "half"))

    asyncio.run(conversation_store.initialize_database())

    assistant = stored(client, cid)["messages"][1]
    assert assistant["status"] == "interrupted"
    assert assistant["content"] == "half"


# ---- 162D/162E -------------------------------------------------------

def test_system_prompt_and_reasoning_mode(client, fake):
    cid = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "model": MODEL,
        "conversation_id": cid,
        "messages": [{"role": "user", "content": "hi"}],
        "system_prompt": "You are a network engineer.",
        "reasoning": "off",
    })
    assert r.status_code == 200
    sent = fake.requests[-1]
    assert sent["messages"][0] == {
        "role": "system", "content": "You are a network engineer."}
    assert sent["messages"][1] == {"role": "user", "content": "hi"}
    assert sent["reasoning_effort"] == "none"

    conv = stored(client, cid)
    assert conv["settings"]["system_prompt"] == "You are a network engineer."
    assert conv["settings"]["reasoning"] == "off"
    # The system prompt is not stored as a chat message.
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]


def test_auto_reasoning_sends_no_template_kwargs(client, fake):
    chat(client, None, "hi")
    assert "reasoning_effort" not in fake.requests[-1]


def test_reasoning_stream_is_saved(client, fake):
    cid = new_conversation(client)
    lines = []
    for delta in ({"reasoning_content": "Let me think. "},
                  {"reasoning_content": "Done."},
                  {"content": "Answer"}):
        lines += ["data: " + json.dumps({"choices": [{"delta": delta}]}), ""]
    lines += ["data: [DONE]", ""]
    fake.reply = ("\n".join(lines) + "\n").encode()

    chat(client, cid, "why?")
    assistant = stored(client, cid)["messages"][1]
    assert assistant["content"] == "Answer"
    assert assistant["reasoning"] == "Let me think. Done."
    assert assistant["status"] == "complete"


def test_migration_from_schema_v1(tmp_path, monkeypatch):
    import asyncio
    import sqlite3

    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    db_path = data / "conversations.sqlite3"
    v1 = conversation_store.SCHEMA.replace(
        "    reasoning TEXT NOT NULL DEFAULT '',\n", "").replace(
        "updated_at TEXT NOT NULL,\n    parent_id TEXT\n", "updated_at TEXT NOT NULL\n")
    con = sqlite3.connect(db_path)
    con.executescript(v1 + "\nPRAGMA user_version = 1;")
    con.execute(
        "INSERT INTO conversations VALUES "
        "('c1','Old','splash','m','{}','2026-01-01','2026-01-01')")
    con.execute(
        "INSERT INTO messages (id, conversation_id, position, role, content,"
        " status, created_at, updated_at) VALUES "
        "('m1','c1',0,'user','hello','complete','2026-01-01','2026-01-01')")
    con.commit()
    con.close()
    db_path.chmod(0o600)

    monkeypatch.setattr(conversation_store, "DATA_DIR", data)
    monkeypatch.setattr(conversation_store, "DB_PATH", db_path)
    asyncio.run(conversation_store.initialize_database())

    con = sqlite3.connect(db_path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 3
    assert con.execute("SELECT parent_id FROM conversations WHERE id='c1'").fetchone() == (None,)
    row = con.execute(
        "SELECT content, reasoning FROM messages WHERE id='m1'").fetchone()
    assert row == ("hello", "")
    con.close()


def test_rewind_and_branch(client, fake):
    cid = new_conversation(client)
    chat(client, cid, "first question")
    fake.reply = sse("second answer")
    chat(client, cid, "second question")
    msgs = stored(client, cid)["messages"]
    assert len(msgs) == 4

    # branch from the first answer: the copy keeps messages 0-1, original untouched
    r = client.post(f"/api/v1/ai/conversations/{cid}/branch", headers=HEADERS,
                    json={"message_id": msgs[1]["id"], "include": True})
    assert r.status_code == 201, r.text
    branch = stored(client, r.json()["id"])
    assert branch["title"].startswith("Branch: ") and branch["parent"]["id"] == cid
    assert [m["content"] for m in branch["messages"]] == ["first question", "Hello world"]
    assert len(stored(client, cid)["messages"]) == 4
    fake.reply = sse("branch answer")
    chat(client, branch["id"], "other question")
    assert [m["content"] for m in fake.requests[-1]["messages"]] == [
        "first question", "Hello world", "other question"]

    # rewind at the second question: regenerate / edit in place
    r = client.post(f"/api/v1/ai/conversations/{cid}/rewind", headers=HEADERS,
                    json={"message_id": msgs[2]["id"]})
    assert r.status_code == 200 and r.json()["removed"] == 2
    fake.reply = sse("new answer")
    chat(client, cid, "second question, edited")
    after = stored(client, cid)["messages"]
    assert [m["content"] for m in after] == [
        "first question", "Hello world", "second question, edited", "new answer"]

    bad = client.post(f"/api/v1/ai/conversations/{cid}/rewind", headers=HEADERS,
                      json={"message_id": msgs[2]["id"]})
    assert bad.status_code == 404


# ---- 162F/162G: CLI providers ------------------------------------------

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
open("args.json", "w").write(json.dumps({"args": args, "prompt": prompt}))
def out(o): print(json.dumps(o), flush=True)
out({"type": "system", "subtype": "init"})
out({"type": "stream_event", "event": {"type": "content_block_delta",
     "delta": {"type": "thinking_delta", "thinking": "hmm"}}})
texts = ("Cześć", " Marek")
if "[[SECRET_1]]" in prompt:
    texts = ("pass is [[SEC", "RET_1]] and [[TERM_1]]", "!")
for t in texts:
    out({"type": "stream_event", "event": {"type": "content_block_delta",
         "delta": {"type": "text_delta", "text": t}}})
out({"type": "result", "subtype": "success", "is_error": False,
     "result": "Cześć Marek", "total_cost_usd": 0.0123,
     "usage": {"input_tokens": 10, "cache_read_input_tokens": 5,
               "output_tokens": 3}})
'''

FAKE_CODEX = r'''#!/usr/bin/env python3
import json, sys
prompt = sys.stdin.read()
def out(o): print(json.dumps(o), flush=True)
out({"type": "thread.started", "thread_id": "t"})
out({"type": "turn.started"})
if "FAIL" in prompt and "AGY-ONLY" not in prompt:
    out({"type": "turn.failed", "error": {"message": "quota exceeded"}})
    sys.exit(1)
out({"type": "item.completed", "item": {"id": "1", "type": "reasoning",
     "text": "thinking"}})
out({"type": "item.completed", "item": {"id": "2", "type": "agent_message",
     "text": "codex answer"}})
out({"type": "turn.completed", "usage": {"input_tokens": 7,
     "cached_input_tokens": 0, "output_tokens": 2}})
'''

FAKE_AGY = r'''#!/usr/bin/env python3
import json, os, sys
prompt = json.loads(sys.stdin.read())["message"]["content"]
def out(kind, **o): print(json.dumps({"event": kind, kind: o}), flush=True)
open(os.path.join(os.getcwd(), "agy-args.json"), "w").write(json.dumps(
    {"args": sys.argv[1:], "prompt": prompt, "key": os.environ.get("GEMINI_API_KEY")}))
out("init", cwd=os.getcwd())
if "FAIL" in prompt:
    out("result", status="ERROR", error={"message": "Quota exceeded for Antigravity"})
    sys.exit(1)
out("step_update", step_type="agent_response", text_delta="agy ")
out("step_update", step_type="agent_response", text_delta="answer")
out("result", status="SUCCESS", response="agy answer", usage={"input_tokens": 11, "output_tokens": 4})
'''


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    from app.providers import cli as cli_module

    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("claude", FAKE_CLAUDE), ("codex", FAKE_CODEX), ("agy", FAKE_AGY)):
        exe = bindir / name
        exe.write_text(body)
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setattr(cli_module, "EXTRA_PATHS", [])
    monkeypatch.setattr(cli_module, "_found", {})
    # each test starts with no remembered CLI failures (a failure takes a CLI out of routing)
    monkeypatch.setattr(cli_module, "_health_file", lambda: tmp_path / "cli-health.json")

    # Keep the CLI's working directory inspectable.
    workdir = tmp_path / "work"
    workdir.mkdir()

    class FixedTemp:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return str(workdir)

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(cli_module.tempfile, "TemporaryDirectory", FixedTemp)
    return workdir


def test_providers_lists_cli(client, fake_cli):
    data = client.get("/api/v1/ai/providers", headers=HEADERS).json()
    ids = {p["id"]: p for p in data["providers"]}
    assert ids["claude_code"]["available"] is True
    assert ids["claude_code"]["local"] is False
    assert ids["codex"]["available"] is True


def test_claude_code_chat_is_saved(client, fake_cli):
    cid = new_conversation(client)
    client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "splash", "model": MODEL, "conversation_id": cid,
        "messages": [{"role": "user", "content": "first"}]})

    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code",
        "model": "sonnet",
        "conversation_id": cid,
        "messages": [{"role": "user", "content": "Kim jestem?"}],
        "system_prompt": "Be brief.",
    })
    assert r.status_code == 200, r.text
    assert "data: [DONE]" in r.text

    call = json.loads((fake_cli / "args.json").read_text())
    args = call["args"]
    assert args[args.index("--tools") + 1] == ""
    assert "--no-session-persistence" in args
    assert args[args.index("--model") + 1] == "sonnet"
    assert args[args.index("--system-prompt") + 1] == "Be brief."
    # The whole conversation is passed, ending with the new question.
    assert "first" in call["prompt"] and "Hello world" in call["prompt"]
    assert call["prompt"].rstrip().endswith("Kim jestem?")

    conv = stored(client, cid)
    assistant = conv["messages"][3]
    assert assistant["content"] == "Cześć Marek"
    assert assistant["reasoning"] == "hmm"
    assert assistant["provider"] == "claude_code"
    assert assistant["status"] == "complete"
    assert assistant["stats"]["prompt_tokens"] == 15
    assert assistant["stats"]["tokens"] == 3
    assert assistant["stats"]["cost_usd"] == 0.0123


def test_codex_chat_is_saved(client, fake_cli):
    cid = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "codex", "model": "default", "conversation_id": cid,
        "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    assistant = stored(client, cid)["messages"][1]
    assert assistant["content"] == "codex answer"
    assert assistant["reasoning"].strip() == "thinking"
    assert assistant["stats"]["tokens"] == 2


def test_codex_failure_is_reported(client, fake_cli):
    from app.services import chat_backups
    chat_backups.save({"enabled": False})   # no backup models: the error is shown
    cid = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "codex", "model": "default", "conversation_id": cid,
        "messages": [{"role": "user", "content": "FAIL please"}]})
    assert "gateway_error" in r.text
    assert "quota exceeded" in r.text
    assert stored(client, cid)["messages"][1]["status"] == "failed"


def test_antigravity_chat_is_saved(client, fake_cli, monkeypatch):
    from app.providers.cli import antigravity
    monkeypatch.setattr(antigravity, "home_dir", lambda: fake_cli)
    monkeypatch.setenv("GEMINI_API_KEY", "should-not-leak")
    cid = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "antigravity", "model": "gemini-3-pro", "conversation_id": cid,
        "messages": [{"role": "user", "content": "hej"}], "system_prompt": "Be brief."})
    assert r.status_code == 200, r.text
    call = json.loads((fake_cli / "agy-args.json").read_text())
    args = call["args"]
    assert args[args.index("--model") + 1] == "gemini-3-pro"
    assert args[args.index("--output-format") + 1] == "stream-json"
    assert "--sandbox" in args
    assert "Be brief." in call["prompt"] and call["prompt"].rstrip().endswith("hej")
    assert call["key"] is None   # API keys never reach the CLI
    assistant = stored(client, cid)["messages"][1]
    assert assistant["content"] == "agy answer"
    assert assistant["provider"] == "antigravity"
    assert assistant["stats"]["prompt_tokens"] == 11 and assistant["stats"]["tokens"] == 4

    from app.services import chat_backups
    chat_backups.save({"enabled": False})
    bad = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "antigravity", "model": "default", "conversation_id": bad,
        "messages": [{"role": "user", "content": "FAIL"}]})
    assert "Quota exceeded for Antigravity" in r.text
    assert stored(client, bad)["messages"][1]["status"] == "failed"


def test_missing_cli_returns_503(client, monkeypatch):
    from app.providers import cli as cli_module
    monkeypatch.setenv("PATH", "/nonexistent")
    monkeypatch.setattr(cli_module, "EXTRA_PATHS", [])
    monkeypatch.setattr(cli_module, "node_bins", lambda: [])
    monkeypatch.setattr(cli_module, "_login_shell_lookup", lambda name: None)
    monkeypatch.setattr(cli_module, "CLI_SETTINGS", cli_module.CLI_SETTINGS.parent / "missing-cli-settings.json")
    monkeypatch.setattr(cli_module, "_found", {})
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code", "model": "default",
        "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503


# ---- 162H: routing -----------------------------------------------------

def test_router_rules():
    from app.services import router as r
    all_up = {"splash": True, "claude_code": True, "codex": True}
    assert r.choose("hello", all_up).provider == "splash"
    big = "please review this code\n```python\n" + "x = 1\n" * 1000 + "```"
    assert r.choose(big, all_up).provider == "claude_code"
    assert r.choose(big, {"splash": True, "codex": True}).provider == "codex"
    secret = "my config:\nenable secret 5 $1$abc\n" + big
    route = r.choose(secret, all_up)
    assert route.provider == "splash" and "Cisco secret" in route.reason
    assert r.choose("hi", {"splash": False, "codex": True}).provider == "codex"
    assert r.choose("password=hunter22", {"splash": False, "codex": True}) is None


def test_auto_route_emits_event(client, fake, fake_cli):
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "auto",
        "messages": [{"role": "user", "content": "hello"}]})
    assert r.status_code == 200
    assert r.text.startswith("event: route\n")
    route = json.loads(r.text.split("\n")[1][len("data: "):])
    assert route["provider"] == "splash"
    assert route["model"] == MODEL


def test_cloud_blocks_secrets_in_history(client, fake, fake_cli):
    cid = new_conversation(client)
    chat(client, cid, "my token: ghp_" + "a" * 36)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code", "model": "default", "conversation_id": cid,
        "masking": "off",
            "messages": [{"role": "user", "content": "summarize"}]})
    assert r.status_code == 422
    assert "GitHub token" in r.json()["detail"]
    assert not model_operations.operation_lock.locked()

    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code", "model": "default", "conversation_id": cid,
        "allow_sensitive": True,
        "messages": [{"role": "user", "content": "summarize"}]})
    assert r.status_code == 200


# ---- 162I: usage -------------------------------------------------------

def test_usage_totals(client, fake, fake_cli):
    from app.services.usage import router as usage_router
    client.app.include_router(usage_router)

    before = client.get("/api/v1/ai/usage", headers=HEADERS).json()
    cid = new_conversation(client)
    chat(client, cid, "one")
    client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code", "model": "default", "conversation_id": cid,
        "messages": [{"role": "user", "content": "two"}]})

    after = client.get("/api/v1/ai/usage?days=1", headers=HEADERS).json()
    cc = after["by_provider"]["claude_code"]
    assert cc["cost_usd"] >= 0.0123
    assert after["total"]["responses"] >= before["total"]["responses"] + 2
    assert after["by_provider"]["splash"]["completion_tokens"] >= 2


# ---- 162J: attachments -------------------------------------------------

def minimal_pdf(text):
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


@pytest.fixture
def att_client(client):
    from app.services.attachments import router as att_router
    client.app.include_router(att_router)
    return client


def upload(c, name, data):
    from urllib.parse import quote
    return c.post("/api/v1/ai/attachments/extract", content=data,
                  headers={**HEADERS, "X-Filename": quote(name)})


def test_attachment_text(att_client):
    r = upload(att_client, "konfiguracja routera.conf",
               "interface Gi0/1\n ip address 10.0.0.1 255.255.255.0\n".encode())
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["name"] == "konfiguracja routera.conf"
    assert data["kind"] == "text"
    assert "Gi0/1" in data["text"]


def test_attachment_rejects_binary_and_images(att_client):
    assert upload(att_client, "a.bin", b"\x00\x01\x02" * 10).status_code == 415
    assert upload(att_client, "photo.png", b"\x89PNG....").status_code == 415


def test_attachment_pdf(att_client):
    pytest.importorskip("pypdf")
    r = upload(att_client, "doc.pdf", minimal_pdf("Hello PDF"))
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "pdf"
    assert "Hello PDF" in r.json()["text"]


# ---- automatic browser session ------------------------------------------

@pytest.fixture
def auth_client(client):
    from app.services.auth import router as auth_router
    client.app.include_router(auth_router)
    return client


def test_browser_session_replaces_manual_key(auth_client):
    c = auth_client
    # No key and no cookie: refused.
    c.cookies.clear()
    r = c.get("/api/v1/ai/conversations")
    assert r.status_code == 401

    r = c.post("/api/v1/auth/session",
               headers={"Origin": "http://127.0.0.1:5173",
                        "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200
    assert "laios_session" in r.headers["set-cookie"]
    assert "HttpOnly" in r.headers["set-cookie"]
    assert "SameSite=strict" in r.headers["set-cookie"]

    r = c.get("/api/v1/ai/conversations")
    assert r.status_code == 200
    assert c.get("/api/v1/auth/status").json()["authenticated"] is True

    c.cookies.clear()   # only the forged cookie is sent
    c.cookies.set("laios_session", "9999999999.forged")
    assert c.get("/api/v1/ai/conversations").status_code == 401
    c.cookies.clear()


def test_session_refused_for_other_sites(auth_client):
    c = auth_client
    assert c.post("/api/v1/auth/session").status_code == 403
    assert c.post("/api/v1/auth/session",
                  headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/v1/auth/session",
                  headers={"Origin": "http://127.0.0.1:5173",
                           "Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_admin_key_created_on_first_run(tmp_path, monkeypatch):
    key = tmp_path / "cfg" / "mission-control-admin-key"
    monkeypatch.setattr(model_operations, "KEY", key)
    value = model_operations.admin_key(create=True)
    assert len(value) >= 64
    assert oct(key.stat().st_mode & 0o777) == "0o600"
    assert model_operations.admin_key() == value


def test_splash_url_detection(tmp_path, monkeypatch):
    from app.core import config
    monkeypatch.delenv("LOCAL_AI_SPLASH_URL", raising=False)
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "mission-control.json")
    assert config._splash_url() == "http://127.0.0.1:8000"

    (tmp_path / "start-splash.sh").write_text(
        "exec splash serve \\\n  --host 192.168.7.55 \\\n  --port 8000 \\\n")
    assert config._splash_url() == "http://192.168.7.55:8000"

    (tmp_path / "mission-control.json").write_text('{"splash_url": "http://10.0.0.5:9000/"}')
    assert config._splash_url() == "http://10.0.0.5:9000"

    monkeypatch.setenv("LOCAL_AI_SPLASH_URL", "http://h:1")
    assert config._splash_url() == "http://h:1"


def test_cloud_chat_is_masked_and_answer_unmasked(client, fake_cli):
    from app.services import masking
    masking.save({"terms": ["Contoso"], "categories": {"ips": False}})
    cid = new_conversation(client)
    secret_cfg = "Contoso router:\nenable secret 5 $1$mERr$hx5rVt7rPNoS4wqbXKX7m0\nsnmp-server community Hidd3nComm RO\nip address 10.1.2.3 255.255.255.0"
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code", "model": "sonnet", "conversation_id": cid,
        "messages": [{"role": "user", "content": secret_cfg}]})
    assert r.status_code == 200, r.text
    assert "event: masked" in r.text
    call = json.loads((fake_cli / "args.json").read_text())
    sent = call["prompt"] + json.dumps(call["args"])
    assert "Hidd3nComm" not in sent and "$1$mERr" not in sent and "Contoso" not in sent
    assert "[[SECRET_1]]" in sent and "10.1.2.3" in sent   # IPs kept by default
    assert "placeholders" in sent                           # model is told about them
    # streamed answer has the real values back, also when a placeholder is split
    assert "$1$mERr$hx5rVt7rPNoS4wqbXKX7m0" in r.text and "Contoso" in r.text
    assert "[[SEC" not in r.text.split("event: masked")[1].split("\n\n", 1)[1]
    msg = stored(client, cid)["messages"][1]
    assert msg["content"] == "pass is $1$mERr$hx5rVt7rPNoS4wqbXKX7m0 and Contoso!"
    assert msg["stats"]["masked"]["total"] == 3

    # per request: full also masks IPs; off sends everything as it is
    client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code", "model": "sonnet", "masking": "full",
        "messages": [{"role": "user", "content": secret_cfg}]})
    sent = json.loads((fake_cli / "args.json").read_text())["prompt"]
    assert "10.1.2.3" not in sent and "[[IP_1]]" in sent
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code", "model": "sonnet", "masking": "off", "allow_sensitive": True,
        "messages": [{"role": "user", "content": "snmp-server community Hidd3nComm RO"}]})
    assert '"active": false' in r.text
    assert "Hidd3nComm" in json.loads((fake_cli / "args.json").read_text())["prompt"]
    masking.save({"terms": [], "enabled": True})



def test_used_up_plan_moves_chat_to_backup_model(client, fake_cli, monkeypatch):
    """Antigravity says its quota is used up: the next backup model (Codex) answers
    the same chat, the answer says so, and the next chat skips Antigravity at once."""
    from app.agents import llm
    from app.providers.cli import antigravity
    from app.services import chat_backups
    monkeypatch.setattr(antigravity, "home_dir", lambda: fake_cli)
    chat_backups.save({"backups": [{"provider": "codex", "model": "default"}]})
    cid = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "antigravity", "model": "gemini-3-pro", "conversation_id": cid,
        "messages": [{"role": "user", "content": "FAIL AGY-ONLY please"}]})
    assert r.status_code == 200
    assert "event: switched" in r.text and "gateway_error" not in r.text
    assistant = stored(client, cid)["messages"][1]
    assert assistant["status"] == "complete" and assistant["content"] == "codex answer"
    sw = assistant["stats"]["switched"]
    assert sw["problem"] == "limit" and sw["provider"] == "codex" and sw["skipped"] is False
    assert sw["from"] == "Antigravity CLI / gemini-3-pro" and "Quota exceeded" in sw["failed"][0]
    assert llm.is_out("antigravity")["kind"] == "limit"

    cid2 = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "antigravity", "model": "gemini-3-pro", "conversation_id": cid2,
        "messages": [{"role": "user", "content": "hej"}]})
    assert "event: switched" in r.text
    second = stored(client, cid2)["messages"][1]
    assert second["content"] == "codex answer" and second["stats"]["switched"]["skipped"] is True


def test_all_backups_used_up_shows_error(client, fake_cli, monkeypatch):
    from app.agents import llm
    from app.providers.cli import antigravity
    from app.services import chat_backups
    monkeypatch.setattr(antigravity, "home_dir", lambda: fake_cli)
    chat_backups.save({"backups": [{"provider": "antigravity"}]})
    cid = new_conversation(client)
    r = client.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "codex", "model": "default", "conversation_id": cid,
        "messages": [{"role": "user", "content": "FAIL"}]})
    assert "event: switched" in r.text and "gateway_error" in r.text
    assert stored(client, cid)["messages"][1]["status"] == "failed"
    assert llm.is_out("codex") and llm.is_out("antigravity")


def test_other_failures_do_not_switch(client, fake_cli, monkeypatch):
    from app.providers.cli import antigravity
    from app.services import chat_backups
    monkeypatch.setattr(antigravity, "home_dir", lambda: fake_cli)
    chat_backups.save({"backups": [{"provider": "antigravity"}]})
    from app.agents import llm
    assert llm.problem_kind("exited with code 1: segfault") is None
    assert chat_backups.chain("codex", None, None, {"antigravity": True}) == [{"provider": "antigravity", "model": None}]
    assert chat_backups.chain("codex", None, None, {"antigravity": False}) == []


def test_chat_backup_settings_api(client):
    r = client.get("/api/v1/ai/backups", headers=HEADERS)
    assert r.status_code == 200 and r.json() == {"enabled": True, "backups": []}
    r = client.put("/api/v1/ai/backups", headers=HEADERS, json={
        "enabled": True, "backups": [{"provider": "codex", "model": "gpt-5.5"}, {"provider": "splash"},
                                     {"provider": "codex", "model": "gpt-5.5"}]})
    assert r.status_code == 200
    assert r.json()["backups"] == [{"provider": "codex", "model": "gpt-5.5"}, {"provider": "splash", "model": None}]
    assert client.put("/api/v1/ai/backups", headers=HEADERS, json={"backups": [{"provider": "rm -rf"}]}).status_code == 422
