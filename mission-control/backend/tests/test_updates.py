"""New versions of CLIs, models, MCP servers, add-ons and node agents."""
import asyncio
import hashlib
import importlib.util
import json
import subprocess
import sys

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import (addon_updates, cli_updates, engine_install as ei, engine_updates as eu, mcp_updates,
                          model_hub, model_updates, updates)


@pytest.fixture
def web(monkeypatch):
    """Answers of the makers' sites: {address: text, dict or status}."""
    pages = {}

    def handler(request):
        page = pages.get(str(request.url).split("?")[0], 404)
        if isinstance(page, int):
            return httpx.Response(page)
        return httpx.Response(200, text=page) if isinstance(page, str) else httpx.Response(200, json=page)
    monkeypatch.setattr(ei, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(eu, "POLL", 0.01)
    monkeypatch.setattr(model_hub, "hf_client", lambda: httpx.AsyncClient(
        base_url="https://huggingface.co", transport=httpx.MockTransport(handler)))
    ei.JOBS.clear()
    yield pages
    ei.JOBS.clear()


async def _do(source, key, action="update"):
    """Presses Update (or Go back) and waits for the end."""
    item = next(i for i in await updates._items(source) if i["key"] == key)
    work = (lambda job: updates._run(source, item, job)) if action == "update" else (lambda job: source.previous(item, job))
    job = ei.start(key, action, work)
    for _ in range(1000):
        if job["state"] != "running":
            return job
        await asyncio.sleep(0.01)
    raise AssertionError("job did not finish")


# ---- CLIs -----------------------------------------------------------------------------------

@pytest.mark.parametrize("cli, real, expected", [
    ("codex", "opt/homebrew/Caskroom/codex/0.178.0/codex", ("brew", "codex")),
    ("claude_code", "opt/homebrew/Caskroom/claude-code@latest/2.1.3/claude", ("brew", "claude-code@latest")),
    ("codex", "opt/homebrew/Cellar/codex/0.178.0/bin/codex", ("formula", "codex")),
    ("codex", "opt/homebrew/lib/node_modules/@openai/codex/bin/codex.js", ("npm", "opt/homebrew")),
    ("claude_code", "h/.local/share/claude/versions/2.1.3", ("own", None)),
    ("codex", "h/.codex/packages/standalone/releases/0.1/bin/codex", ("own", None)),
    ("codex", "h/.bun/install/global/node_modules/@openai/codex/bin/codex.js", ("bun", "@openai/codex")),
])
def test_each_cli_is_updated_the_way_it_was_installed(tmp_path, cli, real, expected):
    target = tmp_path / real
    target.parent.mkdir(parents=True)
    target.write_text("")
    link = tmp_path / "bin"
    link.symlink_to(target)
    kind, detail = cli_updates.how(cli, str(link))
    assert kind == expected[0]
    assert detail == (str(tmp_path / expected[1]) if kind == "npm" else expected[1])


def test_unknown_and_app_copies_are_left_alone(tmp_path):
    inside = tmp_path / "Codex.app/Contents/Resources/codex"
    inside.parent.mkdir(parents=True)
    inside.write_text("")
    assert cli_updates.how("codex", str(inside)) == (None, "It is part of the Codex app and is updated together with it.")
    assert cli_updates.how("codex", str(tmp_path / "codex"))[0] is None
    agy = tmp_path / "agy"
    agy.write_text("")
    assert cli_updates.how("antigravity", str(agy)) == ("own", None)


@pytest.fixture
def codex(tmp_path, monkeypatch, web):
    """Codex installed with Homebrew's cask."""
    from app.providers import cli, model_catalog
    st = {"calls": [], "works": True}
    link = tmp_path / "bin/codex"
    link.parent.mkdir()

    def put(version):
        p = tmp_path / f"Caskroom/codex/{version}/codex"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"#!/bin/sh\necho codex-cli {version}\n")
        p.chmod(0o755)
        link.unlink(missing_ok=True)
        link.symlink_to(p)

    async def brew(*args, timeout=600):
        st["calls"].append(args)
        if args[0] == "upgrade" and st["works"]:
            put("0.180.0")
        return 0, "Warning: not upgrading"

    async def refresh(provider_id):
        st["calls"].append(("models", provider_id))
        return True
    put("0.178.0")
    monkeypatch.setattr(eu, "brew", brew)
    monkeypatch.setattr(model_catalog, "refresh", refresh)
    monkeypatch.setattr(cli, "find_binary", lambda name: str(link) if name == "codex" else None)
    web[cli_updates.CASK.format(letter="c", token="codex")] = 'cask "codex" do\n  arch arm: "a"\n\n  version "0.180.0"\n'
    return st


