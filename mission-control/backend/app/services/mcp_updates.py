"""Newer versions of MCP servers that run on this Mac (npx / uvx programs),
also the ones installed from the App Catalog.

npx and uvx keep the version they downloaded first and go on using it. An
update writes the new version into the server's command (`package@1.2.3`), tests
the server, and puts the old command back when the test fails. Servers reached
over the internet are updated by their maker, so they are not listed.
"""
import asyncio
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from app.services import engine_install as ei, engine_updates as eu, updates
from app.services.engine_install import InstallError

NPM = "https://registry.npmjs.org/{package}/latest"
PYPI = "https://pypi.org/pypi/{package}/json"
NAME = {"npx": re.compile(r"(@[a-z0-9~][\w.~-]*/)?[a-z0-9~][\w.~-]*", re.I), "uvx": re.compile(r"[a-z0-9][\w.-]*", re.I)}
TRIES = 3           # the first start downloads the program, which can take longer than one test


def program(server):
    """(tool, position of the package in args, package, version or tag) or None."""
    tool = os.path.basename(server.get("command") or "")
    if server.get("transport") != "stdio" or tool not in NAME:
        return None
    for i, arg in enumerate(server.get("args") or []):
        if arg in ("-y", "--yes", "-q", "--quiet"):
            continue
        if arg.startswith("-"):
            return None             # --package, --from ...: too special to change by itself
        at = arg.find("@", 1)
        name, tag = (arg[:at], arg[at + 1:]) if at > 0 else (arg, "")
        return (tool, i, name, tag) if NAME[tool].fullmatch(name) else None
    return None


def npx_cached(spec, package):
    """The version npx downloaded for this spec (its folder is named after a hash of it)."""
    base = Path(os.environ.get("npm_config_cache") or Path.home() / ".npm")
    folder = base / "_npx" / hashlib.sha512(spec.encode()).hexdigest()[:16]
    try:
        return json.loads((folder / "node_modules" / package / "package.json").read_text())["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


async def uvx_cached(package):
    from app.providers.cli import search_path
    path = search_path()
    uvx = shutil.which("uvx", path=path)
    if not uvx:
        return None
    code, text = await ei.run([uvx, "--offline", "--from", package, "python", "-c",
                               "import sys, importlib.metadata as m; print('version', m.version(sys.argv[1]))", package],
                              60, env={**os.environ, "PATH": path})
    m = re.search(r"^version (\S+)", text, re.M)
    return m.group(1) if code == 0 and m else None


class Servers(updates.Source):
    def items(self):
        from app.integrations import mcp
        out = []
        for s in mcp.load():
            found = program(s)
            if not found:
                continue
            tool, _, package, tag = found
            key = f"mcp:{s['id']}"
            state = eu.saved(key)
            blocked = None
            if re.fullmatch(r"\d+\.\d+[\w.+-]*", tag):
                installed = tag
            else:
                installed = npx_cached(f"{package}@{tag}" if tag else package, package) if tool == "npx" \
                    else state.get("installed")
                if tag == "latest":
                    blocked = "It always starts the newest version by itself."
                elif tag:
                    blocked = f"Its command asks for the version “{tag}”, so it is not changed from here."
            before = state.get("before")
            out.append({"key": key, "name": s["name"], "installed": installed, "kind": tool, "blocked": blocked,
                        "package": package, "server": s["id"], "where": "Connections > MCP servers",
                        "previous": before if before and before != installed and not blocked else None})
        return out

    async def latest(self, item):
        if item["kind"] == "npx":
            return {"latest": (await eu._fetch(NPM.format(package=item["package"]))).json()["version"]}
        found = {"latest": (await eu._fetch(PYPI.format(package=item["package"]))).json()["info"]["version"]}
        if item["installed"] is None:
            item["installed"] = found["installed"] = await uvx_cached(item["package"])
        return found

    def available(self, item, state):
        if item["installed"] is None:       # never started here: the first start takes the newest
            return False
        return super().available(item, state)

    async def _set(self, item, version, job):
        from app.integrations import mcp
        s = mcp.get(item["server"])
        found = program(s) if s else None
        if not found:
            raise InstallError("The server was changed or removed meanwhile")
        await updates.idle(item["name"], job)
        old = list(s["args"])
        args = list(old)
        args[found[1]] = f"{found[2]}@{version}"
        worked = bool(s.get("last_ok")) and not s.get("last_error")
        tools = {k: s.get(k) for k in ("tools", "trusted", "server_info", "last_check", "last_ok", "last_error")}
        mcp.update(s["id"], args=args)
        job["step"] = f"Downloading and testing {item['name']} {version}"
        try:
            for _ in range(TRIES):
                result = await mcp.refresh(mcp.get(s["id"]))
                if result["ok"] or "did not answer within" not in result["error"]:
                    break
        except BaseException:
            mcp.update(s["id"], args=old, **tools)
            raise
        if not result["ok"] and worked:
            mcp.update(s["id"], args=old, **tools)
            raise InstallError(f"Version {version} did not work, so {item['installed']} is used again: {result['error']}")
        eu.save(item["key"], before=item["installed"])
        job["note"] = f"{item['name']} uses version {version} now." if result["ok"] else \
            f"Version {version} is set. The server had a problem before the update and still has it: {result['error']}"

    async def update(self, item, job):
        await self._set(item, item["latest"], job)

    async def previous(self, item, job):
        await self._set(item, item["previous"], job)


SERVERS = Servers()
