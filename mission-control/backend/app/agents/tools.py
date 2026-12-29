"""165F/165G: tool execution engine and workspace isolation.

Every tool has a name, a parameter schema, a risk class and a timeout.
File tools only see the task workspace (resolved paths, no symlink
escape). Shell, Python, Git and SSH run as subprocesses in the workspace
with a minimal environment and, on macOS, inside `sandbox-exec`: writes
only to the workspace and temp folders, no access to Local AI OS config,
data, ~/.ssh or the Keychain, and no network unless the agent has it.

Risk classes: read, memory, message, network, write, exec, remote.
"""
import asyncio
import fnmatch
import ipaddress
import os
import time
import re
import shlex
import shutil
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.core.config import CONFIG_DIR, DATA_DIR

MAX_OUTPUT = 12_000
MAX_READ = 200_000
SANDBOX_EXEC = "/usr/bin/sandbox-exec"


class ToolError(Exception):
    pass


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    risk: str
    timeout: int = 60
    required: list = field(default_factory=list)


TOOLS = {t.name: t for t in [
    Tool("list_files", "List files in a folder of the workspace.",
         {"path": "folder, default '.'", "pattern": "optional glob, e.g. *.py"}, "read"),
    Tool("read_file", "Read a text file from the workspace.",
         {"path": "file path", "offset": "first line (optional)", "limit": "max lines (optional)"},
         "read", required=["path"]),
    Tool("search_files", "Search text (regex) in workspace files.",
         {"query": "regular expression", "path": "folder, default '.'"}, "read",
         required=["query"]),
    Tool("write_file", "Create or overwrite a file in the workspace.",
         {"path": "file path", "content": "full file content"}, "write",
         required=["path", "content"]),
    Tool("edit_file", "Replace one exact text fragment in a workspace file.",
         {"path": "file path", "old": "exact text to replace", "new": "replacement"},
         "write", required=["path", "old", "new"]),
    Tool("run_shell", "Run a shell command (zsh) in the workspace. It has no internet access unless "
         "the agent's Network switch is on: use http_get / site_check for websites.",
         {"command": "command line", "timeout": "seconds, max 600"}, "exec",
         timeout=120, required=["command"]),
    Tool("run_python", "Run a Python 3 script in the workspace.",
         {"code": "python source", "timeout": "seconds, max 600"}, "exec",
         timeout=120, required=["code"]),
    Tool("git_status", "Show git status of the workspace repository.", {}, "read"),
    Tool("git_diff", "Show git diff of the workspace repository.",
         {"path": "optional file", "staged": "true for staged changes"}, "read"),
    Tool("http_get", "Fetch a public web page or API (max 200 KB). HTML pages come back as readable "
         "text; set raw=true to get the HTML source instead (script/link tags, meta, inline code) and "
         "the response headers. Pages built with JavaScript (e.g. nvd.nist.gov search) come back empty: "
         "use cve_lookup / web_search.",
         {"url": "http(s) URL", "urls": "optional list of up to 5 URLs fetched at the same time in one "
                  "step (e.g. several CVE records or advisories); each page is shortened more",
          "raw": "true for the HTML source and response headers",
          "find": "optional text: return the part of the page around it (for long pages that were cut)",
          "start": "optional character position to read from (for long pages that were cut)"}, "network",
         timeout=45),
    Tool("cve_lookup", "Look up CVEs for a product version in real databases (vendor PSIRT "
         "advisories when available, plus the NVD API) with version matching and source URLs. "
         "ALWAYS use this for vulnerability questions; never list CVEs from memory.",
         {"product": "product name, e.g. PAN-OS, FortiOS, Junos, ESXi, OpenSSH",
          "version": "the exact version the user gave, e.g. 11.2.16-h4 (never shorten it to 11.2.x)"}, "network", timeout=90,
         required=["product", "version"]),
    Tool("web_search", "Search the web; returns titles, URLs and snippets. Open the best "
         "results with http_get and cite them.",
         {"query": "search terms"}, "network", timeout=30, required=["query"]),
    Tool("site_check", "Read-only check of ONE public website like a normal visitor (about 10 "
         "requests): DNS, HTTPS redirect, TLS certificate, security headers, server/hosting "
         "headers, cookies, title/description/Open Graph, headings, images without alt text, "
         "frameworks, robots.txt, sitemap.xml, exposed source map. Use it first for any question "
         "about a website; then http_get pages you need to read.",
         {"url": "the site, e.g. example.com or https://example.com/page"}, "network",
         timeout=60, required=["url"]),
    Tool("browse", "Use a real web browser (Chrome, JavaScript on) to read pages that http_get cannot: "
         "pages built with JavaScript, search results inside a site, several pages in a row. "
         "action=open (url) opens a page; read shows the text and numbered elements again; follow (n) "
         "opens link n; scroll (direction up/down); back; screenshot saves a picture to your workspace. "
         "Every answer lists the page text and the elements you can use by number.",
         {"action": "open | read | follow | scroll | back | screenshot", "url": "for open",
          "n": "element number for follow", "direction": "up or down for scroll"}, "network",
         timeout=60, required=["action"]),
    Tool("browser_act", "Do something on the page open in browse: click element n (buttons, tabs, "
         "checkboxes), type text into field n (submit=true presses Enter), press a key, or pick an "
         "option in drop-down n. Waits for the user's OK. Never buy, pay, post, delete or sign up "
         "unless the user asked for exactly that.",
         {"action": "click | type | press | select", "what": "plain words for the user's OK, e.g. "
          "'click the Search button' or 'type lamp into the search field'",
          "n": "element number from the last browse answer",
          "text": "text to type, or the option to select", "submit": "true to press Enter after typing",
          "key": "Enter, Tab, Escape, ArrowDown, ArrowUp, PageDown, PageUp, Space, Backspace"}, "act",
         timeout=60, required=["action"]),
    Tool("apple_read", "Read the user's Calendar, Reminders and Notes on this Mac. action=calendar_events "
         "(days ahead, default 7), reminders (open ones; optional list), notes_search (query), note_read (title).",
         {"action": "calendar_events | reminders | notes_search | note_read", "days": "for calendar_events",
          "list": "reminders list name (optional)", "query": "text to find in notes", "title": "note title for note_read"},
         "read", timeout=90, required=["action"]),
    Tool("apple_write", "Add a reminder, a calendar event or a note on this Mac. Waits for the user's OK. "
         "Dates as YYYY-MM-DD HH:MM in the user's local time.",
         {"action": "add_reminder | add_event | add_note", "title": "title",
          "due": "reminder due date (optional)", "list": "reminders list (optional)",
          "start": "event start", "end": "event end (default: one hour later)", "calendar": "calendar name (optional)",
          "location": "event location (optional)", "notes": "reminder notes (optional)", "text": "note text"},
         "send", timeout=90, required=["action", "title"]),
    Tool("mac_control", "Use one window of any app on the user's Mac, like a person. Start with action=open "
         "(app): the user picks the window. Every answer lists the numbered controls (n) and the text in the "
         "window; numbers change after each step. Clicking, typing and keys wait for the user's OK; look, scroll "
         "and wait do not. When a long page shows only a part of its text, read on with look and the offset "
         "it names, and keep the facts you need in your thought. Use find only when the control you need is not listed. Finish with done. Use browse for "
         "public web pages and app_read / apple_read when they can do the job. Never buy, pay, send, delete or "
         "sign up unless the user asked for exactly that; sign-in and payment pages are always left to the user.",
         {"action": "open | look | find | click | type | press | scroll | wait | replay | done",
          "app": "app name for open, e.g. Safari", "n": "control number for click and type",
          "text": "text to type (replaces what is in the field)", "submit": "true to press Enter after typing",
          "key": "for press, e.g. return, tab, escape, down, cmd+f, cmd+t",
          "offset": "for look: where to read on in a long text",
          "direction": "up, down, left or right for scroll", "amount": "pages to scroll, 1-10",
          "what": "for find: the control to look for in a picture of the window",
          "seconds": "for wait, 1-15", "name": "for replay: name of a recording the user made"}, "mac",
         timeout=180, required=["action"]),
    Tool("ssh", "Run a command on a remote host over SSH (key based login).",
         {"host": "host or user@host", "command": "command to run"}, "remote",
         timeout=120, required=["host", "command"]),
    Tool("search_knowledge", "Search the knowledge base (documents, code, notes). "
         "Returns numbered excerpts with their source; cite them.",
         {"query": "what to look for", "collection": "optional collection id"}, "read",
         required=["query"]),
    Tool("remember", "Save a note to your long-term memory.",
         {"note": "short fact to remember"}, "memory", required=["note"]),
    Tool("send_message", "Send a message to another agent (it sees it in its next task).",
         {"agent": "agent id", "text": "message"}, "message", required=["agent", "text"]),
    Tool("delegate", "Give tasks to other agents and wait for their results. "
         "Assignments run in parallel.",
         {"assignments": "list of {agent: agent id, task: full instructions}"},
         "delegate", required=["assignments"]),
    Tool("draft_email", "Write an email draft for the user. It is NOT sent: the user reads, "
         "edits and approves it, then sends it from their own mail app.",
         {"to": "recipient address or name (optional)", "subject": "subject line",
          "body": "full email text"}, "draft", required=["body"]),
    Tool("app_read", "Read from a connected app (Shopify orders/products/customers_count, GitHub "
         "issues/pulls/releases, Notion search, email inbox/unread). Read-only.",
         {"app": "app name or type, see the list of connected apps", "action": "what to read",
          "repo": "GitHub owner/repo (optional)", "query": "Notion search text (optional)",
          "limit": "max items, default 10"}, "network", timeout=60, required=["app", "action"]),
    Tool("app_send", "Send a message to a connected app (Slack channel, or a Zapier/Make/n8n "
         "webhook that starts an automation). Always waits for the user's OK.",
         {"app": "app name or type", "text": "the message", "data": "optional JSON object for webhooks"},
         "send", timeout=60, required=["app", "text"]),
    Tool("mcp_list", "List the connected MCP servers and their tools with the arguments each tool takes.",
         {"server": "optional server id to show only that one"}, "read"),
    Tool("mcp_call", "Call a tool on a connected MCP server. Waits for the user's OK unless the user "
         "marked that tool as safe.",
         {"server": "server id", "tool": "tool name from mcp_list",
          "arguments": "JSON object with the tool's arguments"}, "mcp", timeout=120,
         required=["server", "tool"]),
    Tool("draft_post", "Write a social media post or DM draft (X, LinkedIn, Slack, SMS...). "
         "It is NOT published: the user approves it and posts it themselves.",
         {"platform": "x, linkedin, facebook, instagram, threads, bluesky, mastodon, slack, "
                      "teams, sms or other", "text": "the post text"}, "draft", required=["text"]),
]}

