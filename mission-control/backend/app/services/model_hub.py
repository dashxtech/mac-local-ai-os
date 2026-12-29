"""Phase 2 (163): model management without the terminal.

163A  Hugging Face browser        GET  /api/v1/models/hub/search, /hub/model
163B  compatibility checker        (part of /hub/model)
163H  memory requirement estimate  (part of /hub/model)
163C/D download manager            POST /downloads, pause/resume/cancel
163E  install verification         POST /downloads/{id}/verify
163F  profile create / edit        POST/PUT /profiles
163G  safe model deletion          GET /cache, POST /cache/delete (dry run + confirm)

Downloads use the official `hf` CLI into the normal Hugging Face cache,
exactly like docs/ADD-MODEL.md, so Splash `--offline` keeps working.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import signal
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psutil
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import CONFIG_DIR, DATA_DIR
from app.services import draft_models
from app.services.model_operations import authorize

log = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/models",
    tags=["model-hub"],
    dependencies=[Depends(authorize)],
)

HF_API = os.environ.get("LOCAL_AI_HF_API", "https://huggingface.co")
HF_CACHE = Path(
    os.environ.get("HF_HUB_CACHE")
    or Path(os.environ.get("HF_HOME", Path.home() / ".cache/huggingface")) / "hub"
)
PROFILES_DIR = CONFIG_DIR / "models"
ACTIVE_PROFILE = CONFIG_DIR / "start-splash.sh"
DOWNLOADS_FILE = DATA_DIR / "downloads.json"

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
REV_RE = re.compile(r"^[0-9a-f]{40}$")
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9_-]{0,30}[a-z0-9])?$")
CONTEXT_RE = re.compile(r"^[0-9]{1,7}[KkMm]?$")

GIB = 1024 ** 3
SYSTEM_RESERVE_GIB = 16  # keep for macOS + apps

# Architectures known to run on MLX based servers. Anything else is
# reported as "unknown", not "incompatible".
KNOWN_ARCHITECTURES = {
    "llama", "mistral", "mixtral", "qwen2", "qwen2_moe", "qwen3",
    "qwen3_moe", "qwen3_next", "qwen4", "qwen4_moe", "gemma", "gemma2",
    "gemma3", "gemma3_text", "phi", "phi3", "phimoe", "deepseek_v2",
    "deepseek_v3", "gpt_oss", "glm4", "glm4_moe", "olmo2", "cohere",
    "cohere2", "starcoder2", "minimax", "granite", "granitemoe",
    # Model families of Splash
    "muse_glimmer", "qwen3_5", "qwen3_5_moe", "qwen4_exp", "flint",
    "inkling2_loop",
}


def now():
    return datetime.now(timezone.utc).isoformat()


def hf_binary():
    for name in ("hf", "huggingface-cli"):
        found = shutil.which(
            name,
            path=os.pathsep.join([
                os.environ.get("PATH", ""), "/opt/homebrew/bin",
                "/usr/local/bin", str(Path.home() / ".local/bin"),
            ]),
        )
        if found:
            return found
    return None


def check_repo(repo):
    if not REPO_RE.match(repo or ""):
        raise HTTPException(422, "Invalid repository id (owner/name)")


def check_rev(rev):
    if not REV_RE.match(rev or ""):
        raise HTTPException(422, "Revision must be a full 40 character commit hash")


# ---------------------------------------------------------------- 163A ---

def hf_client():
    headers = {"User-Agent": "local-ai-os"}
    token_file = Path.home() / ".cache/huggingface/token"
    token = os.environ.get("HF_TOKEN")
    if not token and token_file.is_file():
        token = token_file.read_text().strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.AsyncClient(
        base_url=HF_API, headers=headers, timeout=20.0, follow_redirects=True
    )


@router.get("/hub/search")
async def hub_search(
    q: str = Query(default="", max_length=200),
    library: str = Query(default="mlx", pattern="^(mlx|any)$"),
    limit: int = Query(default=30, ge=1, le=100),
):
    params = {"search": q, "sort": "downloads", "direction": "-1",
              "limit": str(limit)}
    if library == "mlx":
        params["filter"] = "mlx"

    try:
        async with hf_client() as client:
            r = await client.get("/api/models", params=params)
            r.raise_for_status()
            items = r.json()
    except httpx.HTTPError:
        raise HTTPException(502, "Hugging Face is not reachable")

    return {
        "models": [
            {
                "id": m.get("id") or m.get("modelId"),
                "downloads": m.get("downloads"),
                "likes": m.get("likes"),
                "updated": m.get("lastModified"),
                "tags": [t for t in (m.get("tags") or [])
                         if t in ("mlx", "gguf", "safetensors",
                                  "text-generation", "image-text-to-text")
                         or t.startswith("base_model:")][:8],
                "pipeline": m.get("pipeline_tag"),
            }
            for m in items
        ]
    }


# ------------------------------------------------- 163B + 163H helpers ---

def parse_quant_bits(config, repo):
    q = config.get("quantization") or config.get("quantization_config") or {}
    bits = q.get("bits") if isinstance(q, dict) else None
    if not bits:
        m = re.search(r"(\d)[-_]?bit", repo, re.I)
        bits = int(m.group(1)) if m else None
    return bits


def kv_bytes_per_token(config, kv_bits=8):
    text = config.get("text_config") or config
    layers = text.get("num_hidden_layers")
    kv_heads = text.get("num_key_value_heads") or text.get("num_attention_heads")
    head_dim = text.get("head_dim")
    if not head_dim and text.get("hidden_size") and text.get("num_attention_heads"):
        head_dim = text["hidden_size"] // text["num_attention_heads"]
    if not (layers and kv_heads and head_dim):
        return None
    # Hybrid models (linear attention) only keep KV for full attention layers.
    interval = text.get("full_attention_interval")
    if interval:
        layers = max(1, layers // int(interval))
    return int(layers * kv_heads * head_dim * 2 * kv_bits / 8)


def memory_estimate(weights_bytes, config, context_tokens, kv_bits=8):
    total = psutil.virtual_memory().total
    per_token = kv_bytes_per_token(config, kv_bits)
    kv = per_token * context_tokens if per_token else None
    overhead = 2 * GIB
    needed = weights_bytes + (kv or 0) + overhead
    budget = total - SYSTEM_RESERVE_GIB * GIB
    return {
        "unified_memory_gib": round(total / GIB, 1),
        "budget_gib": round(budget / GIB, 1),
        "weights_gib": round(weights_bytes / GIB, 2),
        "kv_cache_gib": round(kv / GIB, 2) if kv is not None else None,
        "kv_bytes_per_token": per_token,
        "context_tokens": context_tokens,
        "overhead_gib": 2.0,
        "total_gib": round(needed / GIB, 2),
        "fits": needed <= budget,
        "max_context_that_fits": (
            int(max(0, budget - weights_bytes - overhead) // per_token)
            if per_token else None
        ),
    }


def compatibility(info, config, files):
    reasons = []
    level = "compatible"
    tags = set(info.get("tags") or [])
    names = [f["name"] for f in files]

    if draft_models.is_draft(config, tags) and any(n.endswith(".safetensors") for n in names):
        return {"level": "compatible", "architecture": config.get("model_type"),
                "reasons": ["Makes answers of its main model faster. It cannot answer on its own."]}

    if any(n.endswith(".gguf") for n in names) and not any(
        n.endswith(".safetensors") for n in names
    ):
        return {"level": "incompatible",
                "reasons": ["GGUF only: Splash/MLX needs safetensors (MLX) weights"]}

    if "mlx" not in tags and not config.get("quantization"):
        level = "unknown"
        reasons.append("Not tagged as MLX; may need conversion")

    arch = (config.get("model_type")
            or (config.get("text_config") or {}).get("model_type") or "")
    if not arch:
        level = "unknown"
        reasons.append("config.json has no model_type")
    elif arch not in KNOWN_ARCHITECTURES:
        level = "unknown"
        reasons.append(f"Architecture '{arch}' not in the verified list")
    else:
        reasons.append(f"Architecture '{arch}' is supported by MLX")

    if not any(n.endswith(".safetensors") for n in names):
        level = "incompatible"
        reasons.append("No .safetensors weight files")

    if info.get("gated"):
        reasons.append("Gated model: accept the license on huggingface.co "
                       "and log in with `hf auth login`")

    return {"level": level, "architecture": arch or None, "reasons": reasons}


@router.get("/hub/model")
async def hub_model(
    repo: str,
    revision: str = Query(default="main", max_length=64),
    context: int = Query(default=131072, ge=1024, le=4_194_304),
):
    check_repo(repo)
    if revision != "main" and not REV_RE.match(revision):
        raise HTTPException(422, "Invalid revision")

    try:
        async with hf_client() as client:
            r = await client.get(
                f"/api/models/{repo}/revision/{revision}",
                params={"blobs": "true"},
            )
            if r.status_code == 404:
                raise HTTPException(404, "Model not found")
            r.raise_for_status()
            info = r.json()
            sha = info.get("sha")

            config = {}
            c = await client.get(f"/{repo}/resolve/{sha or revision}/config.json")
            if c.status_code == 200:
                try:
                    config = c.json()
                except ValueError:
                    config = {}
    except httpx.HTTPError:
        raise HTTPException(502, "Hugging Face is not reachable")

    files = [
        {"name": s.get("rfilename"), "size": s.get("size") or 0}
        for s in info.get("siblings") or []
    ]
    weights = sum(f["size"] for f in files
                  if f["name"].endswith((".safetensors", ".bin", ".npz")))
    total = sum(f["size"] for f in files)
    tags = info.get("tags") or []
    draft = draft_models.is_draft(config, tags)
    text = config.get("text_config") or config

    return {
        "id": info.get("id", repo),
        "sha": sha,
        "gated": bool(info.get("gated")),
        "tags": tags,
        "is_draft": draft,
        "draft_for": draft_models.trained_for(repo, tags) if draft else None,
        "suggested_draft": draft_models.suggested(repo, config, tags),
        "hidden_size": text.get("hidden_size"),
        "vocab_size": text.get("vocab_size"),
        "files": files,
        "download_bytes": total,
        "weights_bytes": weights,
        "quantization_bits": parse_quant_bits(config, repo),
        "context_length": (config.get("max_position_embeddings")
                           or (config.get("text_config") or {}).get(
                               "max_position_embeddings")),
        "compatibility": compatibility(info, config, files),
        "memory": memory_estimate(weights, config, context),
        "disk_free_bytes": shutil.disk_usage(Path.home()).free,
        "cached": downloaded(repo, sha) if sha else False,
    }


@router.get("/hub/drafts")
async def hub_drafts(
    suggested: str = Query(default="", max_length=200),
    hidden_size: int = Query(default=0, ge=0),
    vocab_size: int = Query(default=0, ge=0),
):
    """Draft models to choose from for a profile: the suggested one first, then
    others on this Mac that fit. One on this Mac is offered in the version that is here."""
    if suggested:
        check_repo(suggested)
    drafts = []
    for repo, rev, config in await asyncio.to_thread(draft_models.on_disk, HF_CACHE, downloaded):
        if draft_models.fits(repo, config, hidden_size, vocab_size, suggested):
            size = await asyncio.to_thread(dir_size, repo_dir(repo) / "snapshots" / rev)
            drafts.append({"repo": repo, "revision": rev, "size_bytes": size, "downloaded": True,
                           "suggested": repo == suggested, "status": None, "percent": None})
    if suggested and not any(d["suggested"] for d in drafts):
        try:
            async with hf_client() as client:
                r = await client.get(f"/api/models/{suggested}/revision/main", params={"blobs": "true"})
                r.raise_for_status()
                info = r.json()
        except httpx.HTTPError:
            raise HTTPException(502, "Hugging Face is not reachable")
        job = next((j for j in downloads.values() if j["repo"] == suggested
                    and j["revision"] == info["sha"]
                    and j["status"] in ("running", "queued", "paused", "failed")), None)
        if job and job["status"] == "running":
            progress(job)
        drafts.append({"repo": suggested, "revision": info["sha"],
                       "size_bytes": sum(s.get("size") or 0 for s in info.get("siblings") or []),
                       "downloaded": False, "suggested": True,
                       "status": job["status"] if job else None,
                       "percent": job["percent"] if job else None})
    drafts.sort(key=lambda d: not d["suggested"])
    return {"drafts": drafts}


# ------------------------------------------------------- cache helpers ---

def repo_dir(repo):
    return HF_CACHE / ("models--" + repo.replace("/", "--"))


def cached_revision_path(repo, rev):
    path = repo_dir(repo) / "snapshots" / rev
    return path if path.is_dir() else None


def downloaded(repo, rev):
    """Are the weights of this version completely here? (hf links each file when it is done.)"""
    snap = cached_revision_path(repo, rev)
    if snap is None:
        return False
    names = [p.name for p in snap.rglob("*")
             if p.suffix in (".safetensors", ".npz", ".bin", ".gguf") and p.exists()]
    parts = {}
    for name in names:
        m = re.fullmatch(r"(.*)-\d+-of-(\d+)(\.\w+)", name)
        if m:
            parts.setdefault(m.groups(), set()).add(name)
    return bool(names) and all(len(have) == int(key[1]) for key, have in parts.items())


def dir_size(path):
    """Bytes of the files; a link counts as its file (newer hf versions keep shared
    files in one place and only link them)."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.stat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


