from app.services.conversations import router as conversations_router
from app.services.usage import router as usage_router
from app.services.auth import router as auth_router
from app.services.presets import router as presets_router
from app.services.model_hub import router as model_hub_router, restore_downloads
from app.services.benchmarks import router as benchmarks_router
from app.services.attachments import router as attachments_router
from app.services.vault import router as vault_router
from app.services.connections import router as connections_router
from app.services.policies import router as policies_router
from app.services import audit_log
from app.services.users import router as users_router
from app.services.lan import router as lan_router, LanGuard
from app.agents.api import router as agents_router
from app.agents.city import router as city_router
from app.monitoring.api import ROUTERS as monitoring_routers
from app.agents.search_api import router as search_router
from app.usage.api import ROUTERS as usage_routers
from app.monitoring.monitor import Monitor
from app.agents.runtime import runtime as agent_runtime
from app.knowledge.api import router as knowledge_router
from app.knowledge.projects import router as projects_router, ws_router as workspaces_router
from app.knowledge import ingest as knowledge_ingest
from app.workflows.api import router as workflows_router
from app.workflows.engine import engine as workflow_engine
from app.workflows import notify as notifications
from app.services.conversation_store import initialize_database
from app.services.ai_gateway import router as ai_gateway_router
from app.services.model_operations import (
    router as model_operations_router,
    restore_operation_history,
    shutdown_operations,
)
from app.services.model_manager import router as model_manager_router
import asyncio
import os
import contextlib
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, WebSocket, WebSocketDisconnect
from app.services.model_operations import authorize

from app.core.config import (
    APP_NAME,
    APP_VERSION,
    TELEMETRY_INTERVAL,
)
from app.services.system import system_info, system_snapshot
from app.services.inventory import collector_inventory
from app.services.native import NativeTelemetry


@asynccontextmanager
async def lifespan(app):
    await initialize_database()
    await asyncio.to_thread(restore_operation_history)
    restore_downloads()
    from app.services import model_hub
    await asyncio.to_thread(model_hub.tidy_profile_names)
    knowledge_ingest.recover_jobs()
    # settings that still name a removed engine (Gemini CLI) move to its replacement
    from app.providers import retired
    try:
        retired.migrate()
    except Exception:  # noqa: BLE001 - never stop the app from starting
        retired.log.exception("engine migration failed")
    await agent_runtime.start()
    await workflow_engine.start()

    app.state.snapshot = await asyncio.to_thread(system_snapshot)
    app.state.sequence = 1
    app.state.native = NativeTelemetry()
    await app.state.native.start()
    app.state.monitor = Monitor(app)
    await app.state.monitor.start()

    async def collect():
        while True:
            await asyncio.sleep(TELEMETRY_INTERVAL)
            app.state.snapshot = await asyncio.to_thread(system_snapshot)
            app.state.sequence += 1

    task = asyncio.create_task(collect())

    # Module 29: resource limits apply at start, old data is cleaned every 6 hours.
    from app.system import retention
    with contextlib.suppress(Exception):
        retention.apply_limits()

    async def cleanup():
        while True:
            await asyncio.sleep(300)
            with contextlib.suppress(Exception):
                await asyncio.to_thread(retention.run)
            await asyncio.sleep(6 * 3600 - 300)

    cleaner = asyncio.create_task(cleanup())

    # Background service only: pick up code changes (rebuild UI, restart backend) by itself.
    from app.system import autoreload
    watcher = asyncio.create_task(autoreload.watch()) if autoreload.enabled() else None

    # Telegram bot (long polling; idles until a token is saved and it is switched on)
    from app.services import telegram
    telegram_poller = None if os.environ.get("LOCAL_AI_NO_TELEGRAM") else asyncio.create_task(telegram.poll_forever())

    # Discord bot (gateway websocket; idles until a token is saved and it is switched on)
    from app.services import discord
    discord_bot = None if os.environ.get("LOCAL_AI_NO_DISCORD") else asyncio.create_task(discord.run_forever())

    # iMessage (reads Messages' database on this Mac; idles until switched on)
    from app.services import imessage
    imessage_loop = None if os.environ.get("LOCAL_AI_NO_IMESSAGE") else asyncio.create_task(imessage.run_forever())

    # Mac control helper (idles until switched on in Settings > Mac control)
    from app.maccontrol import service as mac_service
    mac_loop = None if os.environ.get("LOCAL_AI_NO_MAC_CONTROL") else asyncio.create_task(mac_service.run_forever())

    # Automations (When -> Only if -> Do)
    from app.services import automations
    automations_loop = None if os.environ.get("LOCAL_AI_NO_AUTOMATIONS") else asyncio.create_task(automations.loop())

    # Model lists of Claude Code, Codex and Antigravity (checked every few hours)
    from app.providers import model_catalog
    models_loop = None if os.environ.get("LOCAL_AI_NO_MODEL_CATALOG") else asyncio.create_task(model_catalog.loop())

    # Newer versions of the local engines (checked every few hours)
    from app.services import engine_autostart, engine_updates
    engines_start = asyncio.create_task(engine_autostart.start_all())
    updates_loop = None if os.environ.get("LOCAL_AI_NO_ENGINE_UPDATES") else asyncio.create_task(engine_updates.loop())

    try:
        yield
    finally:
        if models_loop:
            models_loop.cancel()
        engines_start.cancel()
        if updates_loop:
            updates_loop.cancel()
        await app.state.monitor.stop()
        await workflow_engine.stop()
        await agent_runtime.stop()
        try:
            await shutdown_operations()
        finally:
            await app.state.native.stop()
        task.cancel()
        cleaner.cancel()
        if watcher:
            watcher.cancel()
        if telegram_poller:
            telegram_poller.cancel()
        if discord_bot:
            discord_bot.cancel()
        if imessage_loop:
            imessage_loop.cancel()
        from app.agents import browser
        with contextlib.suppress(Exception):
            await browser.close_all()
        from app.services import embedder
        embedder.stop()
        from app.agents import vm
        with contextlib.suppress(Exception):
            await vm.stop_all()
        if automations_loop:
            automations_loop.cancel()
        if mac_loop:
            mac_loop.cancel()
            await asyncio.gather(mac_loop, return_exceptions=True)
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title=APP_NAME,
    version=APP_VERSION,
    lifespan=lifespan,
)