# 172: library groups shown on the Tools page and in the Agents form.
CATEGORIES = {
    "Files": ["list_files", "read_file", "search_files", "write_file", "edit_file"],
    "Code & commands": ["run_shell", "run_python", "git_status", "git_diff"],
    "Web & research": ["web_search", "http_get", "browse", "browser_act", "site_check", "cve_lookup"],
    "Knowledge & memory": ["search_knowledge", "remember"],
    "Drafts": ["draft_email", "draft_post"],
    "Apps": ["app_read", "app_send"],
    "Apple apps": ["apple_read", "apple_write"],
    "Mac control": ["mac_control"],
    "Remote machines": ["ssh"],
    "MCP servers": ["mcp_list", "mcp_call"],
    "Teamwork": ["delegate", "send_message"],
}
CATEGORY_OF = {t: c for c, names in CATEGORIES.items() for t in names}
# Plain-language names and summaries for people (descriptions above are for the model).
LABELS = {
    "list_files": ("List files", "Sees which files are in its workspace folder."),
    "read_file": ("Read file", "Reads a text file from its workspace."),
    "search_files": ("Search files", "Finds text in the files of its workspace."),
    "write_file": ("Write file", "Creates or replaces a file in its workspace."),
    "edit_file": ("Edit file", "Changes one exact piece of text in a workspace file."),
    "run_shell": ("Run a command", "Runs a Terminal command inside a sandbox. Read-only commands like ls or git status need no OK."),
    "run_python": ("Run Python", "Runs a Python script inside a sandbox."),
    "git_status": ("Git status", "Shows what changed in the workspace repository."),
    "git_diff": ("Git diff", "Shows the exact line changes in the workspace repository."),
    "http_get": ("Open a web page", "Reads a public web page or API (as text, or as HTML source with headers; up to 200 KB)."),
    "cve_lookup": ("CVE lookup", "Finds known vulnerabilities for an exact product version in vendor advisories and the NVD, with links."),
    "web_search": ("Web search", "Searches the web (your SearXNG first, DuckDuckGo as backup) and returns links to cite."),
    "browse": ("Browse the web", "Reads pages in a real, empty Chrome (JavaScript on): open, follow links, scroll, screenshots. Public sites only."),
    "browser_act": ("Use a web page", "Clicks, types and picks options on the page it is browsing. Always waits for your OK."),
    "site_check": ("Check a website", "Looks at one public website like a visitor: HTTPS, certificate, security headers, SEO basics, technology. Read-only."),
    "apple_read": ("Read Calendar, Reminders, Notes", "Looks at your upcoming events, open reminders and notes on this Mac."),
    "apple_write": ("Add to Calendar, Reminders, Notes", "Adds an event, reminder or note. Always waits for your OK, and you can edit it first."),
    "mac_control": ("Mac control", "Uses one window of an app you choose: reads it, clicks and types. Asks before clicks and typing; never signs in or pays. Turn it on first in Settings > Mac control."),
    "ssh": ("SSH", "Runs a command on another machine with your SSH key. Always asks first."),
    "search_knowledge": ("Search knowledge", "Looks things up in your Brain / Knowledge collections, with sources."),
    "remember": ("Remember", "Saves a short note to the agent's long-term memory."),
    "send_message": ("Message an agent", "Leaves a note for another agent."),
    "delegate": ("Hand work to agents", "Gives parts of a job to other agents and waits for their results."),
    "draft_email": ("Draft email", "Writes an email for you to read, edit and approve. Never sends it."),
    "draft_post": ("Draft post", "Writes a post or DM for X, LinkedIn, Slack and more. Never publishes it."),
    "app_read": ("Read from an app", "Looks things up in your connected apps: Shopify, GitHub, Notion, email inbox. Read-only."),
    "mcp_list": ("List MCP tools", "Sees which MCP servers you connected and what their tools do."),
    "mcp_call": ("Use an MCP tool", "Calls a tool on one of your MCP servers. Asks first unless you marked the tool as safe."),
    "app_send": ("Send to an app", "Posts to Slack or starts a Zapier / Make / n8n automation. Always waits for your OK."),
}
RISK_LABELS = {
    "read": "Reads only",
    "write": "Changes files in its workspace",
    "exec": "Runs commands in a sandbox",
    "network": "Reaches the internet",
    "remote": "Runs commands on another machine",
    "memory": "Saves notes to its memory",
    "message": "Talks to other agents",
    "delegate": "Hands work to other agents",
    "draft": "Writes a draft that waits for your OK, never sends",
    "send": "Sends a message to one of your apps, always after your OK",
    "mcp": "Uses a tool on an MCP server you connected",
    "act": "Clicks and types on a web page, always after your OK",
    "mac": "Clicks and types in an app on this Mac, after your OK",
}

