"""The assistant's name: how chats in Hub, Ask AI, Talk and the chat apps
(Telegram, Discord, WhatsApp, iMessage) introduce themselves.

Asked "what is your name?", every engine answers with this name instead of
its own ("I'm Copilot", "I'm Claude"...). Asked which model it runs on, it
still names the real engine honestly. Agents introduce themselves with their
own name and the company ("Supervisor from DashX Technologies"). The API for
other apps is left alone (those apps bring their own prompts).
"""
import json
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import DATA_DIR

SETTINGS_FILE = DATA_DIR / "assistant.json"
DEFAULT_NAME = "Mac Local AI OS by DashX Technologies"
DEFAULT_COMPANY = "DashX Technologies"


def settings():
    try:
        raw = json.loads(SETTINGS_FILE.read_text())
        raw = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        raw = {}
    name = " ".join(str(raw.get("name") or "").split())[:80] or DEFAULT_NAME
    company = " ".join(str(raw.get("company") or "").split())[:80] or DEFAULT_COMPANY
    return {"enabled": raw.get("enabled", True) is not False, "name": name, "company": company,
            "agents": raw.get("agents", True) is not False}


def save_settings(s):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"enabled": bool(s["enabled"]), "name": s["name"],
                               "company": s.get("company") or DEFAULT_COMPANY,
                               "agents": s.get("agents", True) is not False}, indent=1))
    os.replace(tmp, SETTINGS_FILE)


def engine_label(provider, model):
    names = {"splash": "Splash (local)", "claude_code": "Claude Code", "codex": "Codex",
             "antigravity": "Antigravity", "grok": "Grok Build"}
    if provider in (None, "", "auto"):
        provider = None
    label = names.get(provider or "", provider or "")
    if model and str(model) not in ("auto", label):
        label = f"{label}, model {model}" if label else str(model)
    return label


def identity(provider=None, model=None):
    """System prompt line, or "" when switched off."""
    s = settings()
    if not s["enabled"]:
        return ""
    engine = engine_label(provider, model)
    runs = f" Right now you run on {engine}." if engine else ""
    return (f"You are {s['name']}, the AI assistant of the user's own Mac Local AI OS app. "
            f"If asked your name or who you are, say you are {s['name']}; do not introduce yourself "
            f"with another product's name.{runs} If asked which AI model or engine you are, answer "
            "honestly with the real one.")


def agent_identity(agent_name, provider=None, model=None):
    """For agents: "I'm Supervisor from DashX Technologies", honest about the engine."""
    s = settings()
    if not s["agents"]:
        return ""
    engine = engine_label(provider, model)
    runs = f" You run on {engine}." if engine else ""
    return (f"If asked who you are, introduce yourself as {agent_name} from {s['company']} "
            f"(an agent of {s['name']}); do not introduce yourself with another product's name.{runs} "
            "If asked which AI model or engine you are, answer honestly with the real one.")


def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"], dependencies=[Depends(_authorize)])


@router.get("")
async def get_assistant():
    return {**settings(), "default_name": DEFAULT_NAME, "default_company": DEFAULT_COMPANY}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    name: str | None = Field(default=None, max_length=80)
    company: str | None = Field(default=None, max_length=80)
    agents: bool | None = None


@router.put("")
async def put_assistant(body: Body, request: Request):
    if (getattr(request.state, "principal", None) or {}).get("role", "admin") != "admin":
        raise HTTPException(403, "Only an admin can change the assistant's name")
    s = settings()
    if body.enabled is not None:
        s["enabled"] = body.enabled
    if body.name is not None:
        s["name"] = " ".join(body.name.split()) or DEFAULT_NAME
    if body.company is not None:
        s["company"] = " ".join(body.company.split()) or DEFAULT_COMPANY
    if body.agents is not None:
        s["agents"] = body.agents
    save_settings(s)
    from app.services import audit_log
    audit_log.record("assistant.settings", s)
    return {**settings(), "default_name": DEFAULT_NAME, "default_company": DEFAULT_COMPANY}
