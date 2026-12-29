import json
import os
import select
import time

from supervisor_config import (
    SCHEMA_VERSION,
    STARTUP_TIMEOUT,
    TELEMETRY_TIMEOUT,
    MAX_JSON_LINE_BYTES
)


class TelemetryError(RuntimeError):
    pass


class TelemetryWatchdog:

    def __init__(self):
        self.started_at = time.monotonic()
        self.last_valid_at = None
        self.last_sequence = None
        self.valid_samples = 0
        self.invalid_samples = 0
        self.buffer = bytearray()

    def validate(self, data):
        if not isinstance(data, dict):
            return False

        if type(data.get("schema_version")) is not int:
            return False

        if data["schema_version"] != SCHEMA_VERSION:
            return False

        if data.get("collector") != "powermetrics":
            return False

        if data.get("status") != "ok":
            return False

        if data.get("complete") is not True:
            return False

        sequence = data.get("sequence")

        if type(sequence) is not int or sequence < 1:
            return False

        if self.last_sequence is not None:
            if sequence <= self.last_sequence:
                return False

        for field in ("cpu", "gpu", "power", "energy"):
            if not isinstance(data.get(field), dict):
                return False

        return True

    def feed(self, chunk):
        self.buffer.extend(chunk)
        records = []

        while True:
            position = self.buffer.find(b"\n")

            if position < 0:
                if len(self.buffer) > MAX_JSON_LINE_BYTES:
                    raise TelemetryError("JSON buffer limit exceeded")
                break

            if position > MAX_JSON_LINE_BYTES:
                raise TelemetryError("JSON line limit exceeded")

            line = bytes(self.buffer[:position])
            del self.buffer[:position + 1]

            if not line.strip():
                continue

            try:
                data = json.loads(line)
            except (ValueError, UnicodeError):
                self.invalid_samples += 1
                continue

            if not self.validate(data):
                self.invalid_samples += 1
                continue

            self.last_sequence = data["sequence"]
            self.last_valid_at = time.monotonic()
            self.valid_samples += 1

            records.append(data)

        return records

    def read(self, pipe, timeout=0.2):
        ready, _, _ = select.select(
            [pipe], [], [], timeout
        )

        if not ready:
            return []

        chunk = os.read(pipe.fileno(), 65536)

        if not chunk:
            raise TelemetryError("Telemetry stream EOF")

        return self.feed(chunk)

    def failure_reason(self):
        now = time.monotonic()

        if self.last_valid_at is None:
            elapsed = now - self.started_at

            if elapsed >= STARTUP_TIMEOUT:
                return (
                    f"Startup telemetry timeout: "
                    f"{elapsed:.1f}s"
                )

        else:
            elapsed = now - self.last_valid_at

            if elapsed >= TELEMETRY_TIMEOUT:
                return (
                    f"Telemetry watchdog timeout: "
                    f"{elapsed:.1f}s"
                )

        return None

    def statistics(self):
        now = time.monotonic()

        return {
            "valid_samples": self.valid_samples,
            "invalid_samples": self.invalid_samples,
            "last_sequence": self.last_sequence,
            "uptime_seconds": round(
                now - self.started_at, 3
            ),
            "last_valid_age_seconds": (
                round(now - self.last_valid_at, 3)
                if self.last_valid_at is not None
                else None
            ),
            "buffer_bytes": len(self.buffer)
        }
