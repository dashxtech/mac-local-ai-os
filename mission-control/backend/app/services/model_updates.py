"""Newer versions of downloaded models: Hugging Face models (Splash profiles,
voices, the helper and the search model) and models of a connected Ollama.

A model on Hugging Face is newer only when its own files changed. A new README
is not an update. The new version is downloaded next to the old one (files
that did not change are shared), checked, and only then used:
- a model of Splash profiles: the profiles that use the old version are pointed
  at the new one. The active profile is switched through the model manager,
  which goes back by itself when Splash does not start with it.
- any other model: Hugging Face's "main" pointer moves, and the app loads the
  new version at the next use.
The old version stays on disk until you delete it in My Local Models.
"""
import asyncio
import hashlib
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

import httpx

from app.services import engine_install as ei, engine_updates as eu, updates
from app.services.engine_install import InstallError

NOT_THE_MODEL = re.compile(r"(?i)(^|/)(readme|license|notice|\.git)[^/]*$|\.(md|png|jpe?g|gif|svg|webp|pdf|mp4|wav|mp3)$")
WEIGHTS = re.compile(r"(?i)\.(safetensors|npz|bin|gguf|onnx|pth|pt)$")
OLLAMA_REGISTRY = "https://registry.ollama.ai/v2/{name}/manifests/{tag}"
MANIFEST = {"Accept": "application/vnd.docker.distribution.manifest.v2+json"}
KEEP_FREE = 20 * 1024 ** 3
GIB = 1024 ** 3
SHORT = 8


def local_files(repo, rev):
    """{file: name of its content} of a downloaded version, without readmes and pictures."""
    from app.services import model_hub
    snap = model_hub.repo_dir(repo) / "snapshots" / rev
    out = {}
    for root, _, names in os.walk(snap):
        for n in names:
            path = Path(root) / n
            rel = path.relative_to(snap).as_posix()
            if not NOT_THE_MODEL.search(rel) and path.exists():
                out[rel] = os.path.basename(os.readlink(path)) if path.is_symlink() else None
    return out


def addon_repos():
    """{repo: add-on it belongs to}"""
    from app.services import embedder, helper_model, voice
    out = {voice.KOKORO: "natural_voice", voice.OMNIVOICE: "omnivoice", voice.HIGGS: "higgs",
           voice.MATCHA: "matcha", voice.settings()["model"]: "voice_input", embedder.REPO: "embedder"}
    if helper_model.settings().get("repo"):
        out[helper_model.settings()["repo"]] = "helper"
    return out


def main_revision(repo):
    from app.services import model_hub
    folder = model_hub.repo_dir(repo)
    try:
        rev = (folder / "refs/main").read_text().strip()
        if (folder / "snapshots" / rev).is_dir():
            return rev
    except OSError:
        pass
    try:
        return max((folder / "snapshots").iterdir(), key=lambda p: p.stat().st_mtime).name
    except (OSError, ValueError):
        return None


async def remote(repo, rev="main"):
    """{sha, changed_at, files: {name: (content name, bytes)}} from Hugging Face; None = no such version."""
    from app.services import model_hub
    try:
        async with model_hub.hf_client() as c:
            r = await c.get(f"/api/models/{repo}/revision/{rev}", params={"blobs": "true"})
    except httpx.HTTPError as exc:
        raise InstallError(f"Hugging Face did not answer ({type(exc).__name__})") from None
    if r.status_code == 404 and rev != "main":
        return None
    if r.status_code in (401, 403, 404):
        raise InstallError("Hugging Face no longer shows this model to you (removed, renamed or closed)")
    if r.status_code != 200:
        raise InstallError(f"Hugging Face answered {r.status_code}")
    d = r.json()
    files = {s["rfilename"]: ((s.get("lfs") or {}).get("sha256") or s.get("blobId"), s.get("size") or 0)
             for s in d.get("siblings") or [] if not NOT_THE_MODEL.search(s["rfilename"])}
    return {"sha": d["sha"], "changed_at": d.get("lastModified"), "files": files}


