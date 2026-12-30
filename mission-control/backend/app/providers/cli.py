"""162F/162G: Claude Code and Codex as chat providers.

Both CLIs run with their own official login (no API keys are stored by
Mac Local AI OS) in chat-only mode: no tools, no sandbox write access, no
saved sessions, in an empty temporary working directory. Their output is
translated into OpenAI style SSE lines so the gateway and the UI handle
every provider the same way.
"""
import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None

from app.core.config import DATA_DIR

CLI_TIMEOUT = 900  # seconds for one answer
DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful assistant inside Mac Local AI OS. "
    "Answer in the language of the user's last message."
)

EXTRA_PATHS = [
    Path.home() / ".local/bin",            # Claude Code native installer
    Path.home() / ".claude/local",
    Path("/opt/homebrew/bin"),
    Path("/usr/local/bin"),
    Path.home() / ".npm-global/bin",
    Path.home() / ".bun/bin",
    Path.home() / ".volta/bin",
    Path.home() / "Library/pnpm",
    Path("/Applications/Codex.app/Contents/Resources"),
    Path.home() / ".grok/bin",             # Grok Build installer
]
# Your own binary paths, set on the Connections page.
CLI_SETTINGS = DATA_DIR / "cli-settings.json"
# Keys in the environment would make the CLIs bill an API account instead of
# the subscription you signed in with, so runs never inherit them.
API_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY",
                "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI",
                "XAI_API_KEY", "GROK_CODE_XAI_API_KEY", "GROK_API_KEY")


class CliError(RuntimeError):
    pass


def node_bins():
    """Global npm folders of nvm / fnm / asdf installs (newest first)."""
    out = []
    for pattern in (".nvm/versions/node/*/bin", ".local/share/fnm/node-versions/*/installation/bin",
                    ".asdf/installs/nodejs/*/bin"):
        out += sorted(Path.home().glob(pattern), reverse=True)
    return out


def search_path():
    parts = os.environ.get("PATH", "").split(os.pathsep)
    for extra in [*EXTRA_PATHS, *node_bins()]:
        if str(extra) not in parts:
            parts.append(str(extra))
    return os.pathsep.join(p for p in parts if p)


def cli_settings():
    try:
        data = json.loads(CLI_SETTINGS.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cli_path(binary, path):
    data = cli_settings()
    if path:
        data[binary] = path
    else:
        data.pop(binary, None)
    CLI_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    CLI_SETTINGS.write_text(json.dumps(data, indent=2))
    _found.clear()


def allow_antigravity_for_agents(on):
    data = cli_settings()
    if on:
        data["antigravity_for_agents"] = True
    else:
        data.pop("antigravity_for_agents", None)
    CLI_SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    CLI_SETTINGS.write_text(json.dumps(data, indent=2))


_found = {}   # binary -> (time, path) cache, shells are slow


def _login_shell_lookup(name):
    """Ask your login shell, which knows the PATH from ~/.zprofile / ~/.zshrc."""
    shell = os.environ.get("SHELL") or "/bin/zsh"
    if not Path(shell).exists():
        return None
    try:
        r = subprocess.run([shell, "-lic", f"command -v {name}"], capture_output=True,
                           text=True, timeout=8, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in reversed(r.stdout.splitlines()):
        line = line.strip()
        if line.startswith("/") and os.access(line, os.X_OK):
            return line
    return None


def find_binary(name):
    custom = cli_settings().get(name)
    if custom and os.path.isfile(custom) and os.access(custom, os.X_OK):
        return custom
    hit = _found.get(name)
    ttl = 120 if hit and hit[1] else 600
    if hit and time.monotonic() - hit[0] < ttl and (hit[1] is None or os.path.exists(hit[1])):
        return hit[1]
    path = shutil.which(name, path=search_path()) or _login_shell_lookup(name)
    _found[name] = (time.monotonic(), path)
    return path


def clean_env():
    env = {k: v for k, v in os.environ.items() if k not in API_KEY_VARS}
    env.update(PATH=search_path(), NO_COLOR="1")
    return env


def transcript(messages):
    """Render the chat history as one prompt (the CLIs take a single prompt)."""
    turns = [m for m in messages if m["role"] in ("user", "assistant")]

    if len(turns) == 1:
        return turns[0]["content"]

    lines = ["Conversation so far:", ""]
    for m in turns[:-1]:
        who = "User" if m["role"] == "user" else "Assistant"
        lines += [f"### {who}", m["content"], ""]
    lines += [
        "### User (reply to this message)",
        turns[-1]["content"],
    ]
    return "\n".join(lines)


def system_text(messages):
    parts = [m["content"] for m in messages if m["role"] == "system"]
    return "\n\n".join(parts) or DEFAULT_SYSTEM_PROMPT


def sse(payload):
    return "data: " + json.dumps(payload)


def delta(content=None, reasoning=None):
    d = {}
    if content:
        d["content"] = content
    if reasoning:
        d["reasoning_content"] = reasoning
    return sse({"choices": [{"index": 0, "delta": d}]})


MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\[\]-]{0,79}$")


def _json_file(path):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _health_file():
    from app.core.config import DATA_DIR
    return Path(DATA_DIR) / "cli-health.json"


def last_runs():
    data = _json_file(_health_file())
    return data if isinstance(data, dict) else {}


def record_run(provider_id, ok, error=None):
    """Remember how the last real answer of a CLI went (shown as its status)."""
    data = last_runs()
    data[provider_id] = {"ok": ok, "error": (str(error)[:400] if error else None), "at": time.time()}
    try:
        f = _health_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data))
    except OSError:
        pass