APPROVAL_RISKS = {
    "all": {"write", "exec", "remote", "network", "draft", "send", "mcp", "act", "mac"},
    "dangerous": {"write", "exec", "remote", "draft", "send", "mcp", "act", "mac"},
    "none": {"remote", "draft", "send", "mcp", "act", "mac"},
}
# Approvals where the user may edit the arguments before saying OK.
EDITABLE_TOOLS = {"draft_email", "draft_post", "app_send", "apple_write"}

SAFE_COMMANDS = {"ls", "pwd", "cat", "head", "tail", "wc", "grep", "rg", "find",
                 "echo", "date", "whoami", "uname", "file", "stat", "du", "df",
                 "tree", "sort", "uniq"}
SAFE_GIT = {"status", "diff", "log", "show", "branch", "remote"}


def is_safe_shell(command):
    """Read-only one-liners that need no approval."""
    if re.search(r"[;&|`$<>(){}\\\n]", command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if not words:
        return False
    if words[0] == "git":
        return len(words) > 1 and words[1] in SAFE_GIT
    if words[0] not in SAFE_COMMANDS:
        return False
    if words[0] == "find" and any(w in ("-exec", "-execdir", "-delete", "-ok", "-fprint")
                                   for w in words):
        return False
    return True


def needs_approval(agent, tool, args):
    t = TOOLS[tool]
    mode = agent.get("approval_mode") or "dangerous"
    if t.risk not in APPROVAL_RISKS.get(mode, APPROVAL_RISKS["dangerous"]):
        return False
    if tool == "run_shell" and mode != "all" and is_safe_shell(str(args.get("command", ""))):
        return False
    if tool == "mcp_call" and mode != "all":
        from app.integrations import mcp
        return not mcp.is_trusted(args)
    return True


# ---- workspace ---------------------------------------------------------------

def forbidden_roots():
    home = Path.home()
    return [CONFIG_DIR, home / ".ssh", home / ".gnupg", home / "Library",
            home / ".aws", home / ".config", Path("/System"), Path("/usr"),
            Path("/bin"), Path("/sbin"), Path("/etc"), Path("/private/etc"),
            Path("/Library")]


def validate_workspace(path):
    """Admin chosen workspace folder; returns resolved Path or raises."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise ToolError("Workspace must be an absolute path")
    p = p.resolve()
    if not p.is_dir():
        raise ToolError("Workspace folder does not exist")
    home = Path.home().resolve()
    if p in (Path("/"), home, DATA_DIR.resolve()):
        raise ToolError("Workspace is too broad")
    for root in forbidden_roots():
        r = root.resolve() if root.exists() else root
        if p == r or p.is_relative_to(r):
            raise ToolError(f"Workspace not allowed inside {root}")
    if p.is_relative_to(DATA_DIR.resolve()) and not p.is_relative_to(
            (DATA_DIR / "workspaces").resolve()):
        raise ToolError("Workspace not allowed inside the data folder")
    return p


def default_workspace(agent_id):
    p = DATA_DIR / "workspaces" / agent_id
    p.mkdir(parents=True, exist_ok=True)
    return p.resolve()


def inside(workspace, rel):
    ws = Path(workspace).resolve()
    rel = str(rel or ".")
    target = (ws / rel).resolve()
    if not (target == ws or target.is_relative_to(ws)):
        raise ToolError("Path is outside the workspace")
    return target


# Pages read in the last few minutes, shared by all agents of a job: asking for the
# same page again returns it from here (no new download) with a note, and find /
# start let an agent read the part of a long page that was cut instead of
# fetching it again and again.
PAGE_CACHE_SECONDS = 900
_page_cache = {}


def _page_part(page, args, repeat=False, limit=MAX_OUTPUT):
    head, text = page
    note = ("[This page was already read in the last 15 minutes; this is the same content. "
            "Do not fetch it again: use find=\"some text\" or start=<position> to read a part that was cut.]\n"
            if repeat else "")
    find = str(args.get("find") or "").strip()
    start = str(args.get("start") or "").strip()
    if find:
        i = text.lower().find(find.lower())
        if i < 0:
            return f"{note}{head}[\"{find[:80]}\" does not appear on this page ({len(text)} characters).]"
        lo = max(0, i - limit // 4)
        return f"{note}{head}[Characters {lo}-{lo + limit} of {len(text)}, around \"{find[:80]}\"]\n" + \
            text[lo:lo + limit]
    if start.isdigit():
        lo = min(int(start), len(text))
        return f"{note}{head}[Characters {lo}-{lo + limit} of {len(text)}]\n" + text[lo:lo + limit]
    out = clip(text, limit)
    if len(text) > limit:
        out += (f"\n[The page has {len(text)} characters and the middle was cut. To read it, call http_get "
                "again with find=\"text you look for\" or start=<character position>.]")
    return note + head + out


def clip(text, limit=MAX_OUTPUT):
    if len(text) <= limit:
        return text
    return text[: limit // 2] + f"\n… [{len(text) - limit} chars cut] …\n" + text[-limit // 2:]


# ---- sandboxed subprocess ----------------------------------------------------

def sandbox_available():
    if os.environ.get("LOCAL_AI_AGENT_SANDBOX") == "off":
        return False
    return Path(SANDBOX_EXEC).exists()


def _sb(path):
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def sandbox_profile(workspace, network):
    home = Path.home()
    ws = Path(workspace).resolve()
    deny_read = [CONFIG_DIR, DATA_DIR, home / ".ssh", home / ".gnupg", home / ".aws",
                 home / "Library/Keychains", home / ".config",
                 home / "Library/Application Support/Mac Local AI OS"]
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        "(allow file-write* (subpath " + _sb(ws) + ") (subpath \"/private/tmp\") "
        "(subpath \"/private/var/folders\") (literal \"/dev/null\") (literal \"/dev/tty\") "
        "(regex #\"^/dev/fd/\"))",
        "(deny file-read* " + " ".join(f"(subpath {_sb(p.resolve() if p.exists() else p)})"
                                      for p in deny_read) + ")",
        "(allow file-read* (subpath " + _sb(ws) + "))",
        "(deny mach-lookup (global-name \"com.apple.SecurityServer\") "
        "(global-name \"com.apple.securityd.xpc\"))",
        "(deny process-exec (literal \"/usr/bin/security\"))",
    ]
    if not network:
        lines.append("(deny network-outbound (remote ip))")
    return "\n".join(lines)


def tool_env(workspace):
    path = os.pathsep.join(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin",
                            "/bin", "/usr/sbin", "/sbin"])
    return {"PATH": path, "HOME": str(workspace), "LANG": "en_US.UTF-8",
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "TERM": "dumb",
            "NO_COLOR": "1", "GIT_TERMINAL_PROMPT": "0"}


def secret_env_name(name):
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "SECRET"


def agent_secret_names(agent_id):
    """Vault secrets you shared with this agent: {secret name: env var name}."""
    from app.services import vault
    return {n: secret_env_name(n) for n, m in vault.load_meta().items()
            if agent_id and agent_id in (m.get("agents") or [])}


def agent_secrets(agent_id):
    """{ENV_NAME: value} for the agent's shell / Python runs."""
    from app.services import vault
    out = {}
    for name, env in agent_secret_names(agent_id).items():
        try:
            value = vault.get_secret(name)
        except Exception:  # noqa: BLE001 - a missing secret is simply left out
            value = None
        if value:
            out[env] = value
    return out


def redact_secrets(text, secrets):
    """Never show a secret value in tool output (or to the model)."""
    for env, value in (secrets or {}).items():
        if value and len(value) >= 4:
            text = text.replace(value, f"[secret ${env}]")
    return text


async def run_process(argv, workspace, timeout, network=False, stdin=None, sandbox=True, extra_env=None):
    if sandbox and sandbox_available():
        argv = [SANDBOX_EXEC, "-p", sandbox_profile(workspace, network), *argv]
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(workspace), env={**tool_env(workspace), **(extra_env or {})},
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(stdin.encode() if stdin is not None else None), timeout)
    except BaseException as exc:
        try:
            os.killpg(proc.pid, 9)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        await proc.wait()
        if isinstance(exc, asyncio.TimeoutError):
            raise ToolError(f"Timed out after {timeout} s")
        raise
    text = out.decode(errors="replace")
    return f"exit code {proc.returncode}\n{clip(text)}"


