import asyncio
import re
import shlex
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Request


def _authorize(request: Request):
    from app.services.model_operations import authorize
    return authorize(request)


router = APIRouter(prefix="/api/v1/models", tags=["models"], dependencies=[Depends(_authorize)])

from app.core.config import CONFIG_DIR

BASE = CONFIG_DIR
PROFILES = BASE / "models"
ACTIVE = BASE / "start-splash.sh"
KEY_FILE = BASE / "splash-api-key"
MANAGER = Path.home() / ".local/bin/ai-model"
from app.core.config import SPLASH_URL

PUBLIC_FLAGS = {
    "--model",
    "--revision",
    "--draft-model",
    "--draft-revision",
    "--max-context",
    "--max-concurrent-requests",
    "--kv-format",
    "--weights",
    "--activations",
    "--default-reasoning-effort",
    "--max-cache-disk",
    "--idle-release",
    "--ple-memory",
    "--expert-memory",
    "--verify-rows",
}

def profile_settings(path: Path) -> dict:
    result = {}

    for line in path.read_text().splitlines():
        match = re.match(
            r"^\s*(--[a-z0-9-]+)\s+(.+?)\s*$",
            line,
        )

        if not match:
            continue

        flag, raw = match.groups()

        if flag not in PUBLIC_FLAGS:
            continue

        raw = raw.rstrip("\\").strip()

        try:
            parts = shlex.split(raw)
        except ValueError:
            continue

        if len(parts) == 1:
            result[flag.removeprefix("--")] = parts[0]

    return result


def inventory() -> dict:
    profiles = []
    errors = []
    configured = None

    active_bytes = (
        ACTIVE.read_bytes() if ACTIVE.is_file() else None
    )

    for path in sorted(PROFILES.glob("*.sh")):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", path.stem):
            continue

        if not path.is_file() or path.is_symlink():
            continue

        try:
            selected = (
                active_bytes is not None
                and path.read_bytes() == active_bytes
            )

            if selected:
                configured = path.stem

            profiles.append({
                "id": path.stem,
                "configured": selected,
                "settings": profile_settings(path),
            })

        except (OSError, UnicodeError):
            errors.append({
                "profile": path.stem,
                "error": "Profile could not be read",
            })

    return {
        "manager_available": MANAGER.is_file(),
        "configured_profile": configured,
        "profile_count": len(profiles),
        "profiles": profiles,
        "inventory_errors": errors,
        "operation_locked": (
            BASE / ".manager.lock"
        ).exists(),
        "management_enabled": False,
    }


async def runtime_status() -> dict:
    try:
        try:
            key = KEY_FILE.read_text().strip()
        except FileNotFoundError:
            key = ""        # Splash asks for no key by default

        async with httpx.AsyncClient(
            timeout=5,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            response = await client.get(
                f"{SPLASH_URL}/status",
                headers={"Authorization": f"Bearer {key}"} if key else {},
            )
            response.raise_for_status()
            status = response.json()

        instance = status.get("instance") or {}
        memory = status.get("memory_actual") or {}
        kv = status.get("kv") or {}
        metal = status.get("metal") or {}
        requests = status.get("requests") or {}

        return {
            "reachable": True,
            "ready": status.get("ready"),
            "model": instance.get("model"),
            "pid": instance.get("pid"),
            "context_tokens": status.get(
                "maximum_context_tokens"
            ),
            "memory_bytes": memory.get("current_bytes"),
            "kv_bytes": kv.get("allocated_bytes"),
            "memory_pressure": status.get("memory_pressure"),
            "thermal_state": status.get("thermal_state"),
            "metal_healthy": metal.get("healthy"),
            "active_requests": len(
                status.get("active_requests") or []
            ),
            "completed_requests": requests.get("completed"),
            "failed_requests": requests.get("failed"),
        }

    except Exception as exc:
        return {
            "reachable": False,
            "ready": None,
            "error": type(exc).__name__,
        }


@router.get("/inventory")
async def get_inventory():
    return await asyncio.to_thread(inventory)


@router.get("/runtime")
async def get_runtime():
    return await runtime_status()


@router.get("/status")
async def get_status():
    profiles, runtime = await asyncio.gather(
        asyncio.to_thread(inventory),
        runtime_status(),
    )

    return {
        "inventory": profiles,
        "runtime": runtime,
    }
