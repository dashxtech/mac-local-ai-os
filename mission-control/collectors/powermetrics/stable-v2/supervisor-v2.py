#!/usr/bin/env python3

import json
import os
import signal
import sys
import time
import threading
from datetime import datetime, timezone

from supervisor_config import LOCK_FILE, POLL_INTERVAL
from supervisor_lock import InstanceLock, AlreadyRunningError
from supervisor_process import CollectorProcesses
from supervisor_telemetry import TelemetryWatchdog
from supervisor_backoff import RestartBackoff
from supervisor_output import TelemetryOutput, OutputError

STOP = threading.Event()


def log(message, level="INFO"):
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "component": "powermetrics-supervisor",
        "level": level,
        "message": message
    }

    print(
        json.dumps(record, separators=(",", ":")),
        file=sys.stderr,
        flush=True
    )


def request_stop(signum, frame):
    STOP.set()


def run(output):
    backoff = RestartBackoff()
    generation = 0

    while not STOP.is_set():
        generation += 1
        manager = CollectorProcesses(log)
        watchdog = TelemetryWatchdog()

        healthy_since = None
        failure = None
        stopped = False
        consumer_failed = False

        log(f"Starting collector generation={generation}")

        try:
            manager.start()

            while not STOP.is_set():
                failure = manager.failure_reason()

                if failure is not None:
                    break

                failure = watchdog.failure_reason()

                if failure is not None:
                    break

                invalid_before = watchdog.invalid_samples

                records = watchdog.read(
                    manager.stdout,
                    timeout=POLL_INTERVAL
                )

                if watchdog.invalid_samples > invalid_before:
                    healthy_since = None

                    log(
                        "Invalid telemetry rejected",
                        "WARNING"
                    )

                for record in records:
                    if STOP.is_set():
                        break

                    now = time.monotonic()

                    if healthy_since is None:
                        healthy_since = now

                    record["collector_generation"] = generation

                    if not output.write(record):
                        break

                    if backoff.mark_stable(now - healthy_since):
                        log("Stable telemetry: backoff reset")

        except OutputError as exc:
            consumer_failed = True
            STOP.set()
            log(f"Telemetry output failure: {exc}", "ERROR")

        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"

        finally:
            stopped = manager.stop()

            log(
                "Generation statistics: "
                + json.dumps(watchdog.statistics())
            )

        if not stopped:
            log(
                "Process cleanup failed; restart refused",
                "ERROR"
            )
            return 1

        if consumer_failed:
            return 1

        if STOP.is_set():
            break

        delay = backoff.next_delay()

        log(
            f"Collector failure: {failure}; "
            f"restart in {delay:.1f}s",
            "WARNING"
        )

        STOP.wait(delay)

    log("Final backoff statistics: " + json.dumps(
        backoff.statistics()
    ))

    return 0


def main():
    if os.geteuid() == 0:
        log("Refusing to run as root", "ERROR")
        return 1

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    try:
        with InstanceLock(LOCK_FILE):
            log(f"Supervisor V2 started UID={os.getuid()}")

            with TelemetryOutput(sys.stdout.fileno(), STOP) as output:
                try:
                    result = run(output)
                finally:
                    log(
                        "Output statistics: "
                        + json.dumps(output.statistics())
                    )

            log(f"Supervisor V2 stopped exit={result}")

            return result

    except AlreadyRunningError as exc:
        log(str(exc), "ERROR")
        return 2

    except Exception as exc:
        log(f"Fatal supervisor error: {exc}", "ERROR")
        return 1


if __name__ == "__main__":
    sys.exit(main())