async def in_linux_vm(kind, payload, workspace, timeout, network, secrets):
    """Run in the Linux VM sandbox when it is on and ready; None = use the macOS sandbox."""
    from app.agents import vm
    try:
        await vm.reap()
        if not await vm.use_vm():
            return None
        code, text = await vm.execute(kind, payload, workspace, timeout, network=bool(network), extra_env=secrets)
    except vm.VmError as exc:
        if vm.settings()["mode"] == "on":
            raise ToolError(str(exc))
        return None
    except asyncio.TimeoutError:
        raise ToolError(f"Timed out after {timeout} s (the Linux VM was reset)")
    return f"exit code {code} (Linux sandbox)\n{clip(text)}"


def tool_settings():
    """Your per-tool overrides (Tools page): {"timeouts": {tool: seconds}}."""
    import json
    try:
        data = json.loads((Path(DATA_DIR) / "tool-settings.json").read_text())
        return {"timeouts": {k: int(v) for k, v in (data.get("timeouts") or {}).items()
                             if k in TOOLS and str(v).isdigit()}}
    except (OSError, ValueError, AttributeError):
        return {"timeouts": {}}


def save_tool_settings(settings):
    import json
    path = Path(DATA_DIR) / "tool-settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=1))
    os.replace(tmp, path)


