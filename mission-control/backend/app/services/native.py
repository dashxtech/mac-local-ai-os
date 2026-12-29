import asyncio
import json
import os
import math
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.core.config import COLLECTORS_DIR


PYTHON = "/usr/bin/python3"

SOURCES = {
    "smc": (
        "smc/stable-v2",
        "collect.py",
        (),
        False,
    ),
    "memory": (
        "memory/stable-v1",
        "collect.py",
        (),
        False,
    ),
    "storage": (
        "storage/stable-v1",
        "collect.py",
        ("--stream",),
        True,
    ),
    "powermetrics": (
        "powermetrics/stable-v2",
        "supervisor-v2.py",
        (),
        True,
    ),
}

from app.core.config import SPLASH_URL
from app.core.config import CONFIG_DIR

KEY_FILE = CONFIG_DIR / "splash-api-key"


def splash_headers():
    """Splash asks for no key by default; the file exists only when one was set."""
    try:
        key = KEY_FILE.read_text().strip()
    except FileNotFoundError:
        key = ""
    return {"Authorization": f"Bearer {key}"} if key else {}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def safe_json(raw):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")
    json.dumps(data, allow_nan=False)
    return data


def parse_metrics(raw):
    metrics = {}

    for line in raw.splitlines():
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        parts = line.rsplit(None, 1)

        if len(parts) != 2:
            continue

        name, value = parts

        try:
            number = float(value)
        except ValueError:
            continue

        metrics[name] = (
            number if math.isfinite(number) else None
        )

    return metrics


class NativeTelemetry:

    def __init__(self):
        self.cache = {}
        self.tasks = []
        self.processes = {}

    def publish(self, name, data):
        self.cache[name] = {
            "status": "available",
            "timestamp": utc_now(),
            "received": time.monotonic(),
            "data": data,
            "error": None,
        }

    def has_data(self, name):
        return self.cache.get(name, {}).get("data") is not None

    def failure(self, name, error):
        previous = self.cache.get(name, {})

        self.cache[name] = {
            **previous,
            "status": "degraded",
            "error": str(error)[:300],
        }

    def snapshot(self):
        result = {}

        for name in (*SOURCES, "splash"):
            record = dict(self.cache.get(name, {}))
            received = record.pop("received", None)

            age = (
                max(0, time.monotonic() - received)
                if received is not None else None
            )

            stale = age is None or age > 15

            record["age_seconds"] = age
            record["stale"] = stale
            record.setdefault("status", "starting")
            record.setdefault("data", None)
            record.setdefault("error", None)

            if stale and record["status"] == "available":
                record["status"] = "stale"

            result[name] = record

        return result

    async def stop_process(self, process):
        if process.returncode is not None:
            return

        try:
            process.terminate()
        except ProcessLookupError:
            return

        try:
            await asyncio.wait_for(
                process.wait(), timeout=20
            )
        except asyncio.TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass

            await process.wait()

    async def collector(self, name, spec):
        release, script, arguments, streaming = spec
        directory = COLLECTORS_DIR / release
        env = None
        if name == "smc":
            # other Mac models: sensors found on this Mac instead of the bundled list
            from app.services import sensors_detect
            try:
                found = await asyncio.to_thread(sensors_detect.config_path)
            except Exception:  # noqa: BLE001
                found = None
            if found:
                env = {**os.environ, "LOCAL_AI_SMC_CONFIG": str(found)}

        while True:
            process = None

            try:
                process = await asyncio.create_subprocess_exec(
                    PYTHON,
                    "-B",
                    "-u",
                    str(directory / script),
                    *arguments,
                    cwd=str(directory),
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    limit=2 * 1024 * 1024,
                )

                self.processes[name] = process

                if streaming:
                    while True:
                        raw = await asyncio.wait_for(
                            process.stdout.readline(),
                            timeout=30
                        )

                        if not raw:
                            raise RuntimeError(
                                "Collector stream closed"
                            )

                        self.publish(name, safe_json(raw))

                else:
                    raw, _ = await asyncio.wait_for(
                        process.communicate(),
                        timeout=10
                    )

                    data = safe_json(raw)

                    if process.returncode != 0:
                        raise RuntimeError(
                            f"Collector exit {process.returncode}"
                        )

                    self.publish(name, data)

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                self.failure(
                    name,
                    "No power readings yet. They need a one-time setup, see Mac > Hardware"
                    if name == "powermetrics" and not self.has_data(name)
                    else f"{type(exc).__name__}: {exc}"
                )

            finally:
                if process is not None:
                    await self.stop_process(process)

                self.processes.pop(name, None)

            await asyncio.sleep(3 if streaming else 2)

    async def splash(self):
        async with httpx.AsyncClient(
            base_url=SPLASH_URL,
            timeout=5,
            trust_env=False,
            follow_redirects=False,
        ) as client:

            while True:
                try:
                    headers = splash_headers()

                    health, models, metrics = await asyncio.gather(
                        client.get("/health", headers=headers),
                        client.get("/v1/models", headers=headers),
                        client.get("/metrics", headers=headers),
                    )

                    for response in (health, models, metrics):
                        response.raise_for_status()

                    self.publish("splash", {
                        "health": health.json(),
                        "models": models.json(),
                        "metrics": parse_metrics(metrics.text),
                    })

                except asyncio.CancelledError:
                    raise

                except Exception as exc:
                    self.failure(
                        "splash",
                        "Splash is not running" if isinstance(exc, httpx.ConnectError) else type(exc).__name__
                    )

                await asyncio.sleep(5)

    async def start(self):
        for name, spec in SOURCES.items():
            self.tasks.append(
                asyncio.create_task(
                    self.collector(name, spec),
                    name=f"collector-{name}",
                )
            )

        self.tasks.append(
            asyncio.create_task(
                self.splash(),
                name="collector-splash",
            )
        )

    async def stop(self):
        for task in self.tasks:
            task.cancel()

        await asyncio.gather(
            *self.tasks,
            return_exceptions=True
        )

        self.tasks.clear()
