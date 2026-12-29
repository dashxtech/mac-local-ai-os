"""Temperature and fan sensors for any Mac.

The bundled smc/stable-v2/sensors.json was tuned on one Mac model. On other
models the SMC keys differ, so on first start the app asks the SMC which
temperature keys exist (smc-reader temperatures / fans) and writes a sensors
file for this model in data/sensors/<model>.json. Groups keep the same ids
(cpu_temperature, gpu_temperature, fan_0 ...) so every page works unchanged.
"""
import json
import re
import subprocess

from app.core.config import COLLECTORS_DIR, DATA_DIR

SMC_DIR = COLLECTORS_DIR / "smc" / "stable-v2"
BUNDLED = SMC_DIR / "sensors.json"
OUT_DIR = DATA_DIR / "sensors"

# (group id, label, SMC key prefixes) - Apple silicon first, Intel Macs after
GROUPS = [
    ("cpu_temperature", "CPU Temperature", ("Tp", "Te", "TC")),
    ("gpu_temperature", "GPU Temperature", ("Tg", "TG")),
    ("memory_temperature", "Memory Temperature", ("Tm",)),
    ("soc_temperature", "SoC Temperature", ("Ts",)),
    ("storage_temperature", "Storage Temperature", ("TH",)),
    ("battery_temperature", "Battery Temperature", ("TB",)),
]
MAX_KEYS = 8


def hardware_model():
    try:
        return subprocess.run(["/usr/sbin/sysctl", "-n", "hw.model"], capture_output=True,
                              text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _readings(mode):
    out = subprocess.run([str(SMC_DIR / "smc-reader"), mode], capture_output=True, text=True,
                         timeout=30, check=True).stdout
    return json.loads(out).get("readings") or []


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def build_config(model, temps, fans):
    """sensors.json for this Mac from what the SMC reports."""
    groups = []
    for gid, label, prefixes in GROUPS:
        keys = sorted(r["key"] for r in temps
                      if r.get("key", "")[:2] in prefixes and _num(r.get("value")) and 5 < r["value"] <= 110)
        if keys:
            groups.append({"id": gid, "label": label, "keys": keys[:MAX_KEYS], "unit": "celsius",
                           "aggregation": "max", "confidence": "auto-detected"})
    for r in fans:
        m = re.fullmatch(r"F(\d)Ac", r.get("key", ""))
        if m and _num(r.get("value")):
            groups.append({"id": f"fan_{m.group(1)}", "label": f"Fan {m.group(1)}", "keys": [r["key"]],
                           "unit": "rpm", "aggregation": "single", "confidence": "auto-detected"})
    return {"schema_version": 1, "source": "AppleSMC", "hardware_model": model,
            "poll_interval_seconds": 2, "timeout_seconds": 3, "groups": groups, "generated": True}


def config_path():
    """Path of the sensors file for this Mac, or None to use the bundled one."""
    model = hardware_model()
    try:
        bundled = json.loads(BUNDLED.read_text()).get("hardware_model")
    except (OSError, ValueError):
        bundled = None
    if not model or model == bundled:
        return None
    path = OUT_DIR / (re.sub(r"[^A-Za-z0-9,_-]", "_", model) + ".json")
    if path.is_file():
        return path
    try:
        cfg = build_config(model, _readings("temperatures"), _readings("fans"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if not cfg["groups"]:
        return None
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=1))
    return path