# ------------------------------------------------------------ 163C/D ---

downloads = {}
download_lock = asyncio.Lock()


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str
    revision: str
    include: list[str] = Field(default_factory=list, max_length=50)


def save_downloads():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DOWNLOADS_FILE.with_suffix(".tmp")
    public = {k: {x: y for x, y in v.items() if not x.startswith("_")}
              for k, v in downloads.items()}
    tmp.write_text(json.dumps(public, indent=1))
    os.replace(tmp, DOWNLOADS_FILE)


def restore_downloads():
    try:
        data = json.loads(DOWNLOADS_FILE.read_text())
    except (OSError, ValueError):
        return
    for job in data.values():
        if job.get("status") in ("running", "queued"):
            job["status"] = "paused"
            job["error"] = "Backend restarted; resume to continue"
        elif job.get("status") == "completed":
            job["downloaded_bytes"] = job.get("expected_bytes") or job.get("downloaded_bytes", 0)
        downloads[job["id"]] = job


def progress(job):
    done = dir_size(repo_dir(job["repo"]) / "blobs") - job.get("baseline_bytes", 0)
    expected = job.get("expected_bytes") or 0
    job["downloaded_bytes"] = max(0, done)
    job["percent"] = (
        round(min(100.0, 100 * job["downloaded_bytes"] / expected), 1)
        if expected else None
    )


