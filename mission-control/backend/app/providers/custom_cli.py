"""Any AI command line tool as an engine (connection type "cli").

You describe how to call it once: the command, its arguments with
placeholders, and whether it prints plain text or JSON. Example:
`mycli -p {prompt} --output-format json`.
It runs with your own sign-in (API key variables are removed, like for Claude
Code and Codex), in its own empty folder, with no shell in between.

Placeholders: {prompt} (the whole prompt with the conversation), {model},
{system}. Without {prompt} in the arguments the prompt goes to stdin.
An argument with {model} is left out (with the flag before it) when no model
is chosen.
"""
import asyncio
import json
import re
import time
from pathlib import Path

from app.core.config import DATA_DIR
from app.providers import cli as cli_base

NAME_RE = re.compile(r"^(/[A-Za-z0-9 ._/+-]+|[A-Za-z0-9][A-Za-z0-9._+-]{0,60})$")
SYSTEM = cli_base.DEFAULT_SYSTEM_PROMPT
EXTRA_KEY_VARS = ("XAI_API_KEY", "GROK_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY")

# Ready-made settings for the "Add connection" form (same keys as a cli connection,
# plus name, install, login and docs). Grok Build is an engine of its own: providers/cli.py.
TEMPLATES = {}


def check(conn):
    """Validates a cli connection's settings; returns a list of problems."""
    errors = []
    if not NAME_RE.fullmatch(conn.get("command") or ""):
        errors.append("command must be a program name or an absolute path (no spaces or shell signs)")
    args = conn.get("args") or []
    if not isinstance(args, list) or len(args) > 40 or any(not isinstance(a, str) or len(a) > 300 for a in args):
        errors.append("arguments must be a short list of words")
    if conn.get("output", "plain") not in ("plain", "json"):
        errors.append("output must be plain or json")
    if conn.get("json_field") and not re.fullmatch(r"[A-Za-z0-9_.]{1,60}", conn["json_field"]):
        errors.append("json field is a name like text or result.text")
    return errors


def build_args(args, prompt, model, system):
    out = []
    for a in args:
        if "{model}" in a and not model:
            if out and out[-1].startswith("-"):
                out.pop()
            continue
        out.append(a.replace("{prompt}", prompt).replace("{model}", model or "").replace("{system}", system))
    return out


def pick(data, path):
    for part in (path or "text").split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data if isinstance(data, str) else None


def chunk(text=None, finish=None, usage=None):
    c = {"choices": [{"index": 0, "delta": {"content": text} if text else {}, "finish_reason": finish}]}
    if usage:
        c["usage"] = usage
    return "data: " + json.dumps(c)


class CustomCliProvider:
    kind = "cli"
    local = False          # a CLI talks to its cloud service: masking and policies apply

    def __init__(self, conn, secret=None):
        self.conn = conn
        self.id = "conn:" + conn["id"]
        self.name = conn["name"]
        self.secret = None  # never: the CLI uses its own sign-in

    def path(self):
        cmd = self.conn.get("command") or ""
        if cmd.startswith("/"):
            return cmd if Path(cmd).is_file() else None
        return cli_base.find_binary(cmd)

    def available(self):
        return bool(self.conn.get("enabled", True) and self.path())

    async def models(self):
        listed = [{"id": m} for m in self.conn.get("models") or []]
        return listed or [{"id": "default"}]

    async def fetch_models(self):
        return await self.models()

    async def health(self):
        started = time.monotonic()
        ok = self.available()
        return {"ok": ok, "models": len(await self.models()) if ok else 0,
                "latency_ms": round((time.monotonic() - started) * 1000),
                **({} if ok else {"error": f"{self.conn.get('command')} is not installed"})}

    def workdir(self):
        d = DATA_DIR / "cli" / self.conn["id"]
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def stream(self, payload):
        exe = self.path()
        if not exe:
            raise cli_base.CliError(f"{self.conn.get('command')} is not installed")
        messages = payload["messages"]
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system" and isinstance(m.get("content"), str)) or SYSTEM
        prompt = cli_base.transcript([m for m in messages if m["role"] != "system"])
        model = payload.get("model")
        model = None if model in (None, "", "default") else model
        args = self.conn.get("args") or []
        via_arg = any("{prompt}" in a for a in args)
        argv = [exe, *build_args(args, prompt if via_arg else "", model, system)]
        env = {k: v for k, v in cli_base.clean_env().items() if k not in EXTRA_KEY_VARS}
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(self.workdir()), env=env,
            stdin=asyncio.subprocess.DEVNULL if via_arg else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=8 * 1024 * 1024)
        try:
            if not via_arg:
                proc.stdin.write((f"<instructions>\n{system}\n</instructions>\n\n{prompt}\n").encode())
                await proc.stdin.drain()
                proc.stdin.close()
            if self.conn.get("output", "plain") == "plain":
                async with asyncio.timeout(cli_base.CLI_TIMEOUT):
                    while True:
                        data = await proc.stdout.read(512)
                        if not data:
                            break
                        yield chunk(data.decode(errors="replace"))
                    err = await proc.stderr.read()
                    code = await proc.wait()
                if code != 0:
                    raise cli_base.CliError(f"{self.name} stopped (exit {code}): {err.decode(errors='replace')[-300:]}")
            else:
                async with asyncio.timeout(cli_base.CLI_TIMEOUT):
                    out, err = await proc.communicate()
                text, usage = None, None
                try:
                    data = json.loads(out.decode(errors="replace").strip().splitlines()[-1] if out.strip() else "{}")
                    text = pick(data, self.conn.get("json_field"))
                    u = data.get("usage") if isinstance(data, dict) else None
                    if isinstance(u, dict):
                        usage = {"prompt_tokens": u.get("input_tokens") or u.get("prompt_tokens"),
                                 "completion_tokens": u.get("output_tokens") or u.get("completion_tokens")}
                except (ValueError, IndexError):
                    pass
                if proc.returncode != 0 or text is None:
                    raise cli_base.CliError(f"{self.name} gave no answer (exit {proc.returncode}): "
                                            f"{err.decode(errors='replace')[-300:]}")
                yield chunk(text)
                if usage:
                    yield chunk(finish="stop", usage=usage)
            yield chunk(finish="stop")
            yield "data: [DONE]"
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