def test_cli_update_with_homebrew(codex):
    asyncio.run(updates.check_all(["cli"]))
    [v] = asyncio.run(updates.listing(["cli"]))
    assert (v["name"], v["kind"], v["installed"], v["latest"], v["available"]) == \
        ("OpenAI Codex", "Homebrew", "0.178.0", "0.180.0", True)
    job = asyncio.run(_do(cli_updates.CLIS, "cli:codex"))
    assert job["state"] == "done" and "from 0.178.0 to 0.180.0" in job["note"]
    assert codex["calls"] == [("update", "--quiet"), ("upgrade", "--cask", "codex"), ("models", "codex")]
    [v] = asyncio.run(updates.listing(["cli"]))
    assert v["installed"] == "0.180.0" and not v["available"]


def test_cli_update_that_changes_nothing_is_a_failure(codex):
    codex["works"] = False
    job = asyncio.run(_do(cli_updates.CLIS, "cli:codex"))
    assert job["state"] == "failed" and "is still 0.178.0" in job["error"]


def test_claude_follows_its_own_channel(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_updates.Path, "home", lambda: tmp_path)
    assert cli_updates.claude_channel() == "latest"
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text('{"autoUpdatesChannel": "stable"}')
    assert cli_updates.claude_channel() == "stable"


# ---- models -----------------------------------------------------------------------------------

OLD, NEW = "a" * 40, "b" * 40
REPO = "maker/Model-8bit"


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def models(tmp_path, monkeypatch, web):
    cache, profiles = tmp_path / "hub", tmp_path / "models"
    profiles.mkdir()
    folder = cache / "models--maker--Model-8bit"
    st = {"profiles": profiles, "folder": folder, "active": tmp_path / "start-splash.sh", "damaged": False,
          "new": {"config.json": "{}", "model.safetensors": "new", "README.md": "hello"}}

    def snapshot(rev, files):
        for name, text in files.items():
            blob, link = folder / "blobs" / _sha(text), folder / "snapshots" / rev / name
            blob.parent.mkdir(parents=True, exist_ok=True)
            link.parent.mkdir(parents=True, exist_ok=True)
            blob.write_text(text)
            link.unlink(missing_ok=True)
            link.symlink_to(blob)

    def page(rev, files):
        return {"sha": rev, "lastModified": "2026-12-20T10:00:00.000Z",
                "siblings": [{"rfilename": n, "blobId": _sha(t), "size": len(t)} for n, t in files.items()]}

    def site(new=None):
        st["new"] = new or st["new"]
        web[f"https://huggingface.co/api/models/{REPO}/revision/main"] = page(NEW, st["new"])
    old = {"config.json": "{}", "model.safetensors": "old", "README.md": "hi", "extra.bin": "skipped"}
    snapshot(OLD, {k: v for k, v in old.items() if k != "extra.bin"})
    web[f"https://huggingface.co/api/models/{REPO}/revision/{OLD}"] = page(OLD, old)
    site()
    st["site"] = site

    async def run(argv, timeout=600, env=None):
        st["argv"] = argv
        names = argv[3:argv.index("--revision")]
        snapshot(NEW, {n: "junk" if st["damaged"] else st["new"][n] for n in names})
        return 0, ""
    monkeypatch.setattr(ei, "run", run)
    monkeypatch.setattr(model_hub, "HF_CACHE", cache)
    monkeypatch.setattr(model_hub, "PROFILES_DIR", profiles)
    monkeypatch.setattr(model_hub, "ACTIVE_PROFILE", st["active"])
    monkeypatch.setattr(model_hub, "hf_binary", lambda: "/bin/hf")
    monkeypatch.setattr(model_updates, "KEEP_FREE", 0)
    return st