def web_step(name, args):
    """One line for the thinking panel when a CLI searches or reads the web."""
    args = args if isinstance(args, dict) else {}
    if name == "WebSearch" and args.get("query"):
        return f"Searching the web: {str(args['query'])[:200]}"
    if name == "WebFetch" and args.get("url"):
        return f"Reading {str(args['url'])[:300]}"
    return None


class CliProvider:
    id = ""
    name = ""
    binary = ""
    local = False
    models_list = ["default"]
    # True = answers in chats only, never for agents, workflows or automations
    # (the provider's terms do not allow it to be the model behind another agent).
    chat_only = False

    def path(self):
        return find_binary(self.binary)

    def available(self):
        """Installed and not known to be broken (used by routing and the Hub)."""
        return self.path() is not None and not self.known_failing()

    FAIL_MEMORY = 3600  # a failed answer takes it out of automatic routing for an hour (Test clears it)

    def known_failing(self):
        last = last_runs().get(self.id)
        if not last or last.get("ok"):
            return False
        changed = self.auth_changed_at()
        if changed and changed > last.get("at", 0):
            return False
        return time.time() - last.get("at", 0) < self.FAIL_MEMORY

    login_cmd = ""
    install_cmds = ()
    docs = ""

    def _run(self, args, timeout=15):
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                               env=clean_env(), stdin=subprocess.DEVNULL, cwd=str(self.home_dir() or Path.home()))
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except (OSError, subprocess.SubprocessError) as exc:
            return -1, str(exc)

    def auth(self, exe):
        """(signed_in: bool | None, how: str, subscription: bool | None)"""
        raise NotImplementedError

    def install_command(self):
        for cmd in self.install_cmds:
            tool = cmd.split()[0]
            if tool == "curl" or shutil.which(tool, path=search_path()):
                return cmd
        return self.install_cmds[-1] if self.install_cmds else ""

    def status(self):
        _found.pop(self.binary, None)   # look again: you may have just installed it
        exe = self.path()
        base = {"id": self.id, "name": self.name, "binary": self.binary,
                "custom_path": cli_settings().get(self.binary) or "",
                "login_command": f"{self.binary} {self.login_cmd}".strip(),
                "install_command": self.install_command(), "docs": self.docs,
                "chat_only": self.chat_only}
        if not exe:
            return {**base, "installed": False, "signed_in": False, "path": None,
                    "state": "not_installed", "message": "Not installed on this Mac"}
        code, out = self._run([exe, "--version"], timeout=10)
        lines = [ln.strip() for ln in out.splitlines() if re.search(r"\d+\.\d+", ln)] if code == 0 else []
        version = lines[0][:80] if lines else None
        signed_in, how, subscription = self.auth(exe)
        if signed_in is None:
            state, message = "unknown", "Installed. Press Test to check the sign-in."
        elif not signed_in:
            state, message = "signed_out", "Installed, not signed in"
        elif subscription is False:
            state, message = "api_key", f"Signed in with {how}: this bills an API account, not your subscription"
        else:
            state, message = "ready", f"Signed in ({how})" if how else "Signed in"
        last = last_runs().get(self.id)
        changed = self.auth_changed_at()
        if last and not last.get("ok") and signed_in and not (changed and changed > last.get("at", 0)):
            # The sign-in files exist, but the last real answer failed.
            state, message = "failing", "Last answer failed: " + (last.get("error") or "unknown error")
        from app.providers import model_catalog
        return {**base, "installed": True, "model_list": model_catalog.info(self.id), "last_run": last, "path": exe, "version": version, "signed_in": bool(signed_in),
                "how": how, "state": state, "message": message}

    def auth_changed_at(self):
        """When the sign-in files last changed (a new sign-in clears an old failure)."""
        return None

    def model_ids(self):
        """Models this CLI can use, read from the CLI's own files where it
        keeps them (never by spending a request)."""
        return list(self.models_list)

    def labels(self):
        return {}

    def catalog(self):
        """The list of the last background check (see model_catalog)."""
        from app.providers import model_catalog
        return model_catalog.models(self.id)

    async def models(self):
        names = self.labels()
        out, seen = [], set()
        for m in self.model_ids():
            if m and m not in seen and MODEL_RE.fullmatch(m):
                seen.add(m)
                out.append({"id": m, "name": names.get(m) or ("CLI default" if m == "default" else m)})
        return out

    # Quick mode: the CLI's own web search/fetch (read-only). Engines without it return None.
    native_web = False

    def web_command(self, cmd):
        return None

    def command(self, exe, model, system, workdir):
        raise NotImplementedError

    def home_dir(self):
        """A fixed, empty folder the CLI starts in (sign-in and chats), or
        None for a fresh temporary folder per chat."""
        return None

    def web_stdin(self, stdin):
        return stdin

    def stdin_text(self, prompt, system):
        return prompt

    def prepare(self, workdir, prompt, system):
        """Put files in the working folder before the start (default: none)."""

    def translate(self, event, state):
        """Yield SSE lines for one JSON event from the CLI."""
        raise NotImplementedError

    def with_images(self, cmd, stdin, images, tmp, prompt, system):
        """Pictures for this CLI: -> (cmd, stdin). Default: none."""
        raise CliError(f"{self.name} cannot see pictures")

    async def stream(self, messages, model, images=None, web=False):
        exe = self.path()
        if not exe:
            raise CliError(f"{self.name} CLI not found")

        prompt = transcript(messages)
        system = system_text(messages)
        state = {"text": False, "usage": None, "cost": None, "error": None,
                 "web": bool(web and self.native_web)}

        fixed = self.home_dir()
        with tempfile.TemporaryDirectory(prefix="local-ai-chat-") as tmp:
            workdir = str(fixed) if fixed else tmp
            env = clean_env()
            self.prepare(workdir, prompt, system)
            cmd = self.command(exe, model, system, workdir)
            if state["web"]:
                cmd = self.web_command(cmd) or cmd
            stdin_data = self.stdin_text(prompt, system)
            if state["web"]:
                stdin_data = self.web_stdin(stdin_data)
            if images:
                cmd, stdin_data = self.with_images(cmd, stdin_data, images, tmp, prompt, system)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=workdir,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
            )
            stderr_task = asyncio.create_task(proc.stderr.read())

            try:
                proc.stdin.write(stdin_data.encode())
                await proc.stdin.drain()
                proc.stdin.close()

                async with asyncio.timeout(CLI_TIMEOUT):
                    while True:
                        raw = await proc.stdout.readline()
                        if not raw:
                            break
                        try:
                            event = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(event, dict):
                            for line in self.translate(event, state):
                                yield line
                                yield ""

                    code = await proc.wait()

                if state["error"]:
                    record_run(self.id, False, state["error"])
                    raise CliError(state["error"])

                if code == 0 and not state["text"]:
                    err = (await stderr_task).decode(errors="replace").strip()
                    msg = (f"{self.name} finished without an answer"
                           + (f": {err[-300:]}" if err else ". Try again, or run the Test on the Connections page."))
                    record_run(self.id, False, msg)
                    raise CliError(msg)

                if code != 0:
                    err = (await stderr_task).decode(errors="replace").strip()
                    record_run(self.id, False, f"exited with code {code}" + (f": {err[-300:]}" if err else ""))
                    raise CliError(
                        f"{self.name} exited with code {code}"
                        + (f": {err[-400:]}" if err else "")
                    )
                record_run(self.id, True)

                final = {"choices": [{"index": 0, "delta": {},
                                      "finish_reason": "stop"}]}
                if state["usage"]:
                    final["usage"] = state["usage"]
                if state["cost"] is not None:
                    final["cost_usd"] = state["cost"]
                yield sse(final)
                yield ""
                yield "data: [DONE]"
                yield ""

            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                stderr_task.cancel()


