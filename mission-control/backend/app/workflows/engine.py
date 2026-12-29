"""167C/D/E/G/H: workflow execution engine.

A workflow is a graph of nodes and edges. Nodes run as soon as all their
incoming edges are settled; independent branches run in parallel.
Edges can carry a condition: always, true/false (after a condition node),
success/error (error branches). A node whose incoming edges are all
inactive is skipped. Retries with backoff per node; on_error=continue
lets the run go on (error edges fire). Approval and agent nodes wait
(state survives a restart). All node outputs are available to later
nodes as {{nodes.<id>.output}}.
"""
import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone

import httpx

from app.workflows import cron, store
from app.workflows.notify import notify

log = logging.getLogger("local_ai.workflows")

NODE_TYPES = {
    "trigger": "Start (manual or schedule)",
    "agent": "Run an AI agent task and wait for the result",
    "llm": "Ask a model directly (one prompt)",
    "shell": "Run a shell command (sandboxed, in the workflow folder)",
    "http": "Call an HTTP API",
    "condition": "Check a value and branch (true / false)",
    "approval": "Wait for a human decision",
    "notify": "Send a notification",
    "delay": "Wait some seconds",
    "set": "Set variables",
}
TERMINAL_NODE = ("completed", "failed", "skipped")
MAX_PARALLEL = 4
TEMPLATE = re.compile(r"\{\{\s*([a-zA-Z0-9_.\-]+)\s*\}\}")


class NodeError(Exception):
    pass


class Waiting(Exception):
    """Node is waiting (approval / agent task); run pauses here."""


# ---- validation -------------------------------------------------------------

def validate(defn):
    nodes = defn.get("nodes") or []
    edges = defn.get("edges") or []
    ids = [n.get("id") for n in nodes]
    errors = []
    if len(set(ids)) != len(ids) or any(not isinstance(i, str) or not re.fullmatch(r"[a-z0-9_-]{1,40}", i)
                                        for i in ids):
        errors.append("node ids must be unique (a-z, 0-9, _ -)")
    for n in nodes:
        if n.get("type") not in NODE_TYPES:
            errors.append(f"{n.get('id')}: unknown type {n.get('type')}")
        if n.get("type") == "trigger" and (n.get("config") or {}).get("schedule"):
            try:
                cron.validate(n["config"]["schedule"], n["config"].get("timezone") or "UTC")
            except cron.CronError as exc:
                errors.append(f"{n['id']}: {exc}")
        if n.get("type") == "agent" and not (n.get("config") or {}).get("agent_id"):
            errors.append(f"{n['id']}: choose an agent")
    for e in edges:
        if e.get("from") not in ids or e.get("to") not in ids:
            errors.append(f"edge {e.get('from')}->{e.get('to')} points to a missing node")
        if e.get("condition", "always") not in ("always", "true", "false", "success", "error"):
            errors.append(f"edge {e.get('from')}->{e.get('to')}: bad condition")
    # cycle check
    graph = {i: [e["to"] for e in edges if e.get("from") == i] for i in ids}
    state = {}

    def visit(n):
        state[n] = 1
        for m in graph.get(n, []):
            if state.get(m) == 1 or (state.get(m) is None and visit(m)):
                return True
        state[n] = 2
        return False
    if any(state.get(i) is None and visit(i) for i in ids):
        errors.append("the workflow has a loop (cycles are not allowed)")
    if errors:
        raise ValueError("; ".join(errors))


def schedule_of(defn):
    for n in defn.get("nodes") or []:
        c = n.get("config") or {}
        if n.get("type") == "trigger" and c.get("schedule"):
            return c["schedule"], c.get("timezone") or "UTC"
    return None


# ---- templating -------------------------------------------------------------

def lookup(ctx, path):
    cur = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return ""
    return cur


def render(value, ctx):
    if isinstance(value, str):
        def sub(m):
            v = lookup(ctx, m.group(1))
            return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        return TEMPLATE.sub(sub, value)
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    return value


def evaluate(cfg):
    """Condition node: compare rendered left/right with an operator."""
    left, op, right = str(cfg.get("left", "")), cfg.get("op", "contains"), str(cfg.get("right", ""))

    def num(x):
        try:
            return float(x)
        except ValueError:
            raise NodeError(f"not a number: {x[:50]}")
    ops = {
        "contains": lambda: right.lower() in left.lower(),
        "not_contains": lambda: right.lower() not in left.lower(),
        "equals": lambda: left.strip() == right.strip(),
        "not_equals": lambda: left.strip() != right.strip(),
        "regex": lambda: re.search(right, left) is not None,
        "gt": lambda: num(left) > num(right),
        "lt": lambda: num(left) < num(right),
        "empty": lambda: not left.strip(),
        "not_empty": lambda: bool(left.strip()),
    }
    if op not in ops:
        raise NodeError(f"unknown operator {op}")
    return ops[op]()