def _profile(rev, extra=""):
    return f"#!/bin/bash\nexec splash serve \\\n  --model {REPO} \\\n  --revision {rev} \\\n  --offline{extra}\n"


def test_a_new_readme_is_not_a_new_model(models):
    models["site"]({"config.json": "{}", "model.safetensors": "old", "README.md": "changed", "extra.bin": "skipped"})
    asyncio.run(updates.check_all(["model"]))
    [v] = asyncio.run(updates.listing(["model"]))
    assert v["latest"] == v["installed"] == OLD[:8] and not v["available"]


def test_unused_model_update_moves_main_and_skips_files_you_left_out(models):
    models["site"]({"config.json": "{}", "model.safetensors": "new", "README.md": "x", "extra.bin": "skipped too"})
    key = f"model:{REPO}@{OLD[:12]}"
    job = asyncio.run(_do(model_updates.MODELS, key))
    assert job["state"] == "done", job
    assert models["argv"][3:5] == ["config.json", "model.safetensors"] and "extra.bin" not in models["argv"]
    assert (models["folder"] / "refs/main").read_text() == NEW
    [v] = asyncio.run(updates.listing(["model"]))
    assert asyncio.run(model_updates.plan(REPO, OLD))["size"] == 0      # its files are all here now
    assert v["installed"] == NEW[:8] and not v["available"] and v["job"]["state"] == "done"


def test_damaged_download_changes_nothing(models):
    models["damaged"] = True
    (models["profiles"] / "v1.sh").write_text(_profile(OLD))
    job = asyncio.run(_do(model_updates.MODELS, f"model:{REPO}@{OLD[:12]}"))
    assert job["state"] == "failed" and OLD in (models["profiles"] / "v1.sh").read_text()


@pytest.fixture
def splash(models, monkeypatch):
    """v1 is active, v2 uses the same model with other settings."""
    from app.services import model_manager, model_operations as ops
    v1, v2 = models["profiles"] / "v1.sh", models["profiles"] / "v2.sh"
    v1.write_text(_profile(OLD))
    v2.write_text(_profile(OLD, " --max-context 8K"))
    models["active"].write_text(v1.read_text())
    models["starts"] = True
    monkeypatch.setattr(model_manager, "PROFILES", models["profiles"])
    monkeypatch.setattr(model_manager, "ACTIVE", models["active"])

    async def quiet(engine_id):
        return None

    async def create(body):
        ok = models["starts"]
        if ok:
            models["active"].write_text((models["profiles"] / f"{body.profile}.sh").read_text())
        ops.operations["x"] = {"id": "x", "status": "completed" if ok else "failed"}
        return {"id": "x"}
    monkeypatch.setattr(eu, "busy", quiet)
    monkeypatch.setattr(ops, "create_operation", create)
    monkeypatch.setattr(ops, "operations", {})
    return models


def test_active_model_is_switched_and_can_go_back(splash):
    job = asyncio.run(_do(model_updates.MODELS, f"model:{REPO}@{OLD[:12]}"))
    assert job["state"] == "done", job
    for f in (splash["active"], splash["profiles"] / "v1.sh", splash["profiles"] / "v2.sh"):
        assert NEW in f.read_text() and OLD not in f.read_text()
    [v] = asyncio.run(updates.listing(["model"]))
    assert v["previous"] == OLD[:8] and v["active"]
    job = asyncio.run(_do(model_updates.MODELS, f"model:{REPO}@{NEW[:12]}", "previous"))
    assert job["state"] == "done" and OLD in splash["active"].read_text()