class ClaudeCodeProvider(CliProvider):
    id = "claude_code"
    name = "Claude Code"
    binary = "claude"
    # The real list comes from model_catalog (refreshed in the background).
    # This one is only used until the first check has worked.
    models_list = ["default", "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5",
                   "claude-fable-5-2", "opus", "sonnet", "haiku", "fable",
                   "claude-opus-5-5", "claude-sonnet-5-5"]
    ALIASES = ("opus", "sonnet", "haiku", "fable")
    NAMES = {"claude-opus-5-6": "Opus 5.6", "claude-sonnet-5-6": "Sonnet 5.6",
             "claude-opus-5-5": "Opus 5.5", "claude-sonnet-5-5": "Sonnet 5.5",
             "claude-haiku-5-5": "Haiku 5.5", "claude-fable-5-2": "Fable 5.2",
             "opus": "Opus (latest)", "sonnet": "Sonnet (latest)", "haiku": "Haiku (latest)",
             "fable": "Fable (latest)", "default": "Claude Code default"}

    def model_ids(self):
        home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        own = [str(_json_file(f).get("model") or "") for f in
               (home / "settings.json", home / "settings.local.json")]
        listed = [m["id"] for m in self.catalog()]
        if listed:
            # newest of every family, the "latest" names, then older versions
            families = []
            newest = [m for m in listed if (f := m.split("-")[1]) not in families and not families.append(f)]
            listed = ["default", *newest, *self.ALIASES, *(m for m in listed if m not in newest)]
        return (listed or list(self.models_list)) + [m for m in own if m]

    def labels(self):
        return {**self.NAMES, **{m["id"]: m["name"] for m in self.catalog()}}
    login_cmd = "auth login"
    install_cmds = ("curl -fsSL https://claude.ai/install.sh | bash", "brew install --cask claude-code")
    docs = "https://code.claude.com/docs/en/setup"

    def auth(self, exe):
        code, out = self._run([exe, "auth", "status"])
        try:
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
        except ValueError:
            data = None
        if isinstance(data, dict):
            method = str(data.get("authMethod") or "")
            if data.get("loggedIn") is False or method in ("", "none"):
                return False, "", None
            labels = {"claude.ai": "Claude subscription", "oauth_token": "Claude subscription token",
                      "api_key": "an Anthropic API key", "api_key_helper": "an API key helper",
                      "third_party": "a cloud provider"}
            sub = method in ("claude.ai", "oauth_token")
            who = data.get("email") or data.get("account") or ""
            how = labels.get(method, method) + (f", {who}" if isinstance(who, str) and who else "")
            return True, how, sub
        # older Claude Code without `auth status`: look for the stored login
        if (Path.home() / ".claude/.credentials.json").exists():
            return True, "Claude subscription", True
        sec = shutil.which("security") or "/usr/bin/security"
        if os.path.exists(sec):
            c, _ = self._run([sec, "find-generic-password", "-s", "Claude Code-credentials"], timeout=5)
            if c == 0:
                return True, "Claude subscription", True
            return False, "", None
        return None, "", None

    def command(self, exe, model, system, workdir):
        cmd = [
            exe, "-p",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--tools", "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--max-turns", "1",
            "--system-prompt", system,
        ]
        if model and model != "default":
            cmd += ["--model", model]
        return cmd

    native_web = True
    WEB_TOOLS = "WebSearch,WebFetch"
    WEB_TURNS = "30"

    def web_command(self, cmd):
        """Only Claude Code's web search and web fetch: no shell, no files, no MCP."""
        cmd = list(cmd)
        cmd[cmd.index("--tools") + 1] = self.WEB_TOOLS
        cmd[cmd.index("--max-turns") + 1] = self.WEB_TURNS
        i = cmd.index("--system-prompt")
        return cmd[:i] + ["--allowedTools", self.WEB_TOOLS, "--permission-mode", "dontAsk"] + cmd[i:]

    def with_images(self, cmd, stdin, images, tmp, prompt, system):
        # stream-json input: one user message with text + image blocks
        blocks = [{"type": "text", "text": prompt}]
        for mime, data in images:
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime,
                                                       "data": base64.b64encode(data).decode()}})
        line = {"type": "user", "message": {"role": "user", "content": blocks}}
        return cmd + ["--input-format", "stream-json"], json.dumps(line) + "\n"

    def translate(self, event, state):
        kind = event.get("type")

        if kind == "stream_event":
            ev = event.get("event") or {}
            if ev.get("type") == "content_block_delta":
                d = ev.get("delta") or {}
                if d.get("type") == "text_delta" and d.get("text"):
                    if state["web"]:
                        # with tools, text between searches is thinking out loud;
                        # the answer is the last message (the "result" event)
                        yield delta(reasoning=d["text"])
                    else:
                        state["text"] = True
                        yield delta(content=d["text"])
                elif d.get("type") == "thinking_delta" and d.get("thinking"):
                    yield delta(reasoning=d["thinking"])
            elif ev.get("type") == "message_stop" and state["web"]:
                yield delta(reasoning="\n")

        elif kind == "assistant" and state["web"]:
            for block in ((event.get("message") or {}).get("content") or []):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    line = web_step(block.get("name"), block.get("input") or {})
                    if line:
                        state.setdefault("steps", []).append(line)
                        yield delta(reasoning=line + "\n")

        elif kind == "result":
            if event.get("is_error"):
                state["error"] = str(
                    event.get("result") or event.get("subtype") or "error"
                )[:500]
                return
            if not state["text"] and event.get("result"):
                state["text"] = True
                yield delta(content=event["result"])
            usage = event.get("usage") or {}
            prompt_tokens = sum(
                usage.get(k) or 0 for k in (
                    "input_tokens",
                    "cache_read_input_tokens",
                    "cache_creation_input_tokens",
                )
            )
            state["usage"] = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": usage.get("output_tokens") or 0,
            }
            if event.get("total_cost_usd") is not None:
                state["cost"] = event["total_cost_usd"]


