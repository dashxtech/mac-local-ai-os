"""Newer versions of the programs behind the add-ons: the voice engine
(mlx-audio, in its own Python) and Apple's container tool (the Linux sandbox).
The add-ons' models are Hugging Face models: see model_updates.
"""
import asyncio
import re

from app.services import engine_install as ei, engine_updates as eu, updates
from app.services.engine_install import InstallError

VOICE, SANDBOX = "addon:voice-engine", "addon:sandbox"
PYPI = "https://pypi.org/pypi/mlx-audio/json"
CONTAINER = "https://api.github.com/repos/apple/container/releases/latest"
WHERE = "Settings > Add-ons"


def voice_engine_version():
    from app.services import voice
    found = next(voice.TTS_DIR.glob("lib/python*/site-packages/mlx_audio-*.dist-info"), None)
    return found.name[len("mlx_audio-"):-len(".dist-info")] if found else None


class Addons(updates.Source):
    async def items(self):
        from app.agents import vm
        from app.services import voice
        out = []
        v = await asyncio.to_thread(voice_engine_version)
        if v:
            out.append({"key": VOICE, "name": "Voice engine (mlx-audio)", "installed": v, "addon": "natural_voice",
                        "where": WHERE, "blocked": None if voice._uv() else "uv is needed for this and was not found.",
                        "hint": "The voices are tested after the update; if they do not speak, the old version comes back."})
        if vm.cli():
            code, text = await vm.run([vm.cli(), "--version"], timeout=10)
            m = re.search(r"\d+\.\d+[\w.]*", text) if code == 0 else None
            if m:
                out.append({"key": SANDBOX, "name": "Linux sandbox (Apple container)", "installed": m.group(0),
                            "addon": "sandbox", "where": WHERE,
                            "hint": "Running sandboxes are stopped, and macOS asks for your password on this Mac."})
        return out

    async def latest(self, item):
        if item["key"] == VOICE:
            return {"latest": (await eu._fetch(PYPI)).json()["info"]["version"]}
        return {"latest": eu.clean((await eu._fetch(CONTAINER)).json()["tag_name"])}

    async def update(self, item, job):
        await (self._voice if item["key"] == VOICE else self._sandbox)(item, job)

    async def _voice(self, item, job):
        from app.services import voice
        if voice.TTS_JOB.get("state") == "running":
            raise InstallError("Voices are being installed. Wait until that is done.")
        py, uv = str(voice.tts_python()), voice._uv()
        code, frozen = await ei.run([uv, "pip", "freeze", "--python", py], 120)
        if code != 0 or "mlx-audio" not in frozen:
            raise InstallError("The installed voice packages could not be listed, so nothing was changed")
        keep = voice.TTS_DIR / "before-update.txt"
        keep.write_text("\n".join(x for x in frozen.splitlines() if re.match(r"[\w.-]+( @ |==)", x)) + "\n")
        await updates.idle("the voices", job)
        job["step"] = f"Installing mlx-audio {item['latest']}"
        try:
            code, text = await ei.run([uv, "pip", "install", "--python", py, f"mlx-audio=={item['latest']}"], 1800)
            if code != 0:
                raise InstallError("uv could not install it: " + text.strip()[-240:])
            await ei.run(voice.tts_cleanup_command(py), 300)
            await self._speak(job)
        except BaseException as exc:
            job["step"] = f"Putting version {item['installed']} back"
            code, text = await ei.run([uv, "pip", "install", "--python", py, "-r", str(keep)], 1800)
            voice.WORKER.kill()
            if code != 0:
                raise InstallError("The update failed and the old version could not be put back. Remove and install "
                                   "Natural voices again in Settings > Add-ons.") from None
            if isinstance(exc, InstallError):
                raise InstallError(f"{exc} Version {item['installed']} is in use again.") from None
            raise
        job["note"] = f"Updated to {item['latest']}. The voices were tested and speak."

    @staticmethod
    async def _speak(job):
        """One short sentence with every downloaded voice you use."""
        from fastapi import HTTPException
        from app.services import voice
        voice.WORKER.kill()              # the next request starts the new version
        for code in ["en", *[c for c in voice.settings()["languages"] if c != "en"]]:
            if not voice.voice_downloaded(code):
                continue
            job["step"] = f"Testing the {voice.NATURAL[code]['label']} voice"
            before = voice.FALLBACKS.get(code)
            try:
                wav, _ = await voice.speak("OK.", code)
            except (RuntimeError, HTTPException) as exc:
                raise InstallError(f"The {voice.NATURAL[code]['label']} voice did not speak after the update.") from exc
            failed = voice.FALLBACKS.get(code)
            if not wav or (failed and failed is not before):       # another voice had to speak instead
                raise InstallError(f"The {voice.NATURAL[code]['label']} voice did not speak after the update.")

    async def _sandbox(self, item, job):
        from app.agents import vm
        if vm.INSTALL["running"] or vm._pull["running"]:
            raise InstallError("The sandbox is being installed already")

        async def used():
            return "agents work in it" if any(not v["trial"] and v["idle_seconds"] < 60 for v in vm.vms_view()) else None
        await updates.idle("the sandbox", job, used)
        job["step"] = "Stopping the sandbox"
        await vm.stop_all()
        await vm.run([vm.cli(), "system", "stop"], timeout=120)
        work = asyncio.create_task(vm.install_tool())
        try:
            while not work.done():
                await asyncio.wait([work], timeout=1)
                job["step"] = vm.INSTALL["step"] or job["step"]
        finally:
            if vm.INSTALL["error"]:
                await vm.prepare()          # the old version goes on working
        if vm.INSTALL["error"]:
            raise InstallError(vm.INSTALL["error"])
        now = next((i for i in await self.items() if i["key"] == SANDBOX), None)
        if not now or not eu.newer(now["installed"], item["installed"]):
            raise InstallError("The installer finished, but the version did not change")
        job["note"] = f"Updated to {now['installed']}. The sandbox is ready."


ADDONS = Addons()