# ---- engine -----------------------------------------------------------------

class Engine:
    def __init__(self):
        self.tasks = {}     # run_id -> asyncio.Task
        self.wake = {}      # run_id -> asyncio.Event
        self.scheduler = None
        self.stopping = False

    # lifecycle
    async def start(self):
        self.stopping = False
        for r in store.q("SELECT * FROM runs WHERE status IN ('running','waiting')"):
            self.spawn(r["id"])
        self.scheduler = asyncio.create_task(self._schedule_loop())

    async def stop(self):
        self.stopping = True
        if self.scheduler:
            self.scheduler.cancel()
        for t in list(self.tasks.values()):
            t.cancel()
        await asyncio.gather(*self.tasks.values(), *( [self.scheduler] if self.scheduler else []),
                             return_exceptions=True)

    def spawn(self, run_id):
        if run_id in self.tasks:
            self.poke(run_id)
            return
        t = asyncio.create_task(self.execute(run_id))
        self.tasks[run_id] = t
        t.add_done_callback(lambda _: self.tasks.pop(run_id, None))

    def poke(self, run_id):
        ev = self.wake.get(run_id)
        if ev:
            ev.set()

    def start_run(self, wid, trigger="manual", input_data=None, by=None):
        w = store.get_workflow(wid)
        if w is None:
            raise ValueError("Workflow not found")
        rid = store.new_id()
        store.insert("runs", {"id": rid, "workflow_id": wid, "version": w["version"],
                              "status": "running", "trigger": trigger, "input": input_data or {},
                              "created_by": by, "started_at": store.now(), "updated_at": store.now()})
        self.publish(rid, "running")
        self.spawn(rid)
        return rid

    def publish(self, run_id, status, node=None):
        try:
            from app.agents.runtime import events
            events.publish("workflow", run_id=run_id, status=status, node=node)
        except Exception:  # noqa: BLE001
            pass

    def cancel(self, run_id, by="user"):
        r = store.get_run(run_id)
        if r is None or r["status"] in ("completed", "failed", "cancelled"):
            return r
        store.update("runs", {"id": run_id}, {"status": "cancelled", "finished_at": store.now(),
                                               "updated_at": store.now(), "error": f"cancelled by {by}"})
        store.ex("UPDATE approvals SET status='cancelled' WHERE run_id=? AND status='pending'", (run_id,))
        for n in store.node_runs(run_id).values():
            if n["status"] in ("running", "waiting") and (n.get("state") or {}).get("task_id"):
                try:
                    from app.agents.runtime import runtime
                    runtime.cancel(n["state"]["task_id"], f"workflow cancel by {by}")
                except Exception:  # noqa: BLE001
                    pass
        t = self.tasks.get(run_id)
        if t:
            t.cancel()
        self.publish(run_id, "cancelled")
        return store.get_run(run_id)

    def decide(self, approval_id, approve, by, note=None):
        a = store.q1("SELECT * FROM approvals WHERE id=?", (approval_id,))
        if a is None or a["status"] != "pending":
            return None
        store.update("approvals", {"id": approval_id}, {
            "status": "approved" if approve else "rejected", "decided_by": by,
            "decided_at": store.now(), "note": note})
        run = store.get_run(a["run_id"])
        if run and run["status"] in ("running", "waiting"):
            store.update("runs", {"id": run["id"]}, {"status": "running", "updated_at": store.now()})
            self.spawn(run["id"])
            self.poke(run["id"])
        return store.q1("SELECT * FROM approvals WHERE id=?", (approval_id,))

    # execution
    async def execute(self, run_id):
        self.wake[run_id] = asyncio.Event()
        try:
            await self._execute(run_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("workflow run failed")
            self._finish(run_id, "failed", f"{exc.__class__.__name__}: {exc}")
        finally:
            self.wake.pop(run_id, None)

    def _finish(self, run_id, status, error=None):
        r = store.get_run(run_id)
        if r is None or r["status"] in ("completed", "failed", "cancelled"):
            return
        store.update("runs", {"id": run_id}, {"status": status, "error": error,
                                               "finished_at": store.now(), "updated_at": store.now()})
        self.publish(run_id, status)
        w = store.get_workflow(r["workflow_id"])
        name = w["name"] if w else r["workflow_id"]
        if status == "failed":
            notify(f"Workflow failed: {name}", error or "", "error", "workflow", f"workflows/{run_id}")

    async def _execute(self, run_id):
        run = store.get_run(run_id)
        defn = store.get_version(run["workflow_id"], run["version"])
        nodes = {n["id"]: n for n in defn["nodes"]}
        edges = defn["edges"]
        incoming = {nid: [e for e in edges if e["to"] == nid] for nid in nodes}
        running = {}
        sem = asyncio.Semaphore(MAX_PARALLEL)

        # interrupted nodes (restart) run again, agent/approval nodes resume waiting
        for nr in store.node_runs(run_id).values():
            if nr["status"] == "running" and nr["node_id"] in nodes:
                store.upsert_node(run_id, nr["node_id"], status="pending")

        while True:
            run = store.get_run(run_id)
            if run["status"] not in ("running", "waiting"):
                for t in running.values():
                    t.cancel()
                return
            states = store.node_runs(run_id)

            def edge_active(e):
                src = states.get(e["from"])
                if not src or src["status"] not in TERMINAL_NODE:
                    return None  # not settled
                cond = e.get("condition") or "always"
                if src["status"] == "skipped":
                    return False
                if cond == "always":
                    return src["status"] == "completed" or (
                        src["status"] == "failed"
                        and nodes[e["from"]].get("on_error") == "continue")
                if cond == "success":
                    return src["status"] == "completed"
                if cond == "error":
                    return src["status"] == "failed"
                out = (src.get("output") or {}).get("result")
                return src["status"] == "completed" and (out is True if cond == "true" else out is False)

            ready, waiting_any = [], False
            for nid in nodes:
                st = states.get(nid, {}).get("status", "pending")
                if st in TERMINAL_NODE or nid in running:
                    continue
                if st == "waiting":
                    waiting_any = True
                    continue
                ins = incoming[nid]
                if not ins:
                    ready.append(nid)
                    continue
                acts = [edge_active(e) for e in ins]
                if any(a is None for a in acts):
                    continue
                if any(acts):
                    ready.append(nid)
                else:
                    store.upsert_node(run_id, nid, status="skipped", finished_at=store.now())
                    self.publish(run_id, "running", nid)

            for nid in ready:
                running[nid] = asyncio.create_task(self._run_node(run_id, nodes[nid], sem, run))

            states = store.node_runs(run_id)
            if not running:
                if all(states.get(n, {}).get("status") in TERMINAL_NODE for n in nodes):
                    failed = [n for n in nodes if states[n]["status"] == "failed"
                              and nodes[n].get("on_error") != "continue"
                              and not any(e["from"] == n and e.get("condition") == "error"
                                          for e in edges)]
                    if failed:
                        self._finish(run_id, "failed", "Failed node(s): " + ", ".join(failed))
                    else:
                        self._finish(run_id, "completed")
                    return
                if any(states.get(n, {}).get("status") == "waiting" for n in nodes):
                    store.update("runs", {"id": run_id}, {"status": "waiting", "updated_at": store.now()})
                    self.publish(run_id, "waiting")
                    ev = self.wake[run_id]
                    ev.clear()
                    try:
                        await asyncio.wait_for(ev.wait(), 5)
                    except asyncio.TimeoutError:
                        pass
                    store.ex("UPDATE runs SET status='running' WHERE id=? AND status='waiting'", (run_id,))
                    # re-check waiting nodes
                    for n in nodes:
                        if store.node_runs(run_id).get(n, {}).get("status") == "waiting":
                            store.upsert_node(run_id, n, status="pending")
                    continue
                # nothing runnable and not finished -> dependency deadlock
                self._finish(run_id, "failed", "No runnable nodes (check the edges)")
                return

            done, _ = await asyncio.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
            for nid in [k for k, t in running.items() if t in done]:
                running.pop(nid)

    async def _run_node(self, run_id, node, sem, run):
        nid = node["id"]
        retry = node.get("retry") or {}
        max_attempts = max(1, min(int(retry.get("max", 1) or 1), 10))
        delay = float(retry.get("delay", 5) or 0)
        prev = store.node_runs(run_id).get(nid) or {}
        attempt = prev.get("attempt") or 0
        async with sem:
            while True:
                attempt += 1
                store.upsert_node(run_id, nid, status="running", attempt=attempt,
                                  started_at=prev.get("started_at") or store.now(), error=None)
                self.publish(run_id, "running", nid)
                ctx = self.context(run_id, run)
                try:
                    timeout = float(node.get("timeout") or 3600)
                    output = await asyncio.wait_for(self.run_node(run_id, node, ctx), timeout)
                    store.upsert_node(run_id, nid, status="completed", output=output,
                                      finished_at=store.now())
                    self.publish(run_id, "running", nid)
                    return
                except Waiting:
                    store.upsert_node(run_id, nid, status="waiting", attempt=attempt - 1)
                    self.publish(run_id, "waiting", nid)
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    msg = "timeout" if isinstance(exc, asyncio.TimeoutError) else str(exc) or exc.__class__.__name__
                    if attempt < max_attempts:
                        store.upsert_node(run_id, nid, status="running", error=f"attempt {attempt}: {msg}")
                        await asyncio.sleep(delay * (2 ** (attempt - 1)))
                        continue
                    store.upsert_node(run_id, nid, status="failed", error=msg[:2000],
                                      finished_at=store.now(), state=None)
                    self.publish(run_id, "running", nid)
                    return

    def context(self, run_id, run):
        nodes = {}
        for nid, nr in store.node_runs(run_id).items():
            out = nr.get("output") or {}
            nodes[nid] = {"status": nr["status"], "output": out.get("text", out.get("result", "")),
                          "data": out, "error": nr.get("error") or ""}
        variables = {}
        for nr in nodes.values():
            if isinstance(nr["data"], dict) and isinstance(nr["data"].get("vars"), dict):
                variables.update(nr["data"]["vars"])
        return {"input": run.get("input") or {}, "nodes": nodes, "vars": variables,
                "run": {"id": run_id, "workflow": run["workflow_id"]},
                "now": datetime.now(timezone.utc).isoformat()}

    # node implementations -----------------------------------------------------

    async def run_node(self, run_id, node, ctx):
        t = node["type"]
        cfg = render(node.get("config") or {}, ctx)
        if t == "trigger":
            return {"text": json.dumps(ctx["input"], ensure_ascii=False)}
        if t == "set":
            return {"vars": cfg.get("vars") or {}, "text": ""}
        if t == "delay":
            await asyncio.sleep(min(float(cfg.get("seconds") or 1), 86400))
            return {"text": ""}
        if t == "condition":
            return {"result": evaluate(cfg)}
        if t == "notify":
            notify(cfg.get("title") or "Workflow", cfg.get("body") or "", cfg.get("level") or "info",
                   "workflow", f"workflows/{run_id}")
            return {"text": cfg.get("title") or ""}
        if t == "approval":
            return self._approval(run_id, node, cfg)
        if t == "agent":
            return await self._agent(run_id, node, cfg)
        if t == "llm":
            from app.agents.llm import LLMError, complete
            pseudo = {"id": f"workflow:{run_id}", "provider": cfg.get("provider") or "splash",
                      "model": cfg.get("model") or None,
                      "temperature": float(cfg.get("temperature") or 0.3),
                      "max_tokens": int(cfg.get("max_tokens") or 4096), "reasoning": "auto"}
            msgs = ([{"role": "system", "content": cfg["system"]}] if cfg.get("system") else []) + \
                [{"role": "user", "content": cfg.get("prompt") or ""}]
            try:
                run_wf = store.get_run(run_id)
                text, usage, cost = await complete(pseudo, msgs, {"source": "workflow", "agent_id": None,
                                                                  "workflow_id": run_wf["workflow_id"] if run_wf else None})
            except LLMError as exc:
                raise NodeError(str(exc))
            return {"text": re.sub(r"(?s)<think>.*?</think>", "", text).strip(), "usage": usage}
        if t == "shell":
            from app.agents import tools
            ws = cfg.get("workspace") or str(tools.default_workspace(f"workflow-{store.get_run(run_id)['workflow_id']}"))
            if cfg.get("workspace"):
                ws = str(tools.validate_workspace(ws))
            out = await tools.run_process(["/bin/zsh" if __import__("os").path.exists("/bin/zsh") else "/bin/sh",
                                           "-c", cfg.get("command") or "true"], ws,
                                          int(cfg.get("timeout") or 300), network=bool(cfg.get("network")))
            code = int(out.split("\n", 1)[0].replace("exit code ", "") or 0)
            text = out.split("\n", 1)[1] if "\n" in out else ""
            if code != 0 and not cfg.get("allow_failure"):
                raise NodeError(f"exit code {code}: {text[-500:]}")
            return {"text": text, "exit_code": code}
        if t == "http":
            method = (cfg.get("method") or "GET").upper()
            headers = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
            if cfg.get("secret_ref"):
                from app.services import vault
                secret = vault.get_secret(cfg["secret_ref"])
                if not secret:
                    raise NodeError("secret not found in vault")
                headers = {**headers, "Authorization": f"Bearer {secret}"}
            async with httpx.AsyncClient(timeout=60, follow_redirects=False) as c:
                r = await c.request(method, cfg.get("url") or "", headers=headers,
                                    content=cfg.get("body") if isinstance(cfg.get("body"), str) else None,
                                    json=cfg.get("body") if isinstance(cfg.get("body"), (dict, list)) else None)
            if r.status_code >= 400 and not cfg.get("allow_failure"):
                raise NodeError(f"HTTP {r.status_code}: {r.text[:300]}")
            return {"text": r.text[:200_000], "status": r.status_code}
        raise NodeError(f"unknown node type {t}")

    def _approval(self, run_id, node, cfg):
        a = store.q1("SELECT * FROM approvals WHERE run_id=? AND node_id=? ORDER BY created_at DESC",
                     (run_id, node["id"]))
        if a and a["status"] == "approved":
            return {"result": True, "text": a.get("note") or "approved", "by": a["decided_by"]}
        if a and a["status"] == "rejected":
            raise NodeError("rejected" + (f": {a['note']}" if a.get("note") else ""))
        if not a or a["status"] == "cancelled":
            run = store.get_run(run_id)
            w = store.get_workflow(run["workflow_id"])
            aid = store.new_id()
            store.insert("approvals", {"id": aid, "run_id": run_id, "node_id": node["id"],
                                       "workflow_id": run["workflow_id"],
                                       "title": cfg.get("title") or node.get("name") or "Approve workflow step",
                                       "details": (cfg.get("details") or "")[:20000],
                                       "status": "pending", "created_at": store.now()})
            notify(f"Approval needed: {w['name'] if w else ''}", cfg.get("title") or "", "warning",
                   "workflow", f"wf-approval:{aid}")
            self.publish(run_id, "waiting", node["id"])
        raise Waiting()

    async def _agent(self, run_id, node, cfg):
        from app.agents import store as astore, tools
        from app.agents.runtime import runtime
        nr = store.node_runs(run_id).get(node["id"]) or {}
        state = nr.get("state") or {}
        tid = state.get("task_id")
        if not tid:
            agent = astore.get_agent(cfg.get("agent_id") or "")
            if agent is None or not agent["enabled"]:
                raise NodeError("agent not found or disabled")
            ws = cfg.get("workspace") or agent["workspace"] or str(tools.default_workspace(agent["id"]))
            if cfg.get("workspace"):
                ws = str(tools.validate_workspace(ws))
            run = store.get_run(run_id)
            t = astore.create_task(agent["id"], cfg.get("prompt") or "", node.get("name"),
                                   workspace=ws, tag=f"workflow:{run['workflow_id']}",
                                   created_by=f"workflow:{run_id}")
            tid = t["id"]
            store.upsert_node(run_id, node["id"], state={"task_id": tid})
            runtime.notify()
        while True:
            t = astore.get_task(tid)
            if t is None:
                raise NodeError("agent task disappeared")
            if t["status"] == "completed":
                store.upsert_node(run_id, node["id"], state={"task_id": tid})
                return {"text": t["result"] or "", "task_id": tid}
            if t["status"] in ("failed", "cancelled"):
                store.upsert_node(run_id, node["id"], state=None)
                raise NodeError(f"agent task {t['status']}: {t['error'] or ''}")
            await asyncio.sleep(1)

    # scheduler ------------------------------------------------------------------

    def reschedule(self, wid):
        w = store.get_workflow(wid)
        sched = schedule_of(w["definition"]) if w and w["enabled"] else None
        nxt = cron.next_time(sched[0], datetime.now(timezone.utc), sched[1]).astimezone(
            timezone.utc).isoformat() if sched else None
        store.update("workflows", {"id": wid}, {"next_run": nxt})
        return nxt

    def tick(self, now=None):
        now = now or datetime.now(timezone.utc)
        fired = []
        for w in store.q("SELECT * FROM workflows WHERE enabled=1 AND next_run IS NOT NULL"):
            if datetime.fromisoformat(w["next_run"]) <= now:
                active = store.q1("SELECT id FROM runs WHERE workflow_id=? AND status IN ('running','waiting')",
                                  (w["id"],))
                if not active:  # do not pile up runs
                    fired.append(self.start_run(w["id"], "schedule"))
                self.reschedule(w["id"])
        return fired

    async def _schedule_loop(self):
        for w in store.q("SELECT id FROM workflows"):
            self.reschedule(w["id"]) if not store.q1(
                "SELECT next_run FROM workflows WHERE id=?", (w["id"],))["next_run"] else None
        while not self.stopping:
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.exception("scheduler tick failed")
            await asyncio.sleep(20)


engine = Engine()