class CodexProvider(CliProvider):
    id = "codex"
    name = "OpenAI Codex"
    binary = "codex"
    models_list = ["default"]

    def model_ids(self):
        """Codex keeps the models of your ChatGPT plan in models_cache.json
        and your chosen one in config.toml."""
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        ids = ["default"]
        if tomllib:
            try:
                chosen = tomllib.loads((home / "config.toml").read_text()).get("model")
                if isinstance(chosen, str):
                    ids.append(chosen)
            except (OSError, ValueError):
                pass
        return ids + [m["id"] for m in self.catalog()]

    def catalog(self):
        """Our own check or Codex's cache file, whichever is newer (Codex
        rewrites the file whenever you use it)."""
        from app.providers import model_catalog
        checked = super().catalog()
        cache = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
        try:
            newer = cache.stat().st_mtime > (model_catalog.info(self.id)["checked_at"] or 0)
        except OSError:
            newer = False
        rows = model_catalog.codex_rows(_json_file(cache).get("models")) if newer or not checked else []
        return rows or checked

    def labels(self):
        return {**{m["id"]: m["name"] for m in self.catalog()}, "default": "Codex default"}
    login_cmd = "login"
    install_cmds = ("brew install --cask codex", "npm install -g @openai/codex")
    docs = "https://github.com/openai/codex"

    def auth(self, exe):
        code, out = self._run([exe, "login", "status"])
        text = " ".join(out.split())
        if "not logged in" in text.lower():
            return False, "", None
        if code == 0 and "logged in" in text.lower():
            how = text.split("Logged in using", 1)[-1].strip(" .") if "Logged in using" in text else ""
            sub = None if not how else "chatgpt" in how.lower()
            return True, ("ChatGPT plan" if sub else how or "signed in"), sub
        return None, "", None

    def command(self, exe, model, system, workdir):
        cmd = [
            exe, "exec",
            "--json",
            "--sandbox", "read-only",
            "--skip-git-repo-check",
            "--ephemeral",
            "--color", "never",
            "-C", workdir,
        ]
        if model and model != "default":
            cmd += ["-m", model]
        cmd.append("-")
        return cmd

    native_web = True

    def web_command(self, cmd):
        # Codex's own live web search; the sandbox stays read-only.
        return cmd[:2] + ["-c", 'web_search="live"'] + cmd[2:]

    def web_stdin(self, stdin):
        return stdin.replace("Do not run commands or edit files; just answer.",
                             "Do not run commands or edit files. Use web search to check current facts, "
                             "then answer with the source links.", 1)

    def with_images(self, cmd, stdin, images, tmp, prompt, system):
        # files in the temporary folder, attached with --image (before the "-" prompt)
        extra = []
        for i, (mime, data) in enumerate(images, 1):
            p = Path(tmp) / f"image-{i}.{mime.split('/')[-1].replace('jpeg', 'jpg')}"
            p.write_bytes(data)
            extra.append(f"--image={p}")
        return cmd[:-1] + extra + cmd[-1:], stdin

    def stdin_text(self, prompt, system):
        return (
            f"<instructions>\n{system}\nDo not run commands or edit files; "
            f"just answer.\n</instructions>\n\n{prompt}"
        )

    def translate(self, event, state):
        kind = event.get("type")

        if kind in ("item.completed",):
            item = event.get("item") or {}
            text = item.get("text")
            if item.get("type") == "agent_message" and text:
                state["text"] = True
                yield delta(content=text)
            elif item.get("type") == "reasoning" and text:
                yield delta(reasoning=text + "\n")
            elif item.get("type") == "web_search":
                action = item.get("action") if isinstance(item.get("action"), dict) else {}
                line = web_step("WebFetch" if action.get("url") else "WebSearch",
                                {"query": item.get("query") or action.get("query"), "url": action.get("url")})
                if line:
                    yield delta(reasoning=line + "\n")

        elif kind == "turn.completed":
            usage = event.get("usage") or {}
            state["usage"] = {
                "prompt_tokens": usage.get("input_tokens") or 0,
                "completion_tokens": usage.get("output_tokens") or 0,
            }

        elif kind in ("turn.failed", "error"):
            err = event.get("error") or {}
            state["error"] = str(
                err.get("message") if isinstance(err, dict) else
                event.get("message") or err or "Codex error"
            )[:500]


