#!/usr/bin/env python3

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent

COMMAND = [
    "/usr/bin/sudo",
    "-n",
    "/usr/bin/powermetrics",
    "--samplers",
    "cpu_power,gpu_power,ane_power,thermal",
    "--format", "plist",
    "-i", "2000",
    "-n", "-1",
    "-b", "0"
]

source = None
normalizer = None
stopping = False


def log(message):
    print(
        "[PowerMetrics Supervisor] " + message,
        file=sys.stderr,
        flush=True
    )


def request_stop(signum, frame):
    global stopping
    stopping = True


def shutdown():
    success = True

    if source is not None and source.poll() is None:
        log("Stopping PowerMetrics")

        try:
            source.terminate()
            source.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log("PowerMetrics shutdown failed: " + str(exc))
            success = False

    if normalizer is not None:
        try:
            normalizer.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log("Stopping normalizer")
            normalizer.terminate()

            try:
                normalizer.wait(timeout=3)
            except subprocess.TimeoutExpired:
                normalizer.kill()
                normalizer.wait(timeout=3)

    return success


def main():
    global source, normalizer

    if os.geteuid() == 0:
        log("Refusing to run supervisor as root")
        return 1

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    log(f"Starting supervisor UID={os.getuid()}")

    result = 0

    try:
        source = subprocess.Popen(
            COMMAND,
            stdout=subprocess.PIPE,
            start_new_session=True
        )

        log(f"PowerMetrics launcher PID={source.pid}")

        normalizer = subprocess.Popen(
            [sys.executable, "-u", str(BASE / "stream.py")],
            stdin=source.stdout,
            start_new_session=True
        )

        source.stdout.close()

        log(f"Normalizer PID={normalizer.pid}")
        log("Collector running")

        while not stopping:
            if source.poll() is not None:
                log(
                    "Unexpected PowerMetrics exit: "
                    + str(source.returncode)
                )
                result = 1
                break

            if normalizer.poll() is not None:
                log(
                    "Unexpected normalizer exit: "
                    + str(normalizer.returncode)
                )
                result = 1
                break

            time.sleep(0.2)

    except Exception as exc:
        log(f"Supervisor error: {exc}")
        result = 1

    finally:
        if not shutdown():
            result = 1

        log(f"Supervisor stopped, exit={result}")

    return result


if __name__ == "__main__":
    sys.exit(main())