def downloading():
    return any(j["status"] == "running" for j in downloads.values())


def launch(job):
    """Start the job, or let it wait until the running one is done."""
    if downloading():
        job["status"] = "queued"
    else:
        job["status"] = "running"
        job["_task"] = asyncio.create_task(run_download(job))
    save_downloads()


async def run_download(job):
    try:
        await fetch(job)
    finally:
        waiting = [j for j in downloads.values() if j["status"] == "queued"]
        if waiting and not downloading():
            launch(min(waiting, key=lambda j: j["created_at"]))


async def fetch(job):
    exe = hf_binary()
    if not exe:
        job.update(status="failed", error="Hugging Face CLI (hf) not installed: "
                   "brew install huggingface-cli")
        save_downloads()
        return

    cmd = [exe, "download", job["repo"], "--revision", job["revision"],
           "--cache-dir", str(HF_CACHE)]
    for pattern in job.get("include") or []:
        cmd += ["--include", pattern]

    job.update(status="running", started_at=job.get("started_at") or now(),
               error=None)
    save_downloads()

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    job["_proc"] = proc
    if job["status"] != "running":     # paused or cancelled while it was starting
        stop_process(job)

    async def watch():
        while proc.returncode is None:
            progress(job)
            await asyncio.sleep(1.0)

    watcher = asyncio.create_task(watch())
    _out, err = await proc.communicate()
    watcher.cancel()
    progress(job)
    job.pop("_proc", None)

    if job["status"] in ("paused", "cancelled"):
        save_downloads()
        return

    if proc.returncode == 0:
        job.update(status="completed", finished_at=now(), percent=100.0,
                   downloaded_bytes=job.get("expected_bytes") or job["downloaded_bytes"])
    else:
        job.update(status="failed", finished_at=now(),
                   error=err.decode(errors="replace").strip()[-500:]
                   or f"hf exited with {proc.returncode}")
    save_downloads()