class AntigravityCliProvider(CliProvider):
    """Google's Antigravity CLI (agy), signed in with your
    Google account (free tier or Google AI Pro / Ultra). Sign-in happens the
    first time you run `agy`; the token lives in the macOS keychain. Runs
    headless with stream-json in and out, in an empty folder of its own, so
    it has nothing to change; actions that need approval are refused."""
    id = "antigravity"
    name = "Antigravity CLI"
    # https://antigravity.google/terms section 6: a front end and headless use of the
    # unmodified CLI are fine, a raw model proxy for an external agent loop is not.
    # The owner of the account can allow it at their own risk (Connections > Antigravity > Advanced).
    @property
    def chat_only(self):
        return cli_settings().get("antigravity_for_agents") is not True

    binary = "agy"
    models_list = ["default"]
    login_cmd = ""
    install_cmds = ("curl -fsSL https://antigravity.google/cli/install.sh | bash",)
    docs = "https://antigravity.google/docs/cli/headless/"

    def home(self):
        return Path.home() / ".gemini" / "antigravity-cli"

    def home_dir(self):
        from app.core.config import DATA_DIR
        d = Path(DATA_DIR) / "antigravity-cli"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def settings(self):
        return _json_file(self.home() / "settings.json")

    def auth(self, exe):
        s = self.settings()
        if s.get("modelProvider") or s.get("apiKey"):
            return True, "a Gemini API key", False
        last = last_runs().get(self.id)
        if last and last.get("ok"):
            return True, "Google account", True
        # The token is in the keychain and there is no status command: a test answer tells.
        return (None, "", None) if self.home().exists() else (False, "", None)

    def auth_changed_at(self):
        f = self.home() / "settings.json"
        return f.stat().st_mtime if f.exists() else None

    def model_ids(self):
        own = self.settings().get("model")
        return [*self.models_list, *(m["id"] for m in self.catalog()),
                *([own] if isinstance(own, str) and own else [])]

    def labels(self):
        return {**{m["id"]: m["name"] for m in self.catalog()}, "default": "Antigravity default"}

    def command(self, exe, model, system, workdir):
        # The prompt comes on stdin as one stream-json "user" event (agy refuses
        # a -p prompt together with --input-format stream-json).
        cmd = [exe, "--input-format", "stream-json", "--output-format", "stream-json", "--sandbox"]
        if model and model != "default":
            cmd += ["--model", model]
        return cmd

    def stdin_text(self, prompt, system):
        rule = ("Answer the last user message in the conversation below. "
                "Do not run tools, commands or edit files; just answer.")
        text = rule + "\n\n" + (f"<instructions>\n{system}\n</instructions>\n\n" if system else "") + prompt
        return json.dumps({"event": "user", "message": {"content": text}}) + "\n"

    def translate(self, event, state):
        kind = event.get("event") or event.get("type")
        # agy puts the payload under a key named after the event
        # ({"event": "step_update", "step_update": {...}}); older builds used
        # "data" or the top level.
        data = next((event[k] for k in (kind, "data") if isinstance(event.get(k), dict)), event)
        if kind == "step_update" and data.get("step_type") == "agent_response":
            text = data.get("text_delta")
            if isinstance(text, str) and text:
                state["text"] = True
                yield delta(content=text)
        elif kind == "result":
            status = str(data.get("status") or "SUCCESS").upper()
            if status != "SUCCESS":
                err = data.get("error")
                state["error"] = str((err.get("message") if isinstance(err, dict) else err)
                                     or f"Antigravity CLI finished with status {status}")[:500]
                return
            if not state["text"] and isinstance(data.get("response"), str) and data["response"]:
                state["text"] = True
                yield delta(content=data["response"])
            u = data.get("usage") or {}
            state["usage"] = {"prompt_tokens": u.get("input_tokens") or 0,
                              "completion_tokens": u.get("output_tokens") or 0}


