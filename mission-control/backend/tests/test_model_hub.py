"""Phase 2 (163) model hub tests: HF API mocked, fake `hf` CLI."""
import json
import time

import httpx
import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import model_hub

REPO = "mlx-community/Qwen4-8B-4bit"
SHA = "a" * 40
DRAFT_SHA = "b" * 40
MUSE = "mlx-community/Muse-Glimmer-1.5-30B-Uncensored-MLX-4bit"
MUSE_DRAFT = "meta-models/Muse-Glimmer-1.5-30B-assistant"
DRAFT_CONFIG = {"model_type": "qwen3", "architectures": ["DFlash2DraftModel"],
                "hidden_size": 6656, "vocab_size": 202048}

CONFIG = {
    "model_type": "qwen3",
    "num_hidden_layers": 36,
    "num_attention_heads": 32,
    "num_key_value_heads": 8,
    "head_dim": 128,
    "max_position_embeddings": 131072,
    "quantization": {"bits": 4, "group_size": 64},
}

FAKE_HF = r'''#!/usr/bin/env python3
import os, sys, time, pathlib
args = sys.argv[1:]
cache = pathlib.Path(args[args.index("--cache-dir") + 1])
if args[0] == "download":
    repo, rev = args[1], args[args.index("--revision") + 1]
    d = cache / ("models--" + repo.replace("/", "--"))
    (d / "blobs").mkdir(parents=True, exist_ok=True)
    (d / "snapshots" / rev).mkdir(parents=True, exist_ok=True)
    if os.environ.get("FAKE_HF_SLOW"):
        (d / "blobs" / "x.incomplete").write_bytes(b"0" * 500)
        time.sleep(30)
    (d / "blobs" / "w").write_bytes(b"0" * 1000)
    (d / "snapshots" / rev / "model.safetensors").write_bytes(b"0" * 1000)
elif args[:2] == ["cache", "verify"]:
    print("verified 1 file")
elif args[:2] == ["cache", "rm"]:
    print(("would remove " if "--dry-run" in args else "removed ") + args[2])
'''

TEMPLATE = """#!/bin/bash
set -e
exec /opt/homebrew/bin/splash serve \\
  --model old/model \\
  --revision %s \\
  --draft-model old/draft \\
  --draft-revision %s \\
  --offline \\
  --host 127.0.0.1 \\
  --port 8000 \\
  --max-context 1024K \\
  --kv-format int8
""" % ("c" * 40, "d" * 40)


def hf_handler(request):
    path = request.url.path
    if path == "/api/models":
        return httpx.Response(200, json=[
            {"id": REPO, "downloads": 10, "likes": 1, "tags": ["mlx", "safetensors"]}])
    if path.startswith(f"/api/models/{REPO}/revision/"):
        return httpx.Response(200, json={
            "id": REPO, "sha": SHA, "tags": ["mlx", "safetensors"],
            "siblings": [
                {"rfilename": "config.json", "size": 2000},
                {"rfilename": "model.safetensors", "size": 1000},
            ]})
    if path.startswith(f"/api/models/{MUSE}/revision/"):
        return httpx.Response(200, json={
            "id": MUSE, "sha": SHA, "tags": ["mlx", "muse_glimmer"],
            "siblings": [{"rfilename": "model.safetensors", "size": 1000}]})
    if path.startswith(f"/api/models/{MUSE_DRAFT}/revision/"):
        return httpx.Response(200, json={
            "id": MUSE_DRAFT, "sha": DRAFT_SHA,
            "tags": ["safetensors", "base_model:drafter:meta-models/Muse-Glimmer-1.5-30B"],
            "siblings": [{"rfilename": "model.safetensors", "size": 700}]})
    if path.startswith(f"/{MUSE}/"):
        return httpx.Response(200, json={
            "model_type": "muse_glimmer", "text_config": {"hidden_size": 6656, "vocab_size": 202048}})
    if path.startswith(f"/{MUSE_DRAFT}/"):
        return httpx.Response(200, json=DRAFT_CONFIG)
    if path.endswith("/config.json"):
        return httpx.Response(200, json=CONFIG)
    if path.startswith("/api/models/gguf/only/revision/"):
        return httpx.Response(200, json={
            "id": "gguf/only", "sha": SHA, "tags": ["gguf"],
            "siblings": [{"rfilename": "m.Q4.gguf", "size": 5}]})
    return httpx.Response(404, json={})