def stop_process(job):
    proc = job.get("_proc")
    if proc and proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


@router.get("/downloads")
async def list_downloads():
    for job in downloads.values():
        if job["status"] == "running":
            progress(job)
    return {"downloads": sorted(
        ({k: v for k, v in j.items() if not k.startswith("_")}
         for j in downloads.values()),
        key=lambda j: j["created_at"], reverse=True)}


@router.post("/downloads", status_code=201)
async def start_download(body: DownloadRequest):
    check_repo(body.repo)
    check_rev(body.revision)
    for p in body.include:
        if not re.match(r"^[A-Za-z0-9*?._/\-\[\]]{1,200}$", p):
            raise HTTPException(422, "Invalid include pattern")

    async with download_lock:
        active = [j for j in downloads.values() if j["status"] in ("running", "queued")]
        if any(j["repo"] == body.repo and j["revision"] == body.revision for j in active):
            raise HTTPException(409, "This model is already being downloaded")

        info = await hub_model(body.repo, body.revision, 4096)
        if info["compatibility"]["level"] == "incompatible":
            raise HTTPException(422, "Model is not compatible: "
                                + "; ".join(info["compatibility"]["reasons"]))

        expected = info["download_bytes"]
        free = shutil.disk_usage(Path.home()).free - sum(
            max(0, (j.get("expected_bytes") or 0) - (j.get("downloaded_bytes") or 0)) for j in active)
        if expected and free - expected < 20 * GIB:
            raise HTTPException(507, "Not enough disk space (keep 20 GiB free)")

        job = {
            "id": str(uuid.uuid4()),
            "repo": body.repo,
            "revision": body.revision,
            "include": body.include,
            "status": "queued",
            "created_at": now(),
            "expected_bytes": expected,
            "baseline_bytes": dir_size(repo_dir(body.repo) / "blobs"),
            "downloaded_bytes": 0,
            "percent": 0.0,
            "error": None,
        }
        downloads[job["id"]] = job
        launch(job)
        return {k: v for k, v in job.items() if not k.startswith("_")}


