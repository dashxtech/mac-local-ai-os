"""Chat presets (e.g. "Fast" and "Deep"): temperature, max tokens,
reasoning effort and system prompt saved under one name.

Presets can be imported from Open WebUI custom models (webui.db, opened
read-only) so tuned settings carry over 1:1.
"""
import json
import os
import re
import sqlite3
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import BASE_DIR, DATA_DIR
from app.services.model_operations import authorize

router = APIRouter(
    prefix="/api/v1/ai/presets",
    tags=["presets"],
    dependencies=[Depends(authorize)],
)

PRESETS_FILE = DATA_DIR / "presets.json"
REASONING = ("auto", "none", "low", "medium", "high")

OPEN_WEBUI_DBS = [
    Path(os.environ["LOCAL_AI_OPENWEBUI_DB"])
    if os.environ.get("LOCAL_AI_OPENWEBUI_DB") else None,
    BASE_DIR.parent / "open-webui/data/webui.db",
    Path.home() / ".local/share/local-ai/open-webui/data/webui.db",
]


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=300)
    provider: str = Field(default="splash", pattern="^(auto|splash|claude_code|codex|antigravity|grok)$")
    model: str | None = Field(default=None, max_length=512)
    temperature: float = Field(default=0.6, ge=0, le=2)
    max_tokens: int = Field(default=8192, ge=1, le=32768)
    reasoning: str = Field(default="auto", pattern="^(auto|none|low|medium|high)$")
    system_prompt: str = Field(default="", max_length=100_000)


def load():
    try:
        return json.loads(PRESETS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save(data):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PRESETS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, PRESETS_FILE)


def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:40] or uuid.uuid4().hex[:8]


@router.get("")
async def list_presets():
    data = load()
    return {"presets": sorted(
        ({"id": k, **v} for k, v in data.items()), key=lambda p: p["name"])}


@router.post("", status_code=201)
async def create_preset(body: Preset):
    data = load()
    pid = slug(body.name)
    if pid in data:
        raise HTTPException(409, "A preset with this name exists")
    data[pid] = body.model_dump()
    save(data)
    return {"id": pid, **data[pid]}


@router.put("/{pid}")
async def update_preset(pid: str, body: Preset):
    data = load()
    if pid not in data:
        raise HTTPException(404, "Preset not found")
    data[pid] = body.model_dump()
    save(data)
    return {"id": pid, **data[pid]}


@router.delete("/{pid}", status_code=204)
async def delete_preset(pid: str):
    data = load()
    if data.pop(pid, None) is None:
        raise HTTPException(404, "Preset not found")
    save(data)


def read_open_webui(db_path):
    uri = f"file:{db_path}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        rows = con.execute(
            "SELECT id, name, base_model_id, params, meta FROM model "
            "WHERE is_active IS NULL OR is_active = 1"
        ).fetchall()
    finally:
        con.close()

    found = []
    for mid, name, base, params, meta in rows:
        try:
            p = json.loads(params or "{}")
        except ValueError:
            p = {}
        try:
            m = json.loads(meta or "{}")
        except ValueError:
            m = {}
        effort = p.get("reasoning_effort")
        reasoning = effort if effort in REASONING else "auto"
        try:
            temperature = float(p.get("temperature", 0.6))
        except (TypeError, ValueError):
            temperature = 0.6
        try:
            max_tokens = int(p.get("max_tokens") or 8192)
        except (TypeError, ValueError):
            max_tokens = 8192
        found.append({
            "source_id": mid,
            "preset": Preset(
                name=(name or mid)[:60],
                description=(m.get("description") or "")[:300],
                provider="splash",
                model=base,
                temperature=min(2.0, max(0.0, temperature)),
                max_tokens=min(32768, max(1, max_tokens)),
                reasoning=reasoning,
                system_prompt=(p.get("system") or "")[:100_000],
            ),
        })
    return found


@router.post("/import-openwebui")
async def import_open_webui():
    db = next((p for p in OPEN_WEBUI_DBS if p and p.is_file()), None)
    if db is None:
        raise HTTPException(404, "Open WebUI database not found")
    try:
        found = read_open_webui(db)
    except sqlite3.Error as exc:
        raise HTTPException(502, f"Could not read Open WebUI: {exc}")

    data = load()
    imported = []
    for item in found:
        pid = slug(item["preset"].name)
        data[pid] = item["preset"].model_dump()
        imported.append(pid)
    save(data)
    return {"source": str(db), "imported": imported}
