"""Newer versions of Claude Code, Codex and Antigravity.

Each one is updated the way it was installed, because mixing ways leaves two
copies on the Mac: Homebrew with brew, npm / pnpm / bun / volta with the same
tool, and the makers' own installers with their own update command. The latest
version is the one that way of installing offers (Homebrew's casks and Claude's
"stable" channel run some days behind).
"""
import asyncio
import json
import os
import platform
import re
import shutil
from pathlib import Path

import psutil

from app.services import engine_install as ei, engine_updates as eu, updates
from app.services.engine_install import InstallError

PACKAGES = {"claude_code": "@anthropic-ai/claude-code", "codex": "@openai/codex"}
CASK = "https://raw.githubusercontent.com/Homebrew/homebrew-cask/HEAD/Casks/{letter}/{token}.rb"
FORMULA = "https://formulae.brew.sh/api/formula/{token}.json"
NPM = "https://registry.npmjs.org/{package}/latest"
CLAUDE = "https://downloads.claude.ai/claude-code-releases/{channel}"
CODEX = "https://api.github.com/repos/openai/codex/releases/latest"
AGY = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/darwin_{arch}.json"
# Codex's own updater runs exactly this for a standalone install
CODEX_INSTALL = 's=$(curl -fsSL https://chatgpt.com/codex/install.sh) && CODEX_NON_INTERACTIVE=1 eval "$s"'
LABELS = {"brew": "Homebrew", "formula": "Homebrew", "own": "its own installer", "npm": "npm", "pnpm": "pnpm",
          "bun": "bun", "volta": "Volta"}
TIMEOUT = 1800
_versions = {}      # (path, time of change) -> version


def how(cli_id, exe):
    """(way of installing, name or folder it needs) of a program, or (None, reason)."""
    real = os.path.realpath(exe)
    m = re.search(r"/Caskroom/([^/]+)/", real)
    if m:
        return "brew", m.group(1)
    m = re.search(r"/Cellar/([^/]+)/", real)
    if m and "/node_modules/" not in real:
        return "formula", m.group(1)
    m = re.search(r"/([^/]+)\.app/Contents/", real)
    if m:
        return None, f"It is part of the {m.group(1)} app and is updated together with it."
    if cli_id == "claude_code" and ("/.local/share/claude/versions/" in real or "/.claude/local/" in real):
        return "own", None
    package = PACKAGES.get(cli_id)
    if package:
        if "/.volta/" in exe or "/.volta/" in real:
            return "volta", package
        if "/.bun/" in real:
            return "bun", package
        if "/pnpm/" in real or "/.pnpm/" in real:
            return "pnpm", package
        if f"/lib/node_modules/{package}/" in real:
            return "npm", real.split("/lib/node_modules/")[0]
    if cli_id == "codex" and "/packages/standalone/" in real:
        return "own", None
    if cli_id == "antigravity" and not Path(exe).is_symlink():
        return "own", None
    if cli_id == "grok":
        return None, "Grok Build has its own updater: run grok update in Terminal."
    return None, "It was installed in a way this app does not know, so update it the way you installed it."


def _env():
    from app.providers.cli import clean_env
    return clean_env()


def _parse(text):
    m = re.search(r"\d+\.\d+(?:\.\d+)?(?:-[\w.]+)?", text or "")
    return m.group(0) if m else None


def version(provider, exe):
    """What `--version` says; asked again only when the program changed."""
    try:
        st = os.stat(exe)
        mark = (os.path.realpath(exe), st.st_mtime, st.st_size)
    except OSError:
        return None
    if mark not in _versions:
        code, text = provider._run([exe, "--version"], timeout=20)
        found = _parse(text) if code == 0 else None
        if found is None:
            return None
        _versions[mark] = found
    return _versions[mark]


def claude_channel():
    try:
        value = json.loads((Path.home() / ".claude/settings.json").read_text()).get("autoUpdatesChannel")
    except (OSError, ValueError, AttributeError):
        value = None
    return "stable" if value == "stable" else "latest"


def _children(exe):
    """Runs of this program that this app started and that still go on."""
    names = {exe, os.path.realpath(exe)}
    out = 0
    for p in psutil.Process().children(recursive=True):
        try:
            if p.exe() in names or names & set(p.cmdline()[:3]):
                out += 1
        except psutil.Error:
            pass
    return out


