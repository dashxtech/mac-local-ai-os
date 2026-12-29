"""Phase 5 (166): knowledge collections, ingestion, hybrid search, RAG,
projects and workspaces."""
import asyncio
import json
import subprocess
import time

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.agents import store as astore, tools as atools
from app.knowledge import api, embed, ingest, projects, store
from app.services import audit_log

VOCAB = ["bgp", "ospf", "vlan", "firewall", "python", "password", "route", "switch"]


async def fake_embed(texts):
    out = []
    for t in texts:
        low = t.lower()
        out.append([float(low.count(w)) + 0.01 for w in VOCAB])
    return out


@pytest.fixture
def kb(client, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "knowledge.sqlite3")
    monkeypatch.setattr(embed, "SETTINGS_FILE", tmp_path / "ks.json")
    monkeypatch.setattr(embed, "embed", fake_embed)
    monkeypatch.setattr(embed, "enabled", lambda: True)
    monkeypatch.setattr(embed, "model_name", lambda: "fake:vocab")
    monkeypatch.setattr(projects, "PROJECTS_FILE", tmp_path / "projects.json")
    monkeypatch.setattr(projects, "DATA_DIR", tmp_path)
    monkeypatch.setattr(atools, "DATA_DIR", tmp_path)
    monkeypatch.setattr(astore, "DB_PATH", tmp_path / "agents.sqlite3")
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    for r in (api.router, projects.router, projects.ws_router):
        client.app.include_router(r)
    yield client, tmp_path
    store.close()
    astore.close()