def get_job(job_id):
    job = downloads.get(job_id)
    if not job:
        raise HTTPException(404, "Download not found")
    return job


@router.post("/downloads/{job_id}/pause")
async def pause_download(job_id: str):
    job = get_job(job_id)
    if job["status"] != "running":
        raise HTTPException(409, "Download is not running")
    job["status"] = "paused"
    stop_process(job)
    save_downloads()
    return {"status": "paused"}


@router.post("/downloads/{job_id}/resume")
async def resume_download(job_id: str):
    job = get_job(job_id)
    if job["status"] not in ("paused", "failed"):
        raise HTTPException(409, "Download cannot be resumed")
    task = job.get("_task")
    if task and not task.done():        # the paused process is still ending
        await asyncio.wait([task], timeout=10)
    launch(job)
    return {"status": job["status"]}


@router.post("/downloads/{job_id}/cancel")
async def cancel_download(job_id: str):
    job = get_job(job_id)
    if job["status"] in ("completed", "cancelled"):
        raise HTTPException(409, "Download already finished")
    job["status"] = "cancelled"
    stop_process(job)
    # Remove partial blobs; finished files stay (shared with other revisions).
    for partial in (repo_dir(job["repo"]) / "blobs").glob("*.incomplete"):
        try:
            partial.unlink()
        except OSError:
            pass
    job["finished_at"] = now()
    save_downloads()
    return {"status": "cancelled"}


# --------------------------------------------------------------- 163E ---

