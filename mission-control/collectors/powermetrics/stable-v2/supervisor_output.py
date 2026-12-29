import json
import os
import select
import time

from supervisor_config import (
    MAX_JSON_LINE_BYTES,
    POLL_INTERVAL
)

OUTPUT_TIMEOUT = 5.0


class OutputError(RuntimeError):
    pass


class OutputTimeout(OutputError):
    pass


class OutputClosed(OutputError):
    pass


class TelemetryOutput:

    def __init__(self, fd, stop_event):
        self.fd = fd
        self.stop_event = stop_event
        self.original_blocking = None
        self.records_written = 0
        self.bytes_written = 0

    def __enter__(self):
        self.original_blocking = os.get_blocking(self.fd)
        os.set_blocking(self.fd, False)
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.original_blocking is not None:
            os.set_blocking(
                self.fd,
                self.original_blocking
            )
        return False

    def write(self, record):
        if self.stop_event.is_set():
            return False

        payload = json.dumps(
            record,
            separators=(",", ":"),
            allow_nan=False
        ).encode("utf-8")

        if len(payload) > MAX_JSON_LINE_BYTES:
            raise OutputError("Output record limit exceeded")

        payload += b"\n"

        view = memoryview(payload)
        offset = 0
        deadline = time.monotonic() + OUTPUT_TIMEOUT

        while offset < len(payload):
            if self.stop_event.is_set():
                return False

            remaining = deadline - time.monotonic()

            if remaining <= 0:
                raise OutputTimeout(
                    "Telemetry consumer blocked for 5 seconds"
                )

            try:
                _, writable, _ = select.select(
                    [],
                    [self.fd],
                    [],
                    min(POLL_INTERVAL, remaining)
                )

                if not writable:
                    continue

                written = os.write(
                    self.fd,
                    view[offset:]
                )

                if written <= 0:
                    raise OutputClosed(
                        "Telemetry output closed"
                    )

                offset += written
                self.bytes_written += written

            except BlockingIOError:
                continue

            except InterruptedError:
                continue

            except BrokenPipeError as exc:
                raise OutputClosed(
                    "Telemetry consumer disconnected"
                ) from exc

            except OSError as exc:
                raise OutputError(
                    f"Telemetry output failed: {exc}"
                ) from exc

        self.records_written += 1

        return True

    def statistics(self):
        return {
            "records_written": self.records_written,
            "bytes_written": self.bytes_written,
            "output_timeout_seconds": OUTPUT_TIMEOUT
        }