def test_splash_that_does_not_start_keeps_the_old_model(splash):
    before = (splash["profiles"] / "v1.sh").read_bytes()
    splash["starts"] = False
    job = asyncio.run(_do(model_updates.MODELS, f"model:{REPO}@{OLD[:12]}"))
    assert job["state"] == "failed" and "old one is used again" in job["error"]
    assert (splash["profiles"] / "v1.sh").read_bytes() == before == splash["active"].read_bytes()
    assert OLD in (splash["profiles"] / "v2.sh").read_text()


def test_ollama_models_are_compared_by_checksum(web, monkeypatch):
    from app.services import engines
    body = '{"layers": []}'
    monkeypatch.setattr(engines, "local_engines", lambda: [
        {"id": "conn:1", "name": "Ollama", "type": "ollama", "base_url": "http://127.0.0.1:11434/v1"}])
    monkeypatch.setattr(engines, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, json={"models": [
        {"name": "same:latest", "digest": _sha(body)}, {"name": "old:7b", "digest": "0" * 64},
        {"name": "mine:latest", "digest": "1" * 64}, {"name": "hf.co/a/b:Q4", "digest": "2" * 64}]})))
    web["https://registry.ollama.ai/v2/library/same/manifests/latest"] = body
    web["https://registry.ollama.ai/v2/library/old/manifests/7b"] = body
    asyncio.run(updates.check_all(["ollama"]))
    found = {v["name"]: v["available"] for v in asyncio.run(updates.listing(["ollama"]))}
    assert found == {"same:latest": False, "old:7b": True, "mine:latest": False}


# ---- MCP servers ---------------------------------------------------------------------------------

@pytest.fixture
def servers(tmp_path, monkeypatch, web):
    from app.integrations import mcp
    monkeypatch.setattr(mcp, "FILE", tmp_path / "mcp.json")
    monkeypatch.setenv("npm_config_cache", str(tmp_path / "npm"))
    st = {"ok": True, "mcp": mcp}

    async def refresh(server):
        mcp.update(server["id"], last_ok="now" if st["ok"] else None, last_error=None if st["ok"] else "boom")
        return {"ok": True, "tools": 1} if st["ok"] else {"ok": False, "error": "boom"}
    monkeypatch.setattr(mcp, "refresh", refresh)
    web["https://registry.npmjs.org/@maker/server/latest"] = {"version": "2.0.0"}
    s = mcp.add({"name": "Notes", "transport": "stdio", "command": "npx", "args": ["-y", "@maker/server", "/tmp"],
                 "last_ok": "before"})
    # the folder npx really uses (checked with npm 10)
    assert hashlib.sha512(b"@modelcontextprotocol/server-memory").hexdigest()[:16] == "15b07286cbcc3329"
    pkg = tmp_path / "npm/_npx" / hashlib.sha512(b"@maker/server").hexdigest()[:16] / "node_modules/@maker/server"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text('{"version": "1.4.0"}')
    st["id"] = s["id"]
    return st


def test_mcp_program_update_and_going_back(servers):
    key = "mcp:" + servers["id"]
    job = asyncio.run(_do(mcp_updates.SERVERS, key))
    assert job["state"] == "done", job
    assert servers["mcp"].get(servers["id"])["args"] == ["-y", "@maker/server@2.0.0", "/tmp"]
    [v] = asyncio.run(updates.listing(["mcp"]))
    assert (v["installed"], v["previous"], v["available"]) == ("2.0.0", "1.4.0", False)
    asyncio.run(_do(mcp_updates.SERVERS, key, "previous"))
    assert servers["mcp"].get(servers["id"])["args"][1] == "@maker/server@1.4.0"


def test_mcp_version_that_does_not_work_is_taken_back(servers):
    servers["ok"] = False
    job = asyncio.run(_do(mcp_updates.SERVERS, "mcp:" + servers["id"]))
    s = servers["mcp"].get(servers["id"])
    assert job["state"] == "failed" and s["args"][1] == "@maker/server" and s["last_ok"] == "before"