class GrokProvider(CliProvider):
    """xAI's Grok Build CLI (grok), signed in with your Grok or X account.
    Chat-only: every tool is denied, the sandbox cannot write outside its own
    folders, and each answer starts in an empty temporary folder. It does not
    read stdin, so the prompt goes in as a file."""
    id = "grok"
    name = "Grok Build"
    binary = "grok"
    models_list = ["default"]
    login_cmd = "login"
    install_cmds = ("curl -fsSL https://grok.com/product/build/install.sh | bash",)
    docs = "https://docs.grok.com/build/overview"
    PROMPT_FILE = "prompt.txt"
    DENY = ("Bash", "Read", "Edit", "Grep", "WebFetch", "WebSearch", "MCPTool")

    def auth_file(self):
        return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok") / "auth.json"

    def auth(self, exe):
        # `grok login` keeps the account here, `grok logout` clears it.
        # Only whether there is an entry is looked at, never the token.
        return (True, "Grok account", True) if _json_file(self.auth_file()) else (False, "", None)

    def auth_changed_at(self):
        f = self.auth_file()
        return f.stat().st_mtime if f.exists() else None

    def model_ids(self):
        return [*self.models_list, *(m["id"] for m in self.catalog())]

    def labels(self):
        return {"default": "Grok Build default"}

    def prepare(self, workdir, prompt, system):
        (Path(workdir) / self.PROMPT_FILE).write_text(prompt)

    def stdin_text(self, prompt, system):
        return ""

    def command(self, exe, model, system, workdir):
        cmd = [exe, "--prompt-file", str(Path(workdir) / self.PROMPT_FILE), "--verbatim",
               "--output-format", "streaming-json", "--cwd", workdir,
               "--system-prompt-override", system + "\nDo not run tools or commands; just answer.",
               "--sandbox", "read-only", "--max-turns", "3",
               "--disable-web-search", "--no-subagents", "--no-plan", "--no-memory", "--no-auto-update"]
        for tool in self.DENY:
            cmd += ["--deny", tool]
        if model and model != "default":
            cmd += ["-m", model]
        return cmd

    def translate(self, event, state):
        kind, data = event.get("type"), event.get("data")
        if kind == "text" and isinstance(data, str) and data:
            state["text"] = True
            yield delta(content=data)
        elif kind == "thought" and isinstance(data, str) and data:
            yield delta(reasoning=data)
        elif kind == "error":
            state["error"] = str(event.get("message") or "Grok Build error")[:500]
        elif kind == "end":
            # input_tokens leaves the cached part out
            u = event.get("usage") if isinstance(event.get("usage"), dict) else {}
            state["usage"] = {
                "prompt_tokens": sum(u.get(k) or 0 for k in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")),
                "completion_tokens": u.get("output_tokens") or 0}


def open_terminal(command):
    """Open Terminal on this Mac with a command typed in and running, so you see
    every step (browser sign-in, installer output) yourself."""
    osa = shutil.which("osascript") or "/usr/bin/osascript"
    if not os.path.exists(osa):
        raise CliError("Opening Terminal works only on macOS. Run this yourself: " + command)
    quoted = command.replace("\\", "\\\\").replace('"', '\\"')
    r = subprocess.run([osa, "-e", 'tell application "Terminal" to activate',
                        "-e", f'tell application "Terminal" to do script "{quoted}"'],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0:
        raise CliError((r.stderr or "Could not open Terminal").strip()[:300])


claude_code = ClaudeCodeProvider()
codex = CodexProvider()
antigravity = AntigravityCliProvider()
grok = GrokProvider()

CLI_PROVIDERS = {p.id: p for p in (claude_code, codex, antigravity, grok)}