def effective_timeout(tool, args=None):
    """Seconds a tool call may take: your override, else the tool's default.
    Shell / Python / SSH may ask for a different limit per call, but never
    more than your override (or 600 s)."""
    t = TOOLS[tool]
    override = tool_settings()["timeouts"].get(tool)
    if tool == "mac_control" and args and args.get("action") == "replay":
        return max(override or 0, 900)      # many steps, each waits for its control
    if tool in ("run_shell", "run_python", "ssh") and args and args.get("timeout"):
        asked = timeout_arg(args, t.timeout)
        return min(asked, override) if override else asked
    return override or t.timeout


def timeout_arg(args, default):
    try:
        return max(1, min(int(args.get("timeout") or default), 600))
    except (TypeError, ValueError):
        return default


# ---- network safety ----------------------------------------------------------

def public_url(url):
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ToolError("Only http(s) URLs")
    try:
        infos = socket.getaddrinfo(p.hostname, None)
    except socket.gaierror:
        raise ToolError("Host not found")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved:
            raise ToolError("Local and private addresses are not allowed for http_get")
    return url


def html_to_text(html):
    html = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", html)
    html = re.sub(r"(?s)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


HTTP_TRANSPORT = None  # tests


# ---- execution ---------------------------------------------------------------

EMPTY_OK = {("write_file", "content"), ("edit_file", "new")}


def check_args(tool, args):
    """Raise ToolError for missing/invalid arguments (also used before
    asking for approval, so a broken call is never approved)."""
    for r in TOOLS[tool].required:
        v = args.get(r)
        if v is None or (v == "" and (tool, r) not in EMPTY_OK):
            raise ToolError(f"Missing argument: {r}")
    if tool in ("write_file", "edit_file", "read_file"):
        if not isinstance(args.get("path"), str):
            raise ToolError("path must be a string")
    if tool in ("app_read", "app_send"):
        from app.integrations import apps
        try:
            app = apps.find(args.get("app"))
        except apps.AppError as exc:
            raise ToolError(str(exc))
        spec = apps.CATALOG[app["type"]]
        if tool == "app_send" and not spec["sends"]:
            raise ToolError(f"{app['name']} is read-only. Use app_read.")
        if tool == "app_send" and not str(args.get("text") or "").strip():
            raise ToolError("Missing argument: text")
        if tool == "app_read" and args.get("action") not in spec["reads"]:
            raise ToolError(f"{app['name']} can read: " + (", ".join(spec["reads"]) or "nothing"))
    if tool == "http_get" and not _url_list(args):
        raise ToolError("Missing argument: url")
    if tool == "mcp_call":
        from app.integrations import mcp
        try:
            mcp.check_call(args)
        except mcp.McpError as exc:
            raise ToolError(str(exc))
    if tool in ("apple_read", "apple_write"):
        from app.agents import apple
        try:
            apple.build(tool, args)
        except apple.AppleError as exc:
            raise ToolError(str(exc))
    if tool in ("browse", "browser_act"):
        from app.agents import browser
        try:
            browser.check(tool, args)
        except browser.BrowserError as exc:
            raise ToolError(str(exc))
    if tool in ("draft_email", "draft_post"):
        from app.agents import drafts
        try:
            (drafts.check_email if tool == "draft_email" else drafts.check_post)(args)
        except ValueError as exc:
            raise ToolError(str(exc))



async def _fetch_page(url, raw, args, limit=MAX_OUTPUT):
    url = public_url(url)
    hit = _page_cache.get((url, raw))
    if hit and time.monotonic() - hit[0] < PAGE_CACHE_SECONDS:
        return _page_part(hit[1], args, repeat=True, limit=limit)
    kwargs = {"timeout": 20, "follow_redirects": False,
              "headers": {"User-Agent": "LocalAIOS-agent/1.0"}}
    if HTTP_TRANSPORT is not None:
        kwargs["transport"] = HTTP_TRANSPORT
    async with httpx.AsyncClient(**kwargs) as c:
        for _ in range(4):
            r = await c.get(url)
            if r.is_redirect and r.headers.get("location"):
                url = public_url(str(r.url.join(r.headers["location"])))
                continue
            break
    ctype = r.headers.get("content-type", "")
    text = r.text[:MAX_READ]
    if raw:
        headers = "\n".join(f"{k}: {v}" for k, v in r.headers.items())
        page = (f"HTTP {r.status_code} {ctype}\n--- headers ---\n{headers}\n--- source ---\n", text)
    else:
        if "html" in ctype:
            raw_len = len(text)
            text = html_to_text(text)
            if raw_len > 0 and len(text.strip()) < 200:
                text += ("\n\n[Note: this page shows almost no text without JavaScript. Do not guess its "
                         "content. Use cve_lookup for CVEs or web_search for other sources.]")
        page = (f"HTTP {r.status_code} {ctype}\n", text)
    if r.status_code < 400:
        _page_cache[(url, raw)] = (time.monotonic(), page)
        for k in [k for k, v in _page_cache.items() if time.monotonic() - v[0] > PAGE_CACHE_SECONDS]:
            _page_cache.pop(k, None)
    return _page_part(page, args, limit=limit)


def _url_list(args):
    urls = args.get("urls")
    if isinstance(urls, str):
        urls = [u for u in re.split(r"[\s,]+", urls) if u]
    if not isinstance(urls, list):
        urls = []
    urls = [str(u).strip() for u in urls if str(u).strip()]
    if args.get("url"):
        urls.insert(0, str(args["url"]).strip())
    return list(dict.fromkeys(urls))[:MAX_URLS]


MAX_URLS = 5


async def execute(tool, args, agent, workspace):
    """Run a (non-delegate) tool; returns observation text."""
    ws = Path(workspace)
    args = args or {}
    check_args(tool, args)

    if tool == "list_files":
        base = inside(ws, args.get("path"))
        if not base.is_dir():
            raise ToolError("Not a folder")
        pattern = args.get("pattern") or "*"
        items = []
        for p in sorted(base.rglob("*") if "**" in pattern else base.iterdir()):
            if ".git" in p.parts:
                continue
            if fnmatch.fnmatch(p.name, pattern.replace("**/", "")):
                rel = p.relative_to(ws)
                items.append(f"{rel}{'/' if p.is_dir() else ''}"
                             + ("" if p.is_dir() else f"  ({p.stat().st_size} B)"))
            if len(items) >= 500:
                items.append("… (more)")
                break
        return "\n".join(items) or "(empty)"

    if tool == "read_file":
        p = inside(ws, args["path"])
        if not p.is_file():
            raise ToolError("File not found")
        if p.stat().st_size > 5_000_000:
            raise ToolError("File too large")
        lines = p.read_text(errors="replace").splitlines()
        start = int(args.get("offset") or 1)
        limit = int(args.get("limit") or 400)
        chunk = lines[max(0, start - 1): start - 1 + limit]
        body = "\n".join(f"{i}: {line}" for i, line in enumerate(chunk, start))
        more = f"\n[{len(lines)} lines total]" if len(lines) > start - 1 + limit else ""
        return clip(body, MAX_READ) + more

    if tool == "search_files":
        try:
            rx = re.compile(args["query"])
        except re.error as exc:
            raise ToolError(f"Bad regex: {exc}")
        base = inside(ws, args.get("path"))
        hits = []
        for p in base.rglob("*"):
            if not p.is_file() or ".git" in p.parts or p.stat().st_size > 2_000_000:
                continue
            try:
                for n, line in enumerate(p.read_text(errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{p.relative_to(ws)}:{n}: {line[:200]}")
                        if len(hits) >= 200:
                            return "\n".join(hits) + "\n… (more)"
            except OSError:
                continue
        return "\n".join(hits) or "no matches"

    if tool == "write_file":
        p = inside(ws, args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(args["content"]))
        return f"wrote {p.relative_to(ws)} ({len(str(args['content']))} chars)"

    if tool == "edit_file":
        p = inside(ws, args["path"])
        if not p.is_file():
            raise ToolError("File not found")
        text = p.read_text()
        count = text.count(str(args["old"]))
        if count != 1:
            raise ToolError(f"'old' text found {count} times; it must be unique")
        p.write_text(text.replace(str(args["old"]), str(args["new"])))
        return f"edited {p.relative_to(ws)}"

    if tool == "run_shell":
        shell = "/bin/zsh" if Path("/bin/zsh").exists() else "/bin/sh"
        secrets = agent_secrets(agent.get("id"))
        vm_out = await in_linux_vm("shell", str(args["command"]), ws, effective_timeout("run_shell", args),
                                   agent.get("network"), secrets)
        if vm_out is not None:
            return redact_secrets(vm_out, secrets)
        return redact_secrets(await run_process([shell, "-c", str(args["command"])], ws,
                                                effective_timeout("run_shell", args), network=agent.get("network"),
                                                extra_env=secrets), secrets)

    if tool == "run_python":
        secrets = agent_secrets(agent.get("id"))
        vm_out = await in_linux_vm("python", str(args["code"]), ws, effective_timeout("run_python", args),
                                   agent.get("network"), secrets)
        if vm_out is not None:
            return redact_secrets(vm_out, secrets)
        return redact_secrets(await run_process([sys.executable if not Path("/usr/bin/python3").exists()
                                  else "/usr/bin/python3", "-I", "-"], ws,
                                 effective_timeout("run_python", args), network=agent.get("network"),
                                 stdin=str(args["code"]), extra_env=secrets), secrets)

    if tool in ("git_status", "git_diff"):
        if not shutil.which("git"):
            raise ToolError("git is not installed")
        argv = ["git", "status", "--short", "--branch"] if tool == "git_status" else \
            ["git", "diff", "--stat", "--patch"] + (["--staged"] if str(args.get("staged")).lower() == "true" else []) + \
            (["--", str(inside(ws, args["path"]))] if args.get("path") else [])
        return await run_process(argv, ws, 30)

    if tool == "http_get":
        urls = _url_list(args)
        raw = str(args.get("raw", "")).lower() in ("true", "1", "yes")
        if len(urls) == 1:
            return await _fetch_page(urls[0], raw, args)
        # several pages in one step, fetched at the same time: fewer steps, so the
        # conversation is sent to the model fewer times
        limit = max(2500, MAX_OUTPUT // len(urls))
        got = await asyncio.gather(*(_fetch_page(u, raw, {}, limit) for u in urls), return_exceptions=True)
        return "\n\n".join(f"=== {i}. {u} ===\n" + (g if isinstance(g, str) else f"Error: {g}")
                             for i, (u, g) in enumerate(zip(urls, got), 1))

    if tool == "cve_lookup":
        from app.agents import intel
        r = await intel.cve_lookup(str(args["product"])[:100], str(args["version"])[:60])
        return intel.format_cves(r)

    if tool == "site_check":
        from app.agents import sitecheck
        try:
            return sitecheck.report(await sitecheck.check(str(args["url"])[:300]))
        except sitecheck.SiteError as exc:
            raise ToolError(str(exc))
        except httpx.HTTPError as exc:
            raise ToolError(f"The site did not answer ({type(exc).__name__})")

    if tool == "web_search":
        from app.agents import intel
        try:
            r = await intel.search(str(args["query"])[:300])
        except (intel.IntelError, httpx.HTTPError) as exc:
            raise ToolError(f"Search failed: {exc}")
        return intel.format_search(r)

    if tool in ("apple_read", "apple_write"):
        from app.agents import apple
        from app.services import audit_log
        try:
            if tool == "apple_write":
                audit_log.record("apple.write", {"agent": agent.get("id"), "action": str(args.get("action"))})
            return clip(await apple.run(tool, args), 16000)
        except apple.AppleError as exc:
            raise ToolError(str(exc))

    if tool in ("browse", "browser_act"):
        from app.agents import browser
        try:
            return clip(await browser.run(tool, args, browser_key(agent, workspace), workspace), 14000)
        except browser.BrowserError as exc:
            raise ToolError(str(exc))

    if tool == "ssh":
        host = str(args["host"])
        if not re.fullmatch(r"[A-Za-z0-9._@-]{1,255}", host) or host.startswith("-"):
            raise ToolError("Invalid host")
        allowed = agent.get("allowed_hosts") or []
        bare = host.split("@")[-1]
        if allowed and bare not in allowed and host not in allowed:
            raise ToolError("Host is not in this agent's allowed hosts")
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "StrictHostKeyChecking=yes", "--", host, str(args["command"])]
        # SSH needs ~/.ssh (keys, known_hosts): not sandboxed, always approved.
        return await run_process(argv, ws, effective_timeout("ssh", args), sandbox=False)

    if tool in ("app_read", "app_send"):
        from app.integrations import apps
        try:
            app = apps.find(args.get("app"))
            if tool == "app_read":
                out = await apps.read(app, str(args.get("action")), args)
                apps.update(app["id"], reads=int(app.get("reads") or 0) + 1)
                return out
            out = await apps.send(app, args)
            apps.update(app["id"], sends=int(app.get("sends") or 0) + 1)
            return out
        except apps.AppError as exc:
            raise ToolError(str(exc))
        except httpx.HTTPError as exc:
            raise ToolError(apps.describe(exc))

    if tool in ("draft_email", "draft_post"):
        from app.agents import drafts
        if tool == "draft_email":
            d = drafts.add("email", drafts.check_email(args), agent.get("id"), None)
            where = f" to {d['to']}" if d["to"] else ""
            return (f"Email draft{where} saved for the user (draft id {d['id']}). "
                    "Nothing was sent: the user sends it from their own mail app.")
        d = drafts.add("post", drafts.check_post(args), agent.get("id"), None)
        return (f"{d['platform']} post draft saved for the user (draft id {d['id']}). "
                "Nothing was published.")

    if tool in ("mcp_list", "mcp_call"):
        from app.integrations import mcp
        from app.services import audit_log
        try:
            if tool == "mcp_list":
                only = mcp.find(args["server"])["id"] if args.get("server") else None
                return clip(mcp.describe_for_agents(detail=True, only=only), 16000)
            audit_log.record("mcp.call", {"server": str(args.get("server")), "tool": str(args.get("tool")),
                                          "agent": agent.get("id")})
            return await mcp.call(args, timeout=effective_timeout("mcp_call"))
        except mcp.McpError as exc:
            raise ToolError(str(exc))

    if tool == "search_knowledge":
        from app.knowledge import search, store as kstore
        allowed = [c["id"] for c in kstore.collections_for_agent(agent.get("id"))]
        if args.get("collection") and args["collection"] not in allowed:
            raise ToolError(f"You may not search the collection '{args['collection']}'. "
                            "Allowed: " + (", ".join(allowed) or "none"))
        cids = [args["collection"]] if args.get("collection") else allowed
        if not cids:
            return "No knowledge collections are shared with you."
        hits = await search.search(cids, str(args["query"]), 6)
        if not hits:
            return "No results."
        return clip("\n\n".join(
            f"[{n}] {search.cite_label(h)} ({h['collection_id']})\n{h['text']}"
            for n, h in enumerate(hits, 1)), 16000)

    raise ToolError(f"Tool {tool} is handled by the runtime")


def browser_key(agent, workspace):
    return f"{agent.get('id')}:{Path(workspace).resolve()}"


def describe_tools(names):
    lines = []
    for n in names:
        t = TOOLS.get(n)
        if not t:
            continue
        params = ", ".join(f"{k}: {v}" for k, v in t.params.items()) or "no arguments"
        lines.append(f"- {t.name}({params}): {t.description}")
    return "\n".join(lines)