@router.post("/downloads/{job_id}/verify")
async def verify_download(job_id: str):
    job = get_job(job_id)
    exe = hf_binary()
    if not exe:
        raise HTTPException(503, "Hugging Face CLI (hf) not installed")
    proc = await asyncio.create_subprocess_exec(
        exe, "cache", "verify", job["repo"], "--revision", job["revision"],
        "--cache-dir", str(HF_CACHE),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=1800)
    text = out.decode(errors="replace").strip()
    ok = proc.returncode == 0
    job["verified"] = ok
    job["verify_output"] = text[-2000:]
    save_downloads()
    return {"verified": ok, "output": text[-2000:]}


# --------------------------------------------------------------- 163F ---

class ProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    model: str
    revision: str
    draft_model: str | None = None
    draft_revision: str | None = None
    max_context: str = "128K"
    template: str = "v1"


def flag_lines(text):
    return text.splitlines()


def set_flag(lines, flag, value):
    """Replace `  --flag value \\` in a profile; add it after --model if missing."""
    pattern = re.compile(rf"^(\s*){re.escape(flag)}\s+\S.*?(\s*\\)?\s*$")
    for i, line in enumerate(lines):
        m = pattern.match(line)
        if m:
            if value is None:
                del lines[i]
            else:
                lines[i] = f"{m.group(1)}{flag} {value}{m.group(2) or ''}"
            return lines
    if value is None:
        return lines
    for i, line in enumerate(lines):
        if re.match(r"^\s*--model\s", line):
            lines.insert(i + 1, f"  {flag} {value} \\")
            return lines
    raise HTTPException(500, "Template profile has no --model line")


def render_profile(template_text, body):
    lines = flag_lines(template_text)
    set_flag(lines, "--model", body.model)
    set_flag(lines, "--revision", body.revision)
    set_flag(lines, "--draft-model", body.draft_model)
    set_flag(lines, "--draft-revision",
             body.draft_revision if body.draft_model else None)
    set_flag(lines, "--max-context", body.max_context)
    text = "\n".join(lines) + "\n"
    if "--offline" not in text:
        raise HTTPException(500, "Template must keep --offline")
    return text


def tidy_profile_names():
    """Older versions cut long names in the middle, so some ended with a hyphen.
    Such a profile gets the clean name; its content (and so which profile is
    active) stays the same. An existing profile is never overwritten."""
    renamed = []
    for path in sorted(PROFILES_DIR.glob("*.sh")) if PROFILES_DIR.is_dir() else []:
        clean = path.stem.rstrip("-_")
        target = path.with_name(f"{clean}.sh")
        if clean == path.stem or not NAME_RE.match(clean) or path.is_symlink() or target.exists():
            continue
        try:
            path.rename(target)
        except OSError:
            log.exception("could not rename profile %s", path.stem)
            continue
        renamed.append((path.stem, clean))
        log.info("profile %s renamed to %s", path.stem, clean)
    return renamed


def validate_profile_body(body):
    if not NAME_RE.match(body.name):
        raise HTTPException(422, "Profile name: up to 32 lowercase letters, digits, - or _, "
                                 "starting and ending with a letter or digit")
    if not NAME_RE.match(body.template):
        raise HTTPException(422, "Invalid template name")
    check_repo(body.model)
    check_rev(body.revision)
    if body.draft_model:
        check_repo(body.draft_model)
        check_rev(body.draft_revision or "")
        config = draft_models.read_config(repo_dir(body.draft_model) / "snapshots" / body.draft_revision)
        if config and not draft_models.is_draft(config):
            raise HTTPException(422, f"{body.draft_model} is not a draft model")
    if draft_models.is_draft(draft_models.read_config(repo_dir(body.model) / "snapshots" / body.revision)):
        raise HTTPException(422, f"{body.model} is a draft model. Create the profile on its main model "
                                 "and choose this one as the draft there.")
    if not CONTEXT_RE.match(body.max_context):
        raise HTTPException(422, "max_context like 128K or 1024K")


