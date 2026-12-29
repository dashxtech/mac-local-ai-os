"""Moving the model cache to an external SSD: copy + verify, switch, undo."""
import os
import time

import pytest

from tests.test_gateway_persistence import HEADERS, client, fake  # noqa: F401
from app.services import audit_log, model_hub
from app.system import storage_move as sm


@pytest.fixture
def disk(client, tmp_path, monkeypatch):  # noqa: F811
    cache = tmp_path / "home" / ".cache" / "huggingface" / "hub"
    blob = cache / "models--a--b" / "blobs"
    blob.mkdir(parents=True)
    (blob / "abc").write_bytes(b"x" * 5000)
    snap = cache / "models--a--b" / "snapshots" / "rev"
    snap.mkdir(parents=True)
    os.symlink("../../blobs/abc", snap / "model.safetensors")
    vols = tmp_path / "Volumes"
    (vols / "FastSSD").mkdir(parents=True)
    monkeypatch.setattr(model_hub, "HF_CACHE", cache)
    monkeypatch.setenv("LOCAL_AI_VOLUMES", str(vols))
    monkeypatch.setattr(audit_log, "AUDIT_FILE", tmp_path / "audit.jsonl")
    monkeypatch.setattr(sm, "engine_idle", lambda: True)
    sm._job.clear(); sm._job.update(state="idle"); sm._sizes.clear()
    client.app.include_router(sm.router)
    return client, cache, vols / "FastSSD"


def wait(c):
    for _ in range(100):
        j = c.get("/api/v1/system/storage", headers=HEADERS).json()["job"]
        if j["state"] not in ("copying", "verifying"):
            return j
        time.sleep(0.05)
    raise AssertionError("copy did not finish")


def test_copy_switch_and_undo(disk):
    c, cache, ssd = disk
    s = c.get("/api/v1/system/storage", headers=HEADERS).json()
    assert s["on_ssd"] is False and s["size"]["bytes"] == 5000
    assert [v["name"] for v in s["volumes"]] == ["FastSSD"]
    assert c.post("/api/v1/system/storage/switch", headers=HEADERS).status_code == 409
    assert c.post("/api/v1/system/storage/copy", headers=HEADERS, json={"volume": "/etc"}).status_code == 422

    r = c.post("/api/v1/system/storage/copy", headers=HEADERS, json={"volume": str(ssd)})
    assert r.status_code == 200, r.text
    assert wait(c)["state"] == "copied"
    copied = ssd / sm.SUBDIR / "models--a--b" / "snapshots" / "rev" / "model.safetensors"
    assert copied.is_symlink() and copied.read_bytes() == b"x" * 5000

    r = c.post("/api/v1/system/storage/switch", headers=HEADERS).json()
    assert cache.is_symlink() and os.path.realpath(cache) == str(ssd / sm.SUBDIR)
    assert os.path.isdir(r["mac_copy"])
    s = c.get("/api/v1/system/storage", headers=HEADERS).json()
    assert s["on_ssd"] is True and len(s["mac_copies"]) == 1

    assert c.post("/api/v1/system/storage/undo", headers=HEADERS).json()["ok"] is True
    assert not cache.is_symlink() and (cache / "models--a--b" / "blobs" / "abc").exists()
    assert (ssd / sm.SUBDIR).is_dir()            # the SSD copy is never deleted


def test_switch_waits_for_idle_engine(disk, monkeypatch):
    c, cache, ssd = disk
    c.post("/api/v1/system/storage/copy", headers=HEADERS, json={"volume": str(ssd)})
    wait(c)
    monkeypatch.setattr(sm, "engine_idle", lambda: False)
    assert c.post("/api/v1/system/storage/switch", headers=HEADERS).status_code == 409
    assert not cache.is_symlink()
