from pathlib import Path

BASE = Path(__file__).resolve().parent

SCHEMA_VERSION = 1

SAMPLE_INTERVAL_MS = 2000
STARTUP_TIMEOUT = 15.0
TELEMETRY_TIMEOUT = 15.0

BACKOFF_INITIAL = 1.0
BACKOFF_MAX = 30.0
BACKOFF_RESET_AFTER = 60.0

SOURCE_SHUTDOWN_TIMEOUT = 10.0
STREAM_SHUTDOWN_TIMEOUT = 5.0
STREAM_TERMINATE_TIMEOUT = 3.0

POLL_INTERVAL = 0.2
MAX_JSON_LINE_BYTES = 2 * 1024 * 1024

LOCK_FILE = BASE / ".supervisor.lock"
STREAM_FILE = BASE / "stream.py"

COMMAND = (
    "/usr/bin/sudo",
    "-n",
    "/usr/bin/powermetrics",
    "--samplers",
    "cpu_power,gpu_power,ane_power,thermal",
    "--format", "plist",
    "-i", str(SAMPLE_INTERVAL_MS),
    "-n", "-1",
    "-b", "0"
)