def test_mcp_commands_that_are_not_ours_to_change():
    def p(command, *args):
        return mcp_updates.program({"transport": "stdio", "command": command, "args": list(args)})
    assert p("npx", "-y", "@a/b@latest") == ("npx", 1, "@a/b", "latest")
    assert p("/opt/homebrew/bin/uvx", "mcp-server-git", "--repository", "x") == ("uvx", 0, "mcp-server-git", "")
    assert p("npx", "--package", "a", "b") is None and p("python", "x.py") is None
    assert p("npx", "./local") is None and p("uvx", "git+https://x/y") is None
    assert mcp_updates.program({"transport": "http", "url": "https://x"}) is None


# ---- add-ons ----------------------------------------------------------------------------------------

def test_voice_engine_that_stops_speaking_is_put_back(tmp_path, monkeypatch, web):
    from app.services import voice
    site = tmp_path / "tts/lib/python3.13/site-packages"
    site.mkdir(parents=True)
    calls = []

    def put(version):
        for d in site.glob("mlx_audio-*"):
            d.rmdir()
        (site / f"mlx_audio-{version}.dist-info").mkdir()
    put("0.3.0")

    async def run(argv, timeout=600, env=None):
        calls.append(argv[2])
        if argv[2] == "freeze":
            return 0, "Using Python\nmlx-audio==0.3.0\nnumpy==2.0\n"
        if argv[2] == "install":
            put("0.3.0" if "-r" in argv else "0.4.0")
        return 0, ""
    spoken = {"ok": False}

    async def speak(text, lang, **kw):
        if not spoken["ok"]:
            raise RuntimeError("no")
        return b"wav", 1
    monkeypatch.setattr(voice, "TTS_DIR", tmp_path / "tts")
    monkeypatch.setattr(voice, "_uv", lambda: "/bin/uv")
    monkeypatch.setattr(voice, "speak", speak)
    monkeypatch.setattr(voice, "voice_downloaded", lambda code, s=None: code == "en")
    monkeypatch.setattr(ei, "run", run)
    web[addon_updates.PYPI] = {"info": {"version": "0.4.0"}}
    job = asyncio.run(_do(addon_updates.ADDONS, addon_updates.VOICE))
    assert job["state"] == "failed" and "Version 0.3.0 is in use again" in job["error"]
    assert addon_updates.voice_engine_version() == "0.3.0"
    assert (tmp_path / "tts/before-update.txt").read_text() == "mlx-audio==0.3.0\nnumpy==2.0\n"
    spoken["ok"] = True
    job = asyncio.run(_do(addon_updates.ADDONS, addon_updates.VOICE))
    assert job["state"] == "done" and addon_updates.voice_engine_version() == "0.4.0"


# ---- node agent ----------------------------------------------------------------------------------------