async def bash_syntax_ok(path):
    proc = await asyncio.create_subprocess_exec(
        "/bin/bash", "-n", str(path),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _o, err = await proc.communicate()
    return proc.returncode == 0, err.decode(errors="replace")


async def write_profile(body, overwrite):
    validate_profile_body(body)
    template = PROFILES_DIR / f"{body.template}.sh"
    if not template.is_file():
        raise HTTPException(404, f"Template profile {body.template} not found")

    target = PROFILES_DIR / f"{body.name}.sh"
    if target.exists() and not overwrite:
        raise HTTPException(409, "Profile already exists")
    if overwrite and not target.exists():
        raise HTTPException(404, "Profile not found")
    if (
        overwrite and ACTIVE_PROFILE.is_file()
        and target.read_bytes() == ACTIVE_PROFILE.read_bytes()
    ):
        raise HTTPException(409, "Switch to another profile before editing the active one")

    source = (target if overwrite else template).read_text()
    text = render_profile(source, body)

    tmp = target.with_name(f".{body.name}.sh.tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o700)
    ok, err = await bash_syntax_ok(tmp)
    if not ok:
        tmp.unlink(missing_ok=True)
        raise HTTPException(422, f"Generated profile is invalid: {err[-300:]}")

    if overwrite:
        backup = target.with_name(
            f"{body.name}.sh.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(target, backup)
    os.replace(tmp, target)

    return {"profile": body.name, "path": str(target),
            "weights_cached": downloaded(body.model, body.revision),
            "draft_cached": downloaded(body.draft_model, body.draft_revision) if body.draft_model else None}


@router.post("/profiles", status_code=201)
async def create_profile(body: ProfileRequest):
    return await write_profile(body, overwrite=False)


@router.put("/profiles/{name}")
async def edit_profile(name: str, body: ProfileRequest):
    if name != body.name:
        raise HTTPException(422, "Name in path and body differ")
    return await write_profile(body, overwrite=True)


# --------------------------------------------------------------- 163G ---

def referenced_revisions():
    refs = {}
    for path in [*PROFILES_DIR.glob("*.sh"), ACTIVE_PROFILE]:
        try:
            text = path.read_text()
        except OSError:
            continue
        for rev in re.findall(r"\b[0-9a-f]{40}\b", text):
            refs.setdefault(rev, set()).add(path.name)
    return refs


def active_revisions():
    try:
        return set(re.findall(r"\b[0-9a-f]{40}\b", ACTIVE_PROFILE.read_text()))
    except OSError:
        return set()


def cache_inventory():
    refs = referenced_revisions()
    active = active_revisions()
    items = []
    if not HF_CACHE.is_dir():
        return items
    for repo_path in sorted(HF_CACHE.glob("models--*")):
        repo = repo_path.name.removeprefix("models--").replace("--", "/", 1)
        for snap in sorted((repo_path / "snapshots").glob("*")):
            rev = snap.name
            size = 0
            for root, _d, files in os.walk(snap):
                for f in files:
                    try:
                        size += os.stat(os.path.join(root, f)).st_size
                    except OSError:
                        pass
            items.append({
                "repo": repo,
                "revision": rev,
                "size_bytes": size,
                "used_by": sorted(refs.get(rev, [])),
                "active": rev in active,
                "deletable": rev not in refs,
            })
    return items


@router.get("/cache")
async def list_cache():
    items = await asyncio.to_thread(cache_inventory)
    usage = shutil.disk_usage(Path.home())
    return {"cache_dir": str(HF_CACHE), "items": items,
            "disk_free_bytes": usage.free, "disk_total_bytes": usage.total}


class DeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str
    confirm: bool = False


@router.post("/cache/delete")
async def delete_revision(body: DeleteRequest):
    check_rev(body.revision)
    refs = referenced_revisions()
    if body.revision in refs:
        raise HTTPException(
            409, "Revision is used by profile(s): " + ", ".join(sorted(refs[body.revision])))
    if body.revision in active_revisions():
        raise HTTPException(409, "Revision is used by the active model")

    exe = hf_binary()
    if not exe:
        raise HTTPException(503, "Hugging Face CLI (hf) not installed")

    cmd = [exe, "cache", "rm", body.revision, "--cache-dir", str(HF_CACHE)]
    if not body.confirm:
        cmd.append("--dry-run")
    else:
        cmd.append("--yes")

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
    text = out.decode(errors="replace").strip()
    if proc.returncode != 0:
        raise HTTPException(502, f"hf cache rm failed: {text[-400:]}")
    return {"dry_run": not body.confirm, "output": text[-2000:]}