@pytest.fixture
def hub(client, tmp_path, monkeypatch):  # noqa: F811
    client.app.include_router(model_hub.router)
    monkeypatch.setattr(model_hub, "hf_client", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(hf_handler), base_url="https://hf.test"))

    cache = tmp_path / "hub"
    cache.mkdir()
    monkeypatch.setattr(model_hub, "HF_CACHE", cache)
    profiles = tmp_path / "models"
    profiles.mkdir()
    (profiles / "v1.sh").write_text(TEMPLATE)
    monkeypatch.setattr(model_hub, "PROFILES_DIR", profiles)
    monkeypatch.setattr(model_hub, "ACTIVE_PROFILE", tmp_path / "start-splash.sh")
    (tmp_path / "start-splash.sh").write_text(TEMPLATE)
    monkeypatch.setattr(model_hub, "DOWNLOADS_FILE", tmp_path / "downloads.json")
    model_hub.downloads.clear()

    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "hf").write_text(FAKE_HF)
    (bindir / "hf").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    return client, tmp_path


def wait_status(c, job_id, statuses, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        jobs = c.get("/api/v1/models/downloads", headers=HEADERS).json()["downloads"]
        job = next(j for j in jobs if j["id"] == job_id)
        if job["status"] in statuses:
            return job
        time.sleep(0.1)
    raise AssertionError(f"status still {job['status']}")


def test_search(hub):
    c, _ = hub
    r = c.get("/api/v1/models/hub/search?q=qwen", headers=HEADERS)
    assert r.status_code == 200
    assert r.json()["models"][0]["id"] == REPO


def test_model_details_compat_and_memory(hub):
    c, _ = hub
    r = c.get(f"/api/v1/models/hub/model?repo={REPO}&context=131072", headers=HEADERS)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["sha"] == SHA
    assert d["compatibility"]["level"] == "compatible"
    assert d["quantization_bits"] == 4
    m = d["memory"]
    # 36 layers * 8 kv heads * 128 dim * 2 (k,v) * 1 byte (int8)
    assert m["kv_bytes_per_token"] == 36 * 8 * 128 * 2
    assert m["kv_cache_gib"] > 0


def test_gguf_is_incompatible(hub):
    c, _ = hub
    d = c.get("/api/v1/models/hub/model?repo=gguf/only", headers=HEADERS).json()
    assert d["compatibility"]["level"] == "incompatible"


def test_download_verify_profile_and_delete_flow(hub):
    c, tmp = hub
    r = c.post("/api/v1/models/downloads", headers=HEADERS,
               json={"repo": REPO, "revision": SHA})
    assert r.status_code == 201, r.text
    job = wait_status(c, r.json()["id"], {"completed", "failed"})
    assert job["status"] == "completed", job

    v = c.post(f"/api/v1/models/downloads/{job['id']}/verify", headers=HEADERS)
    assert v.json()["verified"] is True

    p = c.post("/api/v1/models/profiles", headers=HEADERS, json={
        "name": "qwen8b", "model": REPO, "revision": SHA,
        "max_context": "128K"})
    assert p.status_code == 201, p.text
    assert p.json()["weights_cached"] is True
    text = (tmp / "models" / "qwen8b.sh").read_text()
    assert f"--model {REPO} \\" in text
    assert f"--revision {SHA} \\" in text
    assert "--draft-model" not in text
    assert "--max-context 128K \\" in text
    assert "--offline" in text

    # Used by a profile -> refused.
    d = c.post("/api/v1/models/cache/delete", headers=HEADERS,
               json={"revision": SHA, "confirm": True})
    assert d.status_code == 409
    assert "qwen8b.sh" in d.json()["detail"]

    (tmp / "models" / "qwen8b.sh").unlink()
    inv = c.get("/api/v1/models/cache", headers=HEADERS).json()
    item = next(i for i in inv["items"] if i["revision"] == SHA)
    assert item["deletable"] is True

    dry = c.post("/api/v1/models/cache/delete", headers=HEADERS,
                 json={"revision": SHA})
    assert dry.json()["dry_run"] is True
    assert "would remove" in dry.json()["output"]


def put_draft(tmp, repo, rev, **config):
    snap = tmp / "hub" / ("models--" + repo.replace("/", "--")) / "snapshots" / rev
    snap.mkdir(parents=True)
    (snap / "config.json").write_text(json.dumps({**DRAFT_CONFIG, **config}))
    (snap / "model.safetensors").write_bytes(b"0" * 10)
    return snap


def drafts(c, d):
    r = c.get("/api/v1/models/hub/drafts", headers=HEADERS, params={
        "suggested": d["suggested_draft"] or "", "hidden_size": d["hidden_size"], "vocab_size": d["vocab_size"]})
    assert r.status_code == 200, r.text
    return r.json()["drafts"]


def test_profile_with_suggested_draft(hub):
    c, tmp = hub
    d = c.get(f"/api/v1/models/hub/model?repo={MUSE}", headers=HEADERS).json()
    assert d["compatibility"]["level"] == "compatible"
    assert d["suggested_draft"] == MUSE_DRAFT and not d["is_draft"]

    first = drafts(c, d)
    assert [(x["repo"], x["revision"], x["size_bytes"], x["downloaded"]) for x in first] == [
        (MUSE_DRAFT, DRAFT_SHA, 700, False)]
    body = {"name": "muse", "model": MUSE, "revision": SHA,
            "draft_model": MUSE_DRAFT, "draft_revision": DRAFT_SHA}
    r = c.post("/api/v1/models/profiles", headers=HEADERS, json=body)
    assert r.status_code == 201 and r.json()["draft_cached"] is False
    text = (tmp / "models" / "muse.sh").read_text()
    assert f"--draft-model {MUSE_DRAFT} \\" in text and f"--draft-revision {DRAFT_SHA} \\" in text

    # On this Mac: other drafts that fit are offered too, a draft of another model is not.
    put_draft(tmp, MUSE_DRAFT, "e" * 40)
    put_draft(tmp, "me/my-draft", "f" * 40)
    put_draft(tmp, "me/small-draft", "1" * 40, hidden_size=2048)
    put_draft(tmp, "incoai/Flint-DFlash2", "2" * 40)
    assert [(x["repo"], x["revision"], x["downloaded"], x["suggested"]) for x in drafts(c, d)] == [
        (MUSE_DRAFT, "e" * 40, True, True), ("me/my-draft", "f" * 40, True, False)]
    r = c.post("/api/v1/models/profiles", headers=HEADERS,
               json={**body, "name": "muse2", "draft_revision": "e" * 40})
    assert r.json()["draft_cached"] is True


def test_draft_is_not_a_main_model(hub):
    c, tmp = hub
    d = c.get(f"/api/v1/models/hub/model?repo={MUSE_DRAFT}", headers=HEADERS).json()
    assert d["is_draft"] and d["draft_for"] == "Muse-Glimmer-1.5-30B"
    assert d["compatibility"]["level"] == "compatible" and d["suggested_draft"] is None
    put_draft(tmp, MUSE_DRAFT, DRAFT_SHA)
    r = c.post("/api/v1/models/profiles", headers=HEADERS,
               json={"name": "x", "model": MUSE_DRAFT, "revision": DRAFT_SHA})
    assert r.status_code == 422 and "draft model" in r.json()["detail"]


def test_known_drafts():
    from app.services import draft_models as dm
    assert dm.suggested("a/b", {"model_type": "qwen4_moe", "text_config": {"hidden_size": 2048}}
                        ) == "incoai/Qwen4-35B-A3B-DFlash2"
    muse = {"model_type": "muse_glimmer", "text_config": {"hidden_size": 6656}}
    assert dm.suggested("x/y", muse, ["base_model:meta-models/Muse-Glimmer-30B"]) is None
    assert dm.suggested("x/y", {"model_type": "llama", "hidden_size": 2048}) is None


def test_downloaded_needs_every_part(hub):
    _, tmp = hub
    snap = put_draft(tmp, "a/b", SHA)
    assert model_hub.downloaded("a/b", SHA)
    (snap / "model.safetensors").unlink()
    assert not model_hub.downloaded("a/b", SHA)
    (snap / "model-00001-of-00002.safetensors").write_bytes(b"0")
    assert not model_hub.downloaded("a/b", SHA)
    (snap / "model-00002-of-00002.safetensors").write_bytes(b"0")
    assert model_hub.downloaded("a/b", SHA)


def test_second_download_waits(hub, monkeypatch):
    from app.system import autoreload
    c, _ = hub
    monkeypatch.setenv("FAKE_HF_SLOW", "1")
    one = c.post("/api/v1/models/downloads", headers=HEADERS, json={"repo": MUSE, "revision": SHA}).json()
    wait_status(c, one["id"], {"running"})
    assert autoreload.busy()
    two = c.post("/api/v1/models/downloads", headers=HEADERS,
                 json={"repo": MUSE_DRAFT, "revision": DRAFT_SHA}).json()
    assert two["status"] == "queued"
    again = c.post("/api/v1/models/downloads", headers=HEADERS, json={"repo": MUSE_DRAFT, "revision": DRAFT_SHA})
    assert again.status_code == 409
    monkeypatch.delenv("FAKE_HF_SLOW")
    c.post(f"/api/v1/models/downloads/{one['id']}/cancel", headers=HEADERS)
    done = wait_status(c, two["id"], {"completed", "failed"})
    assert done["status"] == "completed" and done["downloaded_bytes"] == 700
    assert not model_hub.downloading()


def test_active_revision_cannot_be_deleted(hub):
    c, _ = hub
    r = c.post("/api/v1/models/cache/delete", headers=HEADERS,
               json={"revision": "c" * 40, "confirm": True})
    assert r.status_code == 409


def test_pause_resume_cancel(hub, monkeypatch):
    c, tmp = hub
    monkeypatch.setenv("FAKE_HF_SLOW", "1")
    r = c.post("/api/v1/models/downloads", headers=HEADERS,
               json={"repo": REPO, "revision": SHA})
    job_id = r.json()["id"]
    wait_status(c, job_id, {"running"})
    time.sleep(0.5)

    assert c.post(f"/api/v1/models/downloads/{job_id}/pause",
                  headers=HEADERS).json()["status"] == "paused"
    wait_status(c, job_id, {"paused"})

    assert c.post(f"/api/v1/models/downloads/{job_id}/resume",
                  headers=HEADERS).status_code == 200
    wait_status(c, job_id, {"running"})
    time.sleep(0.3)
    assert c.post(f"/api/v1/models/downloads/{job_id}/cancel",
                  headers=HEADERS).json()["status"] == "cancelled"
    blobs = tmp / "hub" / ("models--" + REPO.replace("/", "--")) / "blobs"
    assert not list(blobs.glob("*.incomplete"))
    saved = json.loads((tmp / "downloads.json").read_text())
    assert saved[job_id]["status"] == "cancelled"


def test_profile_validation(hub):
    c, _ = hub
    bad = c.post("/api/v1/models/profiles", headers=HEADERS, json={
        "name": "Bad Name", "model": REPO, "revision": SHA})
    assert bad.status_code == 422
    short = c.post("/api/v1/models/profiles", headers=HEADERS, json={
        "name": "ok", "model": REPO, "revision": "main"})
    assert short.status_code == 422
    inj = c.post("/api/v1/models/profiles", headers=HEADERS, json={
        "name": "ok", "model": "a/b; rm -rf ~", "revision": SHA})
    assert inj.status_code == 422


def test_edit_active_profile_refused(hub):
    c, _ = hub
    r = c.put("/api/v1/models/profiles/v1", headers=HEADERS, json={
        "name": "v1", "model": REPO, "revision": SHA})
    assert r.status_code == 409


# ---- 163I/J benchmarks, 163K recovery report ---------------------------

def test_benchmark_and_comparison(client, fake, tmp_path, monkeypatch):  # noqa: F811
    from app.services import benchmarks
    client.app.include_router(benchmarks.router)
    monkeypatch.setattr(benchmarks, "RESULTS", tmp_path / "bench.jsonl")
    monkeypatch.setattr(benchmarks, "inventory",
                        lambda: {"configured_profile": "v1"})

    r = client.post("/api/v1/models/benchmarks", headers=HEADERS,
                    json={"suite": "quick", "label": "test"})
    assert r.status_code == 201, r.text
    rec = r.json()
    assert rec["profile"] == "v1"
    assert len(rec["cases"]) == 2
    assert rec["cases"][0]["completion_tokens"] == 2

    data = client.get("/api/v1/models/benchmarks", headers=HEADERS).json()
    assert data["comparison"][0]["runs"] == 1
    assert data["comparison"][0]["profile"] == "v1"
    from app.services import model_operations
    assert not model_operations.operation_lock.locked()


def test_redact_and_failure_report(tmp_path, monkeypatch):
    import asyncio
    from app.services import model_operations as ops
    monkeypatch.setattr(ops, "BASE", tmp_path)
    (tmp_path / "splash-api-key").write_text("supersecretkey123")
    text = ops.redact("start --api-key supersecretkey123 Bearer abcdefghijkl ok")
    assert "supersecretkey123" not in text and "abcdefghijkl" not in text

    async def runtime():
        return {"ready": False, "reachable": True}
    monkeypatch.setattr(ops, "runtime_status", runtime)
    monkeypatch.setattr(ops, "inventory", lambda: {"configured_profile": "v1"})
    report = asyncio.run(ops.failure_report(
        {"action": "switch", "profile": "v3", "previous_profile": "v1"}))
    assert report["rolled_back"] is True
    assert "v1" in report["advice"]


def test_profile_names_are_not_cut_off(hub):
    c, tmp = hub
    body = {"name": "muse-glimmer-1-5-30b-uncensored-", "model": REPO, "revision": SHA}
    assert c.post("/api/v1/models/profiles", headers=HEADERS, json=body).status_code == 422
    # names made by older versions are cleaned at start, never over another profile
    d = tmp / "models"
    for name in ("muse-30b-uncensored-", "taken-", "taken"):
        (d / f"{name}.sh").write_text(name)
    assert model_hub.tidy_profile_names() == [("muse-30b-uncensored-", "muse-30b-uncensored")]
    assert (d / "muse-30b-uncensored.sh").read_text() == "muse-30b-uncensored-"
    assert (d / "taken.sh").read_text() == "taken" and (d / "taken-.sh").exists()
    assert model_hub.tidy_profile_names() == []