def _agent(path):
    spec = importlib.util.spec_from_file_location("local_ai_node", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_node_agent_replaces_itself_only_with_a_file_that_works(tmp_path, monkeypatch):
    from app.monitoring.api import AGENT_FILE
    agent = _agent(AGENT_FILE)
    monkeypatch.setattr(agent, "UPDATED", str(tmp_path / "agent.py"))
    started = []
    monkeypatch.setattr(agent.os, "execv", lambda exe, argv: started.append(argv))
    good = b'VERSION = "9.0"\nimport sys\nassert sys.argv[1] == "--check"\n'
    sent = {"code": good}

    class Opener:
        def open(self, url, timeout):
            import io
            return io.BytesIO(sent["code"])
    monkeypatch.setattr(agent.urllib.request, "build_opener", lambda *a: Opener())
    want = {"version": "9.0", "sha256": hashlib.sha256(good).hexdigest()}
    conf = {"server": "https://mac:8443"}
    agent.update(conf, {**want, "sha256": "0" * 64})
    assert "damaged" in agent.update_error and not started
    sent["code"] = b"raise SystemExit('broken')"
    agent.update(conf, {**want, "sha256": hashlib.sha256(sent["code"]).hexdigest()})
    assert "broken" in agent.update_error and not started and not (tmp_path / "agent.py").exists()
    sent["code"] = good
    agent.update(conf, want)
    assert started == [[sys.executable, "-u", str(tmp_path / "agent.py")]]
    started.clear()
    agent.run_updated()             # after a restart the installed file hands over to the newer one
    assert started and started[0][2] == str(tmp_path / "agent.py")
    started.clear()
    (tmp_path / "agent.py").write_text('VERSION = "1.0"\n')
    agent.run_updated()
    assert not started


def test_agent_check_fails_without_the_app(tmp_path):
    from app.monitoring.api import AGENT_FILE
    (tmp_path / "node.json").write_text(json.dumps({"server": "https://127.0.0.1:9", "token": "t", "serve_url": "none"}))
    r = subprocess.run([sys.executable, str(AGENT_FILE), "--check"], capture_output=True, timeout=60,
                       env={"LOCAL_AI_NODE_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"})
    assert r.returncode == 1


def test_node_update_waits_for_the_new_version(tmp_path, monkeypatch, web):
    from app.monitoring import nodes
    from app.services import node_updates
    monkeypatch.setattr(nodes, "_agent_updates", set())
    data = {"nodes": {n: {"id": n, "name": n, "info": {"agent_version": v}} for n, v in (("new", "1.3"), ("old", "1.2"))}}
    monkeypatch.setattr(nodes, "load", lambda: data)
    monkeypatch.setattr(nodes, "save", lambda d: None)
    monkeypatch.setattr(nodes, "agent_version", lambda: "1.4")
    found = {i["key"]: i for i in node_updates.NODES.items()}
    assert found["node:old"]["blocked"] and not found["node:new"]["blocked"]

    async def go():
        task = asyncio.create_task(_do(node_updates.NODES, "node:new"))
        while not nodes._agent_updates:
            await asyncio.sleep(0.01)
        answer = nodes.heartbeat("new", {"agent_version": "1.3"})
        assert answer["update"]["version"] == "1.4" and len(answer["update"]["sha256"]) == 64
        nodes.heartbeat("new", {"agent_version": "1.4"})
        return await task
    job = asyncio.run(go())
    assert job["state"] == "done" and "update" not in nodes.heartbeat("new", {"agent_version": "1.4"})


# ---- API and notifications --------------------------------------------------------------------------------

def test_api(codex, client):  # noqa: F811
    client.app.include_router(updates.router)
    assert client.get("/api/v1/updates").status_code == 401
    r = client.post("/api/v1/updates/check", json={"groups": ["cli"]}, headers=HEADERS)
    assert [i["latest"] for i in r.json()["items"]] == ["0.180.0"]
    assert client.get("/api/v1/updates?group=nope", headers=HEADERS).status_code == 404
    assert client.post("/api/v1/updates/update", json={"key": "cli:nope"}, headers=HEADERS).status_code == 404
    assert client.post("/api/v1/updates/previous", json={"key": "cli:codex"}, headers=HEADERS).status_code == 409


def test_new_cli_version_is_announced_once_and_never_in_local_only(codex, monkeypatch):
    from types import SimpleNamespace
    from app.services import policies
    from app.workflows import notify
    told = []
    monkeypatch.setattr(notify, "notify", lambda title, body, *a: told.append((title, body)))
    monkeypatch.setattr(policies, "load", lambda: SimpleNamespace(local_only=True))
    asyncio.run(eu.check_due())
    assert told == []
    monkeypatch.setattr(policies, "load", lambda: SimpleNamespace(local_only=False))
    asyncio.run(eu.check_due())
    eu.save("cli:codex", tried_at=0)
    asyncio.run(eu.check_due())
    assert told == [("OpenAI Codex 0.180.0 is available",
                     "You have 0.178.0. Update it in Connections > Your AI subscriptions.")]