def coll(c, name="Net docs"):
    r = c.post("/api/v1/knowledge/collections", headers=HEADERS, json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_chunking_keeps_lines_and_headings():
    text = "# Intro\n" + "\n".join(f"line {i} " + "x" * 50 for i in range(100)) + "\n# End\nbye"
    chunks = ingest.chunk_text(text, 600)
    assert len(chunks) > 5
    assert chunks[0]["start_line"] == 1 and chunks[0]["heading"] == "Intro"
    assert chunks[-1]["end_line"] == 103 and "bye" in chunks[-1]["text"]


def test_vector_scoring_matches_python():
    import array
    m = array.array("f", store.normalize([1, 0, 0]) + store.normalize([0, 1, 1]))
    s = store.dot_all(m, 3, [0, 1, 1])
    assert s[1] > 0.99 and abs(s[0]) < 1e-6


def test_text_upload_and_hybrid_search(kb):
    c, _ = kb
    cid = coll(c)
    c.post(f"/api/v1/knowledge/collections/{cid}/text", headers=HEADERS,
           json={"title": "bgp.md", "text": "# BGP\nBGP route reflectors reduce iBGP mesh. route route"})
    r = c.post(f"/api/v1/knowledge/collections/{cid}/upload", headers={
        **HEADERS, "X-Filename": "vlan.txt"}, content="VLAN 10 on switch core, firewall zone".encode())
    assert r.status_code == 201 and r.json()["changed"]
    # same content again -> unchanged
    r = c.post(f"/api/v1/knowledge/collections/{cid}/upload", headers={
        **HEADERS, "X-Filename": "vlan.txt"}, content="VLAN 10 on switch core, firewall zone".encode())
    assert r.json()["changed"] is False
    hits = c.post("/api/v1/knowledge/search", headers=HEADERS,
                  json={"query": "route reflector", "collections": [cid]}).json()["results"]
    assert hits[0]["title"] == "bgp.md" and hits[0]["start_line"] == 1
    sem = c.post("/api/v1/knowledge/search", headers=HEADERS,
                 json={"query": "firewall switch", "collections": [cid], "mode": "semantic"}).json()
    assert sem["results"][0]["title"] == "vlan.txt"
    cols = c.get("/api/v1/knowledge/collections", headers=HEADERS).json()["collections"]
    assert cols[0]["documents"] == 2 and cols[0]["embedded"] == cols[0]["chunks"]


def wait_job(c, jid):
    for _ in range(100):
        j = c.get(f"/api/v1/knowledge/jobs/{jid}", headers=HEADERS).json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_git_repo_indexing_and_sync(kb):
    c, tmp = kb
    repo = tmp / "workspaces" / "repo"
    repo.mkdir(parents=True)
    (repo / "app.py").write_text("def ospf():\n    return 'ospf area 0'\n")
    (repo / "README.md").write_text("# Repo\nPython tools for OSPF")
    (repo / "secret.key").write_text("nope")
    (repo / ".gitignore").write_text("ignored.md\n")
    (repo / "ignored.md").write_text("should not be indexed")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    cid = coll(c, "Repo")
    r = c.post(f"/api/v1/knowledge/collections/{cid}/folder", headers=HEADERS,
               json={"path": str(repo)})
    assert r.status_code == 202, r.text
    assert wait_job(c, r.json()["job_id"])["status"] == "completed"
    docs = c.get(f"/api/v1/knowledge/collections/{cid}/documents", headers=HEADERS).json()["documents"]
    titles = sorted(d["title"] for d in docs)
    assert titles == [".gitignore", "README.md", "app.py"] or titles == ["README.md", "app.py"]
    (repo / "app.py").unlink()
    r = c.post(f"/api/v1/knowledge/collections/{cid}/folder", headers=HEADERS, json={"path": str(repo)})
    wait_job(c, r.json()["job_id"])
    docs = c.get(f"/api/v1/knowledge/collections/{cid}/documents", headers=HEADERS).json()["documents"]
    assert "app.py" not in [d["title"] for d in docs]
    assert c.post(f"/api/v1/knowledge/collections/{cid}/folder", headers=HEADERS,
                  json={"path": "/etc"}).status_code == 422


def test_rag_in_chat_with_citations(kb, fake):  # noqa: F811
    c, _ = kb
    cid = coll(c)
    c.post(f"/api/v1/knowledge/collections/{cid}/text", headers=HEADERS,
           json={"title": "ospf.md", "text": "OSPF area 0 is the backbone area."})
    r = c.post("/api/v1/ai/chat", headers=HEADERS, json={
        "messages": [{"role": "user", "content": "What is OSPF area 0?"}], "knowledge": [cid]})
    assert r.status_code == 200, r.text
    assert "event: sources" in r.text and "ospf.md" in r.text
    sent = fake.requests[-1]["messages"]
    assert sent[0]["role"] == "system" and "[1] ospf.md" in sent[0]["content"]


def test_rag_secrets_blocked_for_cloud(kb, monkeypatch):
    c, _ = kb
    cid = coll(c)
    c.post(f"/api/v1/knowledge/collections/{cid}/text", headers=HEADERS,
           json={"title": "cfg", "text": "router bgp\n password=SuperSecret123 bgp route"})
    from app.providers.cli import CLI_PROVIDERS
    monkeypatch.setattr(CLI_PROVIDERS["claude_code"], "available", lambda: True)
    r = c.post("/api/v1/ai/chat", headers=HEADERS, json={
        "provider": "claude_code",
        "messages": [{"role": "user", "content": "bgp route"}], "knowledge": [cid],
        "masking": "off"})
    assert r.status_code == 422 and "Sensitive" in r.text


def test_agent_search_knowledge_tool(kb):
    c, tmp = kb
    cid = coll(c)
    c.post(f"/api/v1/knowledge/collections/{cid}/text", headers=HEADERS,
           json={"title": "fw.md", "text": "Palo Alto firewall policy allows SSH from mgmt."})
    out = asyncio.run(atools.execute("search_knowledge", {"query": "firewall"}, {}, str(tmp)))
    assert "[1] fw.md" in out and "Palo Alto" in out


def test_embedding_settings_must_be_local(kb):
    c, _ = kb
    assert c.put("/api/v1/knowledge/settings", headers=HEADERS,
                 json={"provider": "conn:nope", "model": "x"}).status_code == 422


def test_projects_and_workspace_git(kb):
    c, tmp = kb
    folder = tmp / "workspaces" / "proj"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("one\n")
    r = c.post("/api/v1/projects", headers=HEADERS,
               json={"name": "Core Network", "folder": str(folder), "goal": "Harden core"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    from app.agents import runtime as rt
    rt.seed_defaults()
    r = c.post(f"/api/v1/projects/{pid}/tasks", headers=HEADERS,
               json={"input": "Review configs", "agent_id": "security"})
    assert r.status_code == 201, r.text
    t = astore.get_task(r.json()["id"])
    assert t["workspace"] == str(folder.resolve()) and "Harden core" in t["input"]
    assert c.get("/api/v1/projects", headers=HEADERS).json()["projects"][0]["tasks"] == {"queued": 1}

    ws = {w["id"]: w for w in c.get("/api/v1/workspaces", headers=HEADERS).json()["workspaces"]}
    wid = f"project:{pid}"
    assert wid in ws and not ws[wid]["git"]
    assert c.post("/api/v1/workspaces/git/init", headers=HEADERS, json={"id": wid}).status_code == 200
    assert c.post("/api/v1/workspaces/git/commit", headers=HEADERS,
                  json={"id": wid, "message": "base"}).status_code == 200
    (folder / "a.txt").write_text("changed by agent\n")
    g = c.get("/api/v1/workspaces/git", headers=HEADERS, params={"id": wid}).json()
    assert "changed by agent" in g["diff"]
    assert c.post("/api/v1/workspaces/git/revert", headers=HEADERS,
                  json={"id": wid}).status_code == 200
    assert (folder / "a.txt").read_text() == "one\n"
    f = c.get("/api/v1/workspaces/files", headers=HEADERS, params={"id": wid, "path": "a.txt"}).json()
    assert f["content"] == "one\n"
    assert c.get("/api/v1/workspaces/files", headers=HEADERS,
                 params={"id": wid, "path": "../.."}).status_code == 400


def test_project_goals_deadline_and_activity(kb):
    c = kb[0] if isinstance(kb, tuple) else kb
    r = c.post("/api/v1/projects", headers=HEADERS,
               json={"name": "Launch site", "goal": "Ship v1", "deadline": "2027-01-31"})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert c.post("/api/v1/projects", headers=HEADERS,
                  json={"name": "Bad", "deadline": "31.01.2027"}).status_code == 422
    g = c.post(f"/api/v1/projects/{pid}/goals", headers=HEADERS, json={"text": "Write pricing page", "due": "2027-01-10"})
    assert g.status_code == 201, g.text
    gid = g.json()["id"]
    c.post(f"/api/v1/projects/{pid}/goals", headers=HEADERS, json={"text": "Security review"})
    r = c.put(f"/api/v1/projects/{pid}/goals/{gid}", headers=HEADERS,
              json={"text": "Write pricing page", "due": "2027-01-10", "done": True})
    assert r.json()["done"] and r.json()["done_at"]
    from app.agents import runtime as rt
    rt.seed_defaults()
    t = c.post(f"/api/v1/projects/{pid}/tasks", headers=HEADERS, json={"input": "Check the pricing page"})
    assert t.status_code == 201
    from app.agents import store as astore
    task = astore.get_task(t.json()["id"])
    assert "Open milestones:\n- Security review" in task["input"] and "deadline: 2027-01-31" in task["input"]
    d = c.get(f"/api/v1/projects/{pid}", headers=HEADERS).json()
    assert (d["goals_done"], d["goals_total"]) == (1, 2)
    assert d["tasks"][0]["title"] == "Check the pricing page"
    texts = [a["text"] for a in d["activity"]]
    assert "Goal done: Write pricing page" in texts and any("started: Check the pricing page" in x for x in texts)
    lst = c.get("/api/v1/projects", headers=HEADERS).json()["projects"][0]
    assert lst["goals_total"] == 2 and "history" not in lst
    c.put(f"/api/v1/projects/{pid}", headers=HEADERS, json={"name": "Launch site", "status": "done", "deadline": "2027-01-31"})
    assert "Project marked as done" in [a["text"] for a in c.get(f"/api/v1/projects/{pid}", headers=HEADERS).json()["activity"]]
    assert c.delete(f"/api/v1/projects/{pid}/goals/{gid}", headers=HEADERS).status_code == 204
    assert c.get(f"/api/v1/projects/{pid}", headers=HEADERS).json()["goals_total"] == 1


def test_collection_access_per_agent(kb):
    c, tmp = kb
    cid = coll(c)
    c.post(f"/api/v1/knowledge/collections/{cid}/text", headers=HEADERS,
           json={"title": "hr.md", "text": "Salary bands for the firewall team."})
    r = c.put(f"/api/v1/knowledge/collections/{cid}", headers=HEADERS,
              json={"name": "Test", "description": "", "agents": ["research"], "set_agents": True})
    assert r.json()["agents"] == ["research"]
    out = asyncio.run(atools.execute("search_knowledge", {"query": "firewall"}, {"id": "research"}, str(tmp)))
    assert "hr.md" in out
    out = asyncio.run(atools.execute("search_knowledge", {"query": "firewall"}, {"id": "developer"}, str(tmp)))
    assert "No knowledge collections" in out
    with pytest.raises(atools.ToolError):
        asyncio.run(atools.execute("search_knowledge", {"query": "x", "collection": cid}, {"id": "developer"}, str(tmp)))
    # renaming without set_agents keeps the access list; None opens it again
    c.put(f"/api/v1/knowledge/collections/{cid}", headers=HEADERS, json={"name": "Renamed", "description": ""})
    assert store.get_collection(cid)["agents"] == ["research"]
    c.put(f"/api/v1/knowledge/collections/{cid}", headers=HEADERS,
          json={"name": "Renamed", "description": "", "agents": None, "set_agents": True})
    assert store.get_collection(cid)["agents"] is None
