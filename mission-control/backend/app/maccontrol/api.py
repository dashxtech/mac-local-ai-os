"""Mac control API (/api/v1/mac-control). Admin only.

Turning things on (the feature, remote use, cloud pictures) works only on the
Mac itself: somebody with a stolen phone session cannot open the door.
"""
import base64
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.maccontrol import commands, control, recordings, service, settings as mac_settings
from app.maccontrol.bridge import HelperError, bridge
from app.services import audit_log
from app.services.model_operations import authorize

log = logging.getLogger("maccontrol")
router = APIRouter(prefix="/api/v1/mac-control", tags=["mac-control"], dependencies=[Depends(authorize)])


def on_mac(request, what="Do this"):
    if control.request_origin(request) != "mac":
        raise HTTPException(403, f"{what} on the Mac itself")


def refuse(exc):
    raise HTTPException(409, str(exc))


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    remote: bool | None = None
    bar: bool | None = None
    voice_commands: bool | None = None
    cloud_pictures: bool | None = None
    bar_key: str | None = None
    stop_key: str | None = None


@router.get("")
async def get_status(request: Request):
    return {**await service.status(), "here": control.request_origin(request) == "mac",
            "commands": commands.catalog()}


@router.put("/settings")
async def put_settings(body: SettingsBody, request: Request):
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    if set(changes) - {"enabled", "remote"} or changes.get("enabled") or changes.get("remote"):
        on_mac(request, "Change this")
    if changes.get("bar_key", "ctrl+alt+space") not in mac_settings.BAR_KEYS or \
            changes.get("stop_key", "ctrl+alt+escape") not in mac_settings.STOP_KEYS:
        raise HTTPException(422, "Unknown shortcut")
    mac_settings.save(changes)
    audit_log.record("mac.settings", changes)
    s = control.session
    if s and (changes.get("enabled") is False or (changes.get("remote") is False and s.origin == "remote")):
        await control.stop("the settings change")
    if bridge.connected and set(changes) & {"bar", "bar_key", "stop_key"}:
        try:
            await service.configure()
        except HelperError as exc:
            log.warning("helper settings: %s", exc)
    service.wake.set()
    return await get_status(request)


@router.post("/install", status_code=202)
async def install(request: Request):
    on_mac(request, "Install the helper")
    if not service.building:
        control.background(service.install())
    return {"ok": True}


class PermissionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern="^(accessibility|screen|microphone)$")


@router.post("/permissions")
async def permissions(body: PermissionBody, request: Request):
    on_mac(request, "Give permissions")
    try:
        await bridge.request("request_permission", kind=body.kind)
    except HelperError as exc:
        refuse(exc)
    return {"ok": True}


@router.post("/reveal")
async def reveal(request: Request):
    on_mac(request, "Show the helper in Finder")
    try:
        await service.reveal()
    except HelperError as exc:
        refuse(exc)
    return {"ok": True}


# ---- live view ------------------------------------------------------------------

@router.get("/live")
async def live(request: Request):
    problem = control.origin_problem(control.request_origin(request))
    s = control.state()
    if problem:                 # from another device with the switch off: only that something runs, and Stop
        return {"active": s["active"], "who": s.get("who"), "hidden": True, "replay": None, "recording": None}
    return {**s, "hidden": False}


@router.get("/picture")
async def picture(request: Request):
    if control.origin_problem(control.request_origin(request)):
        raise HTTPException(403, "The live view is off for other devices")
    try:
        jpeg = await control.picture()
    except control.ControlError as exc:
        refuse(exc)
    if not jpeg:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return Response(base64.b64decode(jpeg), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/stop")
async def stop(request: Request):
    # always allowed, from anywhere the user is signed in
    return {"stopped": await control.stop("you")}


# ---- instant commands --------------------------------------------------------------

class CommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=20000)