async def plan(repo, rev):
    """What the newest version would change: {sha, changed_at, files, changed, size}."""
    from app.services import model_hub
    new = await remote(repo)
    have = await asyncio.to_thread(local_files, repo, rev)
    if new["sha"] == rev:
        return {**new, "changed": [], "size": 0}
    old = await remote(repo, rev)
    left_out = set(old["files"]) - set(have) if old else set()      # files we chose not to download
    files = {n: v for n, v in new["files"].items() if n not in left_out}
    changed = [n for n, (content, _) in files.items() if n not in have or (have[n] and have[n] != content)]
    gone = [n for n in have if n not in files]
    # content that another version already brought here is not downloaded again
    blobs = model_hub.repo_dir(repo) / "blobs"
    size = sum(files[n][1] for n in changed if not (blobs / str(files[n][0])).exists())
    return {**new, "files": files, "changed": changed + gone, "size": size}


def _when(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class Models(updates.Source):
    def items(self):
        from app.services import model_hub
        if not model_hub.HF_CACHE.is_dir():
            return []
        used, active, addons = model_hub.referenced_revisions(), model_hub.active_revisions(), addon_repos()
        out = []
        for folder in sorted(model_hub.HF_CACHE.glob("models--*")):
            repo = folder.name.removeprefix("models--").replace("--", "/", 1)
            snaps = {p.name for p in (folder / "snapshots").glob("*") if p.is_dir()}
            pinned = sorted(snaps & set(used))
            for rev in pinned or [main_revision(repo)]:
                if not rev or not any(WEIGHTS.search(n) for n in local_files(repo, rev)):
                    continue
                key = f"model:{repo}@{rev[:12]}"
                state = eu.saved(key)
                profiles = sorted(n.removesuffix(".sh") for n in used.get(rev, []) if n != model_hub.ACTIVE_PROFILE.name)
                before = state.get("before")
                others = sorted({n.removesuffix(".sh") for v in pinned if v != rev for n in used[v]
                                 if n != model_hub.ACTIVE_PROFILE.name})
                here = state.get("sha") in snaps
                out.append({"key": key, "name": repo, "installed": rev[:SHORT], "revision": rev, "repo": repo,
                            "kind": "Hugging Face", "profiles": profiles, "active": rev in active,
                            "addon": addons.get(repo),
                            "where": "Settings > Add-ons" if addons.get(repo) and not pinned else "My Local Models > Updates",
                            "previous": before[:SHORT] if before in snaps else None, "before": before,
                            "hint": _hint(profiles, rev in active, here, others),
                            # a version you already have for another profile is no news
                            "quiet": here or not (pinned or repo in addons)})
        return out

    async def latest(self, item):
        p = await plan(item["repo"], item["revision"])
        return {"latest": p["sha"][:SHORT] if p["changed"] else item["installed"], "sha": p["sha"],
                "published": _when(p["changed_at"]), "size": p["size"]}

    def available(self, item, state):
        return state.get("latest") != item["installed"]

    async def update(self, item, job):
        from app.services import model_hub
        repo, old = item["repo"], item["revision"]
        p = await plan(repo, old)
        new = p["sha"]
        await self._download(item, p, job)
        if item["profiles"] or item["active"]:
            await self._use(item, old, new, job)
        else:
            refs = model_hub.repo_dir(repo) / "refs"
            refs.mkdir(exist_ok=True)
            (refs / "main").write_text(new)
            await updates.idle(repo, job)
            await self._reload(item["addon"])
        key = f"model:{repo}@{new[:12]}"
        pinned = bool(item["profiles"] or item["active"])
        eu.save(key, latest=new[:SHORT], sha=new, checked_at=time.time(), tried_at=time.time(), error=None, size=0,
                before=old if pinned else None, published=_when(p["changed_at"]))
        ei.JOBS[key] = job                # the model is listed under its new version now
        job["note"] = "The new version is in use. The old one stays on disk until you delete it under Disk cache."

    async def previous(self, item, job):
        old, before = item["revision"], item["before"]
        await self._use(item, old, before, job)
        key = f"model:{item['repo']}@{before[:12]}"
        ei.JOBS[key] = job
        job["note"] = "The previous version is in use again."

    async def _download(self, item, p, job):
        from app.services import model_hub
        exe = model_hub.hf_binary()
        if not exe:
            raise InstallError("The Hugging Face command (hf) is not installed. Install it with: uv tool install huggingface_hub")
        repo, folder = item["repo"], model_hub.repo_dir(item["repo"])
        if p["size"] and shutil.disk_usage(folder).free - p["size"] < KEEP_FREE:
            raise InstallError(f"Not enough disk space: {p['size'] / GIB:.1f} GB to download, and 20 GB must stay free")
        job.update(step=f"Downloading {repo}", detail=f"{p['size'] / GIB:.1f} GB" if p["size"] > GIB / 20 else None)
        blobs = folder / "blobs"
        start = await asyncio.to_thread(model_hub.dir_size, blobs)
        env = {**os.environ, "HF_HUB_DISABLE_PROGRESS_BARS": "1"}
        work = asyncio.create_task(ei.run([exe, "download", repo, *sorted(p["files"]), "--revision", p["sha"],
                                           "--cache-dir", str(model_hub.HF_CACHE)], 12 * 3600, env=env))
        try:
            while not work.done():
                await asyncio.wait([work], timeout=2)
                if p["size"]:
                    done = await asyncio.to_thread(model_hub.dir_size, blobs) - start
                    job["progress"] = round(max(0.0, min(0.99, done / p["size"])), 3)
        except BaseException:
            work.cancel()
            raise
        code, text = work.result()
        job.update(progress=None, detail=None, step="Checking the files")
        have = await asyncio.to_thread(local_files, repo, p["sha"])
        snap = folder / "snapshots" / p["sha"]
        bad = [n for n, (content, size) in p["files"].items()
               if n not in have or (have[n] and have[n] != content) or (size and (snap / n).stat().st_size != size)]
        if code != 0 or bad:
            raise InstallError("The download did not finish. Press Update again to go on with it. "
                               + re.sub(r"\s+", " ", text).strip()[-200:])

    async def _use(self, item, old, new, job):
        """Points the profiles of one version at another one."""
        from app.services import model_hub, model_manager
        paths = [model_hub.PROFILES_DIR / f"{n}.sh" for n in item["profiles"]]
        texts = {}
        for path in paths:
            text = path.read_text()
            if old in text:
                texts[path] = text
        current = model_manager.inventory()["configured_profile"]
        first = next((p for p in texts if item["active"] and p.stem == current), None)
        if item["active"] and first is None:
            raise InstallError("The active model was not started from a profile of this app, so it was not switched. "
                               "The new version is downloaded; choose it when you create a profile.")
        if first is not None:
            await self._switch(first, texts[first], old, new, item, job)
        for path, text in texts.items():
            if path != first:
                _backup(path, text)
                _write(path, text.replace(old, new))

    async def _switch(self, path, text, old, new, item, job):
        from fastapi import HTTPException
        from app.services import model_operations as ops
        end = time.monotonic() + eu.WAIT_IDLE
        _backup(path, text)

        async def used():
            return await eu.busy("splash")
        while True:
            await updates.idle("Splash", job, used)
            _write(path, text.replace(old, new))
            try:
                op = await ops.create_operation(ops.OperationRequest(action="switch", profile=path.stem, confirm=True))
                break
            except HTTPException as exc:
                _write(path, text)
                if exc.status_code != 409 or time.monotonic() > end:
                    raise InstallError(f"Splash was not switched: {exc.detail}") from None
                await asyncio.sleep(eu.POLL)
            except BaseException:
                _write(path, text)
                raise
        job["step"] = f"Restarting Splash with {item['name']}"
        while ops.operations[op["id"]]["status"] in ("queued", "running"):
            await asyncio.sleep(eu.POLL)
        done = ops.operations[op["id"]]
        if done["status"] != "completed":
            _write(path, text)
            raise InstallError("Splash did not start with the new version, so the old one is used again. "
                               + ((done.get("report") or {}).get("advice") or ""))

    @staticmethod
    async def _reload(addon):
        """The next use loads the new files."""
        from app.services import embedder, helper_model, voice
        if addon in ("natural_voice", "omnivoice", "higgs", "matcha"):
            voice.WORKER.kill()
        elif addon == "voice_input":
            await asyncio.to_thread(voice.unload_whisper)
        elif addon == "helper":
            helper_model.stop()
        elif addon == "embedder":
            from app.knowledge import embed, ingest
            embedder.stop()
            if embed.settings()["provider"] == embedder.ID:
                ingest.start_reembed_all()      # numbers of two versions cannot be compared


def _hint(profiles, active, here, others=()):
    if not profiles and not active:
        return None
    text = f"Used by {', '.join(profiles) or 'the active model'}. "
    if others:
        text += f"Another version of this model is used by {', '.join(others)}. "
    if here:
        text += "The newer version is already on this Mac, so nothing is downloaded. "
    return text + ("Splash restarts with it when nobody is waiting for an answer." if active
                   else "It is loaded the next time you switch to it.")


def _backup(path, text):
    copy = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    copy.write_text(text)
    os.chmod(copy, 0o600)


def _write(path, text):
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o700)
    os.replace(tmp, path)


