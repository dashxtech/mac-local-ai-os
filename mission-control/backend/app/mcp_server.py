#!/usr/bin/env python3
"""Mac Local AI OS as an MCP server (stdio).

Lets Claude Code, Codex, Claude Desktop, Cursor and other MCP
clients on this Mac use Mac Local AI OS: ask a local model, run an agent task,
search the knowledge base, see models and system status.

It is a thin bridge: every call goes to the running app on 127.0.0.1 with the
admin key from ~/.config/local-ai, so the app's own rules still apply (privacy
policies, secret masking, approvals). Approving risky agent actions is never
possible from here; that stays with you in the app.

Only the Python standard library is used, so the file runs on its own:
    python3 /path/to/mission-control/backend/app/mcp_server.py
Turn it off or limit tools in the app: Connections > Use from other AI apps.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

NAME = "mac-local-ai-os"
VERSION = "1.0"
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
BASE_URL = os.environ.get("LOCAL_AI_URL", "http://127.0.0.1:8090").rstrip("/")
CONFIG_DIR = Path(os.environ.get("LOCAL_AI_CONFIG_DIR", Path.home() / ".config/local-ai")).expanduser()
KEY_FILE = CONFIG_DIR / "mission-control-admin-key"
CLIENT = {"name": "unknown"}
# Tests replace this with a function (method, path, body) -> dict.
HTTP = None


class ToolFailure(Exception):
    pass


# ---- talking to the app --------------------------------------------------------------

def api(method, path, body=None, timeout=60):
    if HTTP is not None:
        return HTTP(method, path, body)
    try:
        key = KEY_FILE.read_text().strip()
    except OSError:
        raise ToolFailure("Mac Local AI OS has not been started on this Mac yet (no admin key).")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE_URL + "/api/v1" + path, data=data, method=method, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (loopback)
            raw = r.read()
            return json.loads(raw.decode() or "{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode()).get("detail")
        except Exception:  # noqa: BLE001
            detail = None
        raise ToolFailure(f"{detail or exc.reason} (HTTP {exc.code})")
    except (urllib.error.URLError, OSError):
        raise ToolFailure("Mac Local AI OS is not running. Start it with `laios start`.")


def short(text, limit=12000):
    text = text or ""
    return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} more characters)"


# ---- tools ---------------------------------------------------------------------------------

def t_system_status(args):
    ready = api("GET", "/system/readiness")
    lines = [f"Mac Local AI OS {ready.get('version', '')}: "
             + ("ready" if ready.get("ready") else f"{ready.get('passed')}/{ready.get('total')} checks passed")]
    for c in ready.get("checks", []):
        if not c.get("ok") and c.get("level") != "info":
            lines.append(f"- needs attention: {c.get('title')}: {c.get('detail')}")
    try:
        eng = api("GET", "/engines")
        for e in eng.get("engines", []):
            models = [m.get("id") for m in e.get("models", [])][:8]
            lines.append(f"- engine {e.get('name')} ({e.get('kind_name')}): "
                         + ("online" if e.get("reachable") else "offline")
                         + (f", models: {', '.join(m for m in models if m)}" if models else ""))
        lines.append(f"- agents use: {eng.get('agents_engine')}")
    except ToolFailure:
        pass
    return "\n".join(lines)


def t_list_models(args):
    eng = api("GET", "/engines")
    out = {"agents_engine": eng.get("agents_engine"), "engines": [
        {"provider": f"conn:{e.get('id')}", "name": e.get("name"), "kind": e.get("kind_name"),
         "models": [{"id": m.get("id"), "loaded": m.get("loaded"), "size_gb": m.get("size_gb")}
                    for m in e.get("models", [])]}
        for e in eng.get("engines", [])]}
    return json.dumps(out, indent=1)


def t_ask_local_model(args):
    prompt = (args.get("prompt") or "").strip()
    if not prompt:
        raise ToolFailure("prompt is empty")
    provider = args.get("provider") or ""
    if not provider:
        provider = api("GET", "/engines").get("agents_engine") or "splash"
        if not (provider == "splash" or provider.startswith("conn:")):
            provider = "splash"
    body = {"provider": provider, "messages": [{"role": "user", "content": prompt}],
            "stream": False, "max_tokens": int(args.get("max_tokens") or 4096)}
    if args.get("model"):
        body["model"] = args["model"]
    if args.get("system"):
        body["system_prompt"] = args["system"]
    r = api("POST", "/ai/chat", body, timeout=900)
    try:
        text = r["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        text = json.dumps(r)[:4000]
    return short(text, 60000)


def t_list_agents(args):
    data = api("GET", "/agents")
    rows = [f"- {a.get('id')}: {a.get('name')} ({a.get('role') or a.get('description') or ''})"
            f"{'' if a.get('enabled', True) else ' [disabled]'}" for a in data.get("agents", [])]
    return "Agents:\n" + "\n".join(rows)


def _task_text(t):
    lines = [f"Task {t.get('id')} ({t.get('agent_id')}): {t.get('status')}", f"Title: {t.get('title')}"]
    pend = [a for a in t.get("approvals", []) if a.get("status") == "pending"]
    if pend:
        lines.append(f"Waiting for your approval in the app ({len(pend)}): "
                     + "; ".join(str(a.get("tool")) for a in pend))
    if t.get("result"):
        lines.append("Result:\n" + short(t["result"], 40000))
    if t.get("error"):
        lines.append("Error: " + short(t["error"], 2000))
    return "\n".join(lines)


def t_run_agent_task(args):
    task = (args.get("task") or "").strip()
    if not task:
        raise ToolFailure("task is empty")
    body = {"agent_id": args.get("agent") or "supervisor", "input": task,
            "title": (args.get("title") or task.splitlines()[0])[:120]}
    t = api("POST", "/agents/tasks", body)
    wait = max(0, min(int(args.get("wait_seconds", 60) or 0), 600))
    end = time.monotonic() + wait
    while time.monotonic() < end:
        t = api("GET", f"/agents/tasks/{t['id']}")
        if t.get("status") in ("completed", "failed", "cancelled") or any(
                a.get("status") == "pending" for a in t.get("approvals", [])):
            break
        time.sleep(3)
    else:
        if wait:
            t = api("GET", f"/agents/tasks/{t['id']}")
    text = _task_text(t)
    if t.get("status") not in ("completed", "failed", "cancelled"):
        text += f"\nStill working. Check later with get_agent_task (task_id {t.get('id')})."
    return text


def t_get_agent_task(args):
    tid = str(args.get("task_id") or "").strip()
    if not tid or not all(c.isalnum() or c in "-_" for c in tid):
        raise ToolFailure("task_id is missing or invalid")
    return _task_text(api("GET", f"/agents/tasks/{tid}"))


def t_search_knowledge(args):
    query = (args.get("query") or "").strip()
    if not query:
        raise ToolFailure("query is empty")
    cols = args.get("collections") or [c.get("id") for c in api("GET", "/knowledge/collections").get("collections", [])]
    if not cols:
        return "The knowledge base is empty."
    r = api("POST", "/knowledge/search", {"collections": cols, "query": query, "k": int(args.get("k") or 6)})
    parts = []
    for i, h in enumerate(r.get("results", []), 1):
        src = " - ".join(x for x in (h.get("title"), h.get("source")) if x)
        parts.append(f"[{i}] {src}\n" + short(h.get('text') or '', 3000))
    return "\n\n".join(parts) or "No matches."


def t_list_pending_approvals(args):
    items = api("GET", "/agents/approvals").get("approvals", [])
    if not items:
        return "Nothing is waiting for approval."
    return "Waiting for approval in the app (Approvals page):\n" + "\n".join(
        f"- {a.get('tool')} for task '{a.get('task_title')}' ({a.get('task_id')})" for a in items)


TOOLS = {
    "system_status": (t_system_status, "Show whether Mac Local AI OS is ready, which AI engines and models are running and what needs attention.",
                      {}, [], True),
    "list_models": (t_list_models, "List the AI engines on this Mac (Ollama, LM Studio, oMLX, Splash...) with their models. Use the provider value with ask_local_model.",
                    {}, [], True),
    "ask_local_model": (t_ask_local_model, "Ask a model that runs on this Mac. Private: the text never leaves the Mac when a local engine is used. Good for drafts, summaries and private data.",
                        {"prompt": {"type": "string", "description": "The question or instruction."},
                         "system": {"type": "string", "description": "Optional system prompt."},
                         "provider": {"type": "string", "description": "Optional engine, e.g. conn:ollama or splash (see list_models). Default: the engine the agents use."},
                         "model": {"type": "string", "description": "Optional model id."},
                         "max_tokens": {"type": "integer", "minimum": 1, "maximum": 32768}},
                        ["prompt"], False),
    "list_agents": (t_list_agents, "List the AI agents of Mac Local AI OS (Supervisor, Developer, Security, Research...).", {}, [], True),
    "run_agent_task": (t_run_agent_task, "Give a task to a Mac Local AI OS agent (default: the Supervisor, which splits work across the team). Risky steps wait for approval in the app. Waits up to wait_seconds for the result.",
                       {"task": {"type": "string", "description": "What the agent should do."},
                        "agent": {"type": "string", "description": "Agent id from list_agents (default supervisor)."},
                        "title": {"type": "string"},
                        "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 600, "description": "How long to wait for the result (default 60)."}},
                       ["task"], False),
    "get_agent_task": (t_get_agent_task, "Get the status and result of an agent task.",
                       {"task_id": {"type": "string"}}, ["task_id"], True),
    "search_knowledge": (t_search_knowledge, "Search the documents and repositories indexed in the Mac Local AI OS knowledge base.",
                         {"query": {"type": "string"},
                          "collections": {"type": "array", "items": {"type": "string"}, "description": "Optional collection ids (default: all)."},
                          "k": {"type": "integer", "minimum": 1, "maximum": 20}},
                         ["query"], True),
    "list_pending_approvals": (t_list_pending_approvals, "List agent actions that wait for approval in the app. Approving is only possible in the app itself.",
                               {}, [], True),
}


def enabled_tools():
    try:
        s = api("GET", "/mcp-server/settings")
    except ToolFailure:
        return list(TOOLS), True
    if not s.get("enabled", True):
        return [], False
    allowed = s.get("tools")
    return [n for n in TOOLS if allowed is None or n in allowed], True


def tool_list():
    names, _ = enabled_tools()
    out = []
    for n in names:
        _, desc, props, req, ro = TOOLS[n]
        out.append({"name": n, "description": desc,
                    "inputSchema": {"type": "object", "properties": props, "required": req},
                    "annotations": {"readOnlyHint": ro, "openWorldHint": False}})
    return out


def call_tool(name, args):
    names, on = enabled_tools()
    if not on:
        return {"content": [{"type": "text", "text": "The MCP server is turned off in Mac Local AI OS (Connections > Use from other AI apps)."}], "isError": True}
    if name not in TOOLS or name not in names:
        return {"content": [{"type": "text", "text": f"Unknown or disabled tool: {name}"}], "isError": True}
    started = time.monotonic()
    try:
        text = TOOLS[name][0](args or {})
        ok = True
    except ToolFailure as exc:
        text, ok = str(exc), False
    except Exception as exc:  # noqa: BLE001
        text, ok = f"Unexpected error: {exc}", False
    try:
        api("POST", "/mcp-server/calls", {"tool": name, "client": CLIENT["name"][:60], "ok": ok,
                                          "seconds": round(time.monotonic() - started, 2)})
    except Exception:  # noqa: BLE001
        pass
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


# ---- JSON-RPC over stdio -------------------------------------------------------------

def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    params = msg.get("params") or {}
    if mid is None:  # notification
        return None
    if method == "initialize":
        CLIENT["name"] = str((params.get("clientInfo") or {}).get("name") or "unknown")
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                  "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": NAME, "title": "Mac Local AI OS", "version": VERSION},
                  "instructions": "Mac Local AI OS runs AI models and agents on this Mac. Use ask_local_model for private text, "
                                  "run_agent_task for multi-step work, search_knowledge for the user's indexed documents."}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tool_list()}
    elif method == "tools/call":
        result = call_tool(params.get("name"), params.get("arguments"))
    elif method in ("resources/list", "prompts/list"):
        result = {method.split("/")[0]: []}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            batch = msg if isinstance(msg, list) else [msg]
            replies = [r for r in (handle(m) for m in batch if isinstance(m, dict)) if r]
            if not replies:
                continue
            reply = replies if isinstance(msg, list) else replies[0]
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