app.include_router(model_manager_router)
app.include_router(model_operations_router)
app.include_router(ai_gateway_router)
app.include_router(conversations_router)
app.include_router(usage_router)
app.include_router(auth_router)
app.include_router(presets_router)
app.include_router(benchmarks_router)
app.include_router(model_hub_router)
app.include_router(attachments_router)
app.include_router(vault_router)
app.include_router(connections_router)
app.include_router(policies_router)
app.include_router(audit_log.make_router())
app.include_router(users_router)
app.include_router(lan_router)
from app.services.remote_access import router as remote_access_router  # noqa: E402
app.include_router(remote_access_router)
from app.services.remote_access import signins as signins_router  # noqa: E402
app.include_router(signins_router)
from app.services.voice import router as voice_router  # noqa: E402
from app.services.telegram import router as telegram_router  # noqa: E402
from app.services.discord import router as discord_router  # noqa: E402
from app.services.user_memory import router as memory_router  # noqa: E402
from app.services.automations import router as automations_router  # noqa: E402
from app.services.configurator import router as configurator_router  # noqa: E402
from app.services.inbox import router as inbox_router  # noqa: E402
from app.agents.methods import router as methods_router  # noqa: E402
app.include_router(voice_router)
app.include_router(telegram_router)
app.include_router(discord_router)
from app.services import imessage as imessage_service, whatsapp as whatsapp_service  # noqa: E402
app.include_router(imessage_service.router)
app.include_router(whatsapp_service.router)
app.include_router(whatsapp_service.public)
from app.services.assistant import router as assistant_router  # noqa: E402
app.include_router(assistant_router)
from app.agents.vm import router as sandbox_router  # noqa: E402
from app.services.engine_updates import router as engine_updates_router  # noqa: E402
app.include_router(engine_updates_router)
from app.services.uv_tools import router as uv_tools_router  # noqa: E402
app.include_router(uv_tools_router)
from app.services.updates import router as updates_router  # noqa: E402
app.include_router(updates_router)
from app.services.engine_install import router as engine_install_router  # noqa: E402
app.include_router(engine_install_router)
app.include_router(sandbox_router)
from app.services import compat_api  # noqa: E402
app.include_router(compat_api.router)
app.include_router(compat_api.api)
app.add_exception_handler(compat_api.CompatError, compat_api.error_handler)
from app.services.extras import router as extras_router  # noqa: E402
app.include_router(extras_router)
from app.services.widgets import router as widgets_router  # noqa: E402
app.include_router(widgets_router)
app.include_router(memory_router)
app.include_router(automations_router)
app.include_router(configurator_router)
app.include_router(inbox_router)
app.include_router(methods_router)
from app.integrations.mcp_server_api import router as mcp_server_router  # noqa: E402
app.include_router(mcp_server_router)
app.include_router(agents_router)
app.include_router(city_router)
app.include_router(search_router)
for _r in usage_routers:
    app.include_router(_r)
for _r in monitoring_routers:
    app.include_router(_r)
app.include_router(knowledge_router)
app.include_router(projects_router)
app.include_router(workspaces_router)
app.include_router(workflows_router)
app.include_router(notifications.make_router())
app.add_middleware(LanGuard)
# 171G: compress JSON and the UI (live streams are left alone by GZipMiddleware)
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)
from app.services.router_api import router as router_api_router  # noqa: E402
from app.services.export import router as export_router  # noqa: E402
from app.system.api import router as system_router  # noqa: E402
app.include_router(system_router)
from app.system.diagnostics import router as diagnostics_router  # noqa: E402
app.include_router(diagnostics_router)
app.include_router(router_api_router)
app.include_router(export_router)
from app.integrations.api import router as integrations_router  # noqa: E402