class Ollama(updates.Source):
    """Ollama names its models by the checksum of their manifest, here and in its library."""

    async def items(self):
        from app.services import engines
        out = []
        for e in engines.local_engines():
            if e["type"] != "ollama":
                continue
            try:
                async with engines.client(4.0) as c:
                    tags = (await c.get(engines.root(e["base_url"]) + "/api/tags")).raise_for_status().json()
            except (httpx.HTTPError, ValueError):
                continue
            for m in tags.get("models") or []:
                name, digest = str(m.get("name") or ""), str(m.get("digest") or "").removeprefix("sha256:")
                if not digest or not re.fullmatch(r"[\w.-]+(/[\w.-]+)?:[\w.-]+", name) or name.endswith("-cloud"):
                    continue        # from another site (hf.co/...) or run in Ollama's cloud
                out.append({"key": f"ollama:{e['id']}:{name}", "name": name, "installed": digest[:SHORT],
                            "digest": digest, "engine": e["id"], "kind": e["name"],
                            "where": "My Local Models > Updates"})
        return out

    async def latest(self, item):
        name, tag = item["name"].rsplit(":", 1)
        async with ei.client(20.0) as c:
            try:
                r = await c.get(OLLAMA_REGISTRY.format(name=name if "/" in name else "library/" + name, tag=tag),
                                headers=MANIFEST)
            except httpx.HTTPError as exc:
                raise InstallError(f"Ollama's library did not answer ({type(exc).__name__})") from None
        if r.status_code == 404:        # made on this Mac, or removed from the library
            return {"latest": item["installed"], "digest": item["digest"]}
        if r.status_code != 200:
            raise InstallError(f"Ollama's library answered {r.status_code}")
        digest = hashlib.sha256(r.content).hexdigest()
        return {"latest": digest[:SHORT], "digest": digest}

    def available(self, item, state):
        return state.get("latest") != item["installed"]

    async def update(self, item, job):
        await ei.pull_ollama(job, item["engine"], item["name"])
        job.update(progress=None, detail=None, note="Updated. Ollama uses the new version from the next answer on.")


MODELS, OLLAMA = Models(), Ollama()