class Clis(updates.Source):
    def items(self):
        from app.providers.cli import CLI_PROVIDERS
        out = []
        for p in CLI_PROVIDERS.values():
            exe = p.path()
            if not exe:
                continue
            kind, detail = how(p.id, exe)
            out.append({"key": f"cli:{p.id}", "name": p.name, "installed": version(p, exe),
                        "kind": LABELS.get(kind), "blocked": None if kind else detail,
                        "where": "Connections > Your AI subscriptions",
                        "hint": "Sessions open in Terminal keep the old version until you start them again."})
        return out

    @staticmethod
    def _provider(item):
        from app.providers.cli import CLI_PROVIDERS
        return CLI_PROVIDERS[item["key"].removeprefix("cli:")]

    async def latest(self, item):
        p = self._provider(item)
        kind, detail = await asyncio.to_thread(lambda: how(p.id, p.path()))
        if kind == "brew":
            text = (await eu._fetch(CASK.format(letter=detail[0], token=detail))).text
            found = re.search(r'^\s*version "([^",]+)', text, re.M).group(1)
        elif kind == "formula":
            found = (await eu._fetch(FORMULA.format(token=detail))).json()["versions"]["stable"]
        elif kind == "own" and p.id == "claude_code":
            found = (await eu._fetch(CLAUDE.format(channel=claude_channel()))).text
        elif kind == "own" and p.id == "codex":
            found = (await eu._fetch(CODEX)).json()["tag_name"]
        elif p.id == "antigravity":
            arch = "arm64" if platform.machine() == "arm64" else "amd64"
            found = (await eu._fetch(AGY.format(arch=arch))).json()["version"]
        else:
            found = (await eu._fetch(NPM.format(package=PACKAGES[p.id]))).json()["version"]
        return {"latest": _parse(found) or _bad()}

    async def update(self, item, job):
        from app.providers import cli, model_catalog
        p = self._provider(item)
        exe = await asyncio.to_thread(p.path)
        kind, detail = how(p.id, exe)
        before, target = item["installed"], item["latest"]
        if kind in ("brew", "formula"):
            job["step"] = "Asking Homebrew for the newest version"
            code, text = await eu.brew("update", "--quiet")
            if code != 0:
                raise InstallError("Homebrew could not refresh its list: " + _tail(text))

        async def used():
            return "it is answering" if await asyncio.to_thread(_children, exe) else None
        await updates.idle(p.name, job, used)
        job["step"] = f"Downloading and installing {p.name} {target}"
        code, text = await self._install(kind, detail, p.id, exe)
        cli._found.clear()
        exe = await asyncio.to_thread(p.path)
        now = await asyncio.to_thread(version, p, exe) if exe else None
        if now is None and kind == "npm":       # it does not start: put the old one back
            job["step"] = f"{target} does not start, putting {before} back"
            await self._install(kind, detail, p.id, exe, before)
            cli._found.clear()
            raise InstallError(f"{p.name} {target} did not start, so {before} was put back. " + _tail(text))
        if not eu.newer(now, before):
            raise InstallError(f"{p.name} is still {now or 'not working'} after the update: "
                               + (_tail(text) or f"exit code {code}"))
        job["step"] = "Refreshing its model list"
        await model_catalog.refresh(p.id)
        job["note"] = f"Updated from {before} to {now}. " + item["hint"]

    @staticmethod
    async def _install(kind, detail, cli_id, exe, want="latest"):
        if kind == "brew":
            return await eu.brew("upgrade", "--cask", detail, timeout=TIMEOUT)
        if kind == "formula":
            return await eu.brew("upgrade", "--formula", detail, timeout=TIMEOUT)
        env = _env()
        if kind == "own":
            argv = ["/bin/sh", "-c", CODEX_INSTALL] if cli_id == "codex" else [exe, "update"]
            return await ei.run(argv, TIMEOUT, env=env)
        package = f"{PACKAGES[cli_id]}@{want}"
        tool = shutil.which(kind, path=env["PATH"])
        if kind == "npm" and (Path(detail) / "bin/npm").exists():
            tool = str(Path(detail) / "bin/npm")      # the npm that belongs to this Node.js
        if tool is None:
            raise InstallError(f"{kind} was not found on this Mac")
        argv = {"npm": [tool, "install", "-g", "--prefix", detail, package], "pnpm": [tool, "add", "-g", package],
                "bun": [tool, "install", "-g", package], "volta": [tool, "install", package]}[kind]
        return await ei.run(argv, TIMEOUT, env=env)


def _bad():
    raise InstallError("The maker's page has no version number we can read")


def _tail(text):
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text or "")
    return re.sub(r"\s+", " ", text).strip()[-240:]


CLIS = Clis()