app.include_router(integrations_router)
from app.integrations.mcp_api import router as mcp_router  # noqa: E402
app.include_router(mcp_router)
from app.integrations.catalog_api import callback_router as app_catalog_callback  # noqa: E402
from app.integrations.catalog_api import router as app_catalog_router  # noqa: E402
app.include_router(app_catalog_router)
app.include_router(app_catalog_callback)
from app.system.engine_stats import router as engine_stats_router  # noqa: E402
app.include_router(engine_stats_router)
from app.system.storage_move import router as storage_move_router  # noqa: E402
app.include_router(storage_move_router)
from app.services.masking import router as masking_router  # noqa: E402
app.include_router(masking_router)
from app.system.setup import router as setup_router  # noqa: E402
app.include_router(setup_router)
from app.services.engines import router as engines_router  # noqa: E402
app.include_router(engines_router)
from app.services.ram import router as ram_router  # noqa: E402
app.include_router(ram_router)
from app.services.helper_model import router as helper_router  # noqa: E402
app.include_router(helper_router)
from app.maccontrol.api import router as mac_control_router  # noqa: E402
app.include_router(mac_control_router)

@app.get("/api/v1/info")
def root():
    return {
        "name": APP_NAME,
        "version": APP_VERSION,
        "status": "online",
        "documentation": "/docs",
    }


@app.get("/api/v1/health")
async def health():
    return {
        "status": "online",
        "version": APP_VERSION,
        "telemetry_sequence": getattr(app.state, "sequence", 0),
        "mode": "service" if os.environ.get("LOCAL_AI_SERVICE") == "1" else "terminal",
    }


@app.get("/api/v1/system", dependencies=[Depends(authorize)])
def system():
    return system_info()


@app.get("/api/v1/collectors", dependencies=[Depends(authorize)])
def collectors():
    return {
        "collectors": collector_inventory()
    }


@app.get("/api/v1/telemetry/latest", dependencies=[Depends(authorize)])
async def latest():
    return {
        "sequence": app.state.sequence,
        "system": app.state.snapshot,
                "native": app.state.native.snapshot(),
    }


@app.websocket("/ws/telemetry")
async def telemetry(websocket: WebSocket):
    # 171F: only the app's own page may open the live feed (no other sites, no DNS rebinding)
    from app.services.model_operations import ALLOWED_HOSTS, ALLOWED_ORIGINS
    client = websocket.client.host if websocket.client else ""
    origin = websocket.headers.get("origin")
    if client in ("127.0.0.1", "::1") and (websocket.headers.get("host") not in ALLOWED_HOSTS
                                           or (origin and origin not in ALLOWED_ORIGINS)):
        await websocket.close(code=1008)
        return
    if client in ("127.0.0.1", "::1"):
        # remote access set up: a tunnel visitor looks local, so a sign-in is needed here too
        from app.services import model_operations as ops, users
        if ops._password_on_mac() and not users.principal_from_cookie(websocket.cookies.get(users.USER_COOKIE)):
            await websocket.close(code=1008)
            return
    await websocket.accept()

    from app.services import lifecycle
    try:
        while not lifecycle.STOPPING:
            await websocket.send_json({
                "type": "telemetry",
                "sequence": app.state.sequence,
                "system": app.state.snapshot,
                "native": app.state.native.snapshot(),
            })

            await asyncio.sleep(TELEMETRY_INTERVAL)

    except (WebSocketDisconnect, OSError):
        pass
    else:
        with contextlib.suppress(Exception):
            await websocket.close(1001)


@app.get("/api/v1/telemetry/native", dependencies=[Depends(authorize)])
async def native_telemetry():
    return app.state.native.snapshot()


@app.get("/api/v1/ai/status", dependencies=[Depends(authorize)])
async def ai_status():
    return app.state.native.snapshot()["splash"]


# 164K: serve the built UI (frontend/dist) from the backend, so other
# devices can use https://<this-mac>.local:<port>. On the Mac itself the
# Vite dev server on :5173 keeps working as before.
from pathlib import Path  # noqa: E402

from fastapi.staticfiles import StaticFiles  # noqa: E402

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"

class UiFiles(StaticFiles):
    """171G: file names under /assets contain a content hash, so browsers may keep
    them for a year; index.html is always checked again, so updates show at once."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path.startswith("assets/") and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif path in ("", ".", "index.html") or path.endswith(".html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


if (FRONTEND_DIST / "index.html").exists():
    app.mount("/", UiFiles(directory=FRONTEND_DIST, html=True), name="ui")
else:
    @app.get("/")
    def index():
        return root()