@router.post("/command")
async def command(body: CommandBody, request: Request):
    """Talk mode asks here first. {"matched": false} = send it to the model."""
    s = mac_settings.load()
    if not (s["enabled"] and s["voice_commands"] and bridge.connected) or control.request_origin(request) != "mac":
        return {"matched": False}
    cmd = commands.match(body.text)
    if cmd is None or (cmd["do"] == "stop" and control.session is None):
        return {"matched": False}
    try:
        return {"matched": True, "ok": True, "text": await commands.run(cmd)}
    except control.ControlError as exc:
        return {"matched": True, "ok": False, "text": str(exc)}


# ---- recordings --------------------------------------------------------------------

def rec_view(r):
    return {**r, "steps": [{**st, "text_line": recordings.step_text(st)} for st in r["steps"]]}


@router.get("/recordings")
async def list_recordings():
    return {"recordings": [rec_view(r) for r in reversed(recordings.load())]}


@router.get("/windows")
async def windows(app: str, request: Request):
    on_mac(request, "Record")
    try:
        control.check_allowed("mac")
        a = (await control.prepare_open({"app": app})).args
    except control.ControlError as exc:
        refuse(exc)
    return {"app": a["app"], "windows": a["windows"]}


class RecordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app: str = Field(min_length=1, max_length=100)
    window: int | None = None


@router.post("/recordings/start")
async def start_recording(body: RecordBody, request: Request):
    on_mac(request, "Record")
    try:
        return await recordings.start(body.app, body.window)
    except control.ControlError as exc:
        refuse(exc)


class FinishBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=80)
    keep: bool = True


@router.post("/recordings/finish")
async def finish_recording(body: FinishBody):
    if not body.keep:
        await recordings.cancel()
        return {"ok": True}
    try:
        return rec_view(await recordings.finish(body.name))
    except control.ControlError as exc:
        refuse(exc)


class RecordingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=80)
    remove_step: int | None = Field(default=None, ge=0)
    ask_step: int | None = Field(default=None, ge=0)      # switch "ask each time" of a typing step


@router.patch("/recordings/{rid}")
async def patch_recording(rid: str, body: RecordingPatch):
    items = recordings.load()
    r = next((x for x in items if x["id"] == rid), None)
    if r is None:
        raise HTTPException(404, "Recording not found")
    if body.name:
        if any(x["id"] != rid and x["name"].lower() == body.name.strip().lower() for x in items):
            raise HTTPException(409, "Another recording has this name")
        r["name"] = body.name.strip()
    for n in (body.remove_step, body.ask_step):
        if n is not None and n >= len(r["steps"]):
            raise HTTPException(422, "No such step")
    if body.ask_step is not None:
        st = r["steps"][body.ask_step]
        if st["kind"] != "type":
            raise HTTPException(422, "Only typing steps can ask for text")
        st["ask"] = not st.get("ask")
    if body.remove_step is not None:
        r["steps"].pop(body.remove_step)
        if not r["steps"]:
            raise HTTPException(422, "A recording needs at least one step. Delete the recording instead.")
    recordings.save(items)
    return rec_view(r)


@router.delete("/recordings/{rid}", status_code=204)
async def delete_recording(rid: str):
    items = recordings.load()
    if not any(r["id"] == rid for r in items):
        raise HTTPException(404, "Recording not found")
    recordings.save([r for r in items if r["id"] != rid])


@router.post("/recordings/{rid}/replay")
async def replay(rid: str, request: Request):
    try:
        return recordings.start_replay(rid, control.request_origin(request))
    except control.ControlError as exc:
        refuse(exc)


class AnswerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="", max_length=5000)


@router.post("/replay/continue")
async def replay_continue(body: AnswerBody, request: Request):
    problem = control.origin_problem(control.request_origin(request))
    if problem:
        raise HTTPException(403, problem)
    try:
        recordings.answer(body.text)
    except control.ControlError as exc:
        refuse(exc)
    return {"ok": True}
