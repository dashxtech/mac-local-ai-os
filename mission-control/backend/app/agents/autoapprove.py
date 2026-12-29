"""Supervisor auto-approval: low-risk steps go through without asking you.

When the setting is on (default), the Supervisor approves a step on your
behalf only when it is clearly low risk:
- reading the web (http_get, web_search, site_check, cve_lookup, app_read, browse)
- writing or editing files inside the agent's own workspace folder
- shell / Python inside the sandbox with no internet, unless the command
  installs, deletes, escalates or scans something
- MCP tools the server itself marks as read-only

Everything else still waits for you: commands with internet, SSH, a
workspace folder you chose yourself (your real files), sending or posting
(app_send), drafts, deletes, installs, scans and anything about secrets.
Each auto-approval is stored as an approved item ("Supervisor (auto)") and
written to the audit log, so you can see what went through without you.
"""
import json
import os
import re
from pathlib import Path

from app.core.config import DATA_DIR

FILE = DATA_DIR / "approval-settings.json"
BY = "Supervisor (auto)"
DEFAULTS = {"supervisor_auto_approve": True}

LOW_RISK_NETWORK = {"http_get", "web_search", "site_check", "cve_lookup", "app_read", "browse"}
ALWAYS_YOU = {"ssh", "app_send", "draft_email", "draft_post", "delegate", "browser_act", "apple_write", "mac_control"}

# Words in a command or script that always need you, even inside the sandbox.
SERIOUS = re.compile(
    r"(?ix)("
    r"\brm\b|\brmdir\b|\bunlink\b|shutil\.rmtree|os\.remove|\.unlink\(|\bshred\b|\btruncate\b|"
    r"\bsudo\b|\bsu\b|\bchmod\b|\bchown\b|\blaunchctl\b|\bdefaults\s+write\b|\bkillall\b|\bkill\b|"
    r"\b(pip3?|npm|pnpm|yarn|brew|gem|cargo|go)\s+(install|add|i)\b|\bapt(-get)?\b|\bcurl\b|\bwget\b|"
    r"\bnmap\b|\bmasscan\b|\bnikto\b|\bsqlmap\b|\bhydra\b|\bgobuster\b|\bffuf\b|\bdirb\b|\bmetasploit\b|\bmsfconsole\b|"
    r"\bssh\b|\bscp\b|\brsync\b|\bnc\b|\bnetcat\b|\btelnet\b|socket\.|requests\.|urllib|httpx|"
    r"\bsecurity\s+(find|dump|delete)|keychain|\.ssh/|id_rsa|\.env\b|api[_-]?key|password|secret|token|"
    r"\bgit\s+(push|reset|clean|checkout\s+--|rebase)|\bdd\b|\bmkfs|\bdiskutil\b|>\s*/dev/"
    r")")


def load():
    try:
        data = json.loads(FILE.read_text())
        return {**DEFAULTS, **(data if isinstance(data, dict) else {})}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(settings):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    data = {**load(), **{k: bool(v) for k, v in settings.items() if k in DEFAULTS}}
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, FILE)
    return data


def own_workspace(agent, workspace):
    from app.agents import tools
    try:
        return Path(workspace).resolve() == tools.default_workspace(agent["id"]).resolve()
    except (OSError, KeyError):
        return False


def decide(agent, tool, args, workspace):
    """(True, why) when the Supervisor may approve this step itself, else
    (False, why it needs you)."""
    if not load()["supervisor_auto_approve"]:
        return False, "auto-approval is off"
    if (agent.get("approval_mode") or "dangerous") == "all":
        return False, "this agent is set to ask you for every step"
    if tool in ALWAYS_YOU:
        return False, "sending, drafts, SSH, clicking on web pages and hand-offs always need you"
    if tool in LOW_RISK_NETWORK:
        return True, "reads public information only"
    if tool in ("write_file", "edit_file"):
        if not own_workspace(agent, workspace):
            return False, "writes in a folder you chose (your real files)"
        path = str(args.get("path") or "")
        if SERIOUS.search(path):
            return False, "file name looks like secrets"
        return True, "writes only inside the agent's own workspace"
    if tool in ("run_shell", "run_python"):
        code = str(args.get("command") or args.get("code") or "")
        from app.agents import tools
        if tools.agent_secret_names(agent.get("id")):
            return False, "this agent's commands get secrets from the vault"
        if agent.get("network"):
            return False, "this agent's commands can reach the internet"
        if not own_workspace(agent, workspace):
            return False, "runs in a folder you chose (your real files)"
        if m := SERIOUS.search(code):
            return False, f"the command uses '{m.group(0).strip()}'"
        return True, "sandboxed, no internet, own workspace only"
    if tool == "mcp_call":
        from app.integrations import mcp
        try:
            server = mcp.find(args.get("server"))
        except mcp.McpError:
            return False, "unknown MCP server"
        t = mcp.tool_of(server, str(args.get("tool") or ""))
        if t and t.get("read_only"):
            return True, "the MCP server marks this tool as read-only"
        return False, "this MCP tool can change things"
    return False, "not on the low-risk list"
