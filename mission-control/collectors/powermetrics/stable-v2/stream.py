#!/usr/bin/env python3

import json
import os
import sys
import time
from datetime import datetime, timezone

from normalize import normalize_frame


SCHEMA_VERSION = 1
CHUNK_SIZE = 16384
MAX_FRAME_SIZE = 2 * 1024 * 1024


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def emit(data):
    print(
        json.dumps(
            data,
            allow_nan=False,
            separators=(",", ":")
        ),
        flush=True
    )


def emit_error(sequence, message):
    emit({
        "schema_version": SCHEMA_VERSION,
        "collector": "powermetrics",
        "timestamp": utc_now(),
        "sequence": sequence,
        "status": "error",
        "complete": False,
        "error": message
    })


def iter_frames(fd):
    buffer = bytearray()
    discarding = False
    marker = b"</plist>"

    while True:
        chunk = os.read(fd, CHUNK_SIZE)

        if not chunk:
            if discarding:
                yield None
            elif buffer.strip():
                yield bytes(buffer)
            return

        buffer.extend(chunk)

        while buffer:
            nul = buffer.find(bytes([0]))

            if discarding:
                if nul < 0:
                    buffer.clear()
                    break

                del buffer[:nul + 1]
                discarding = False
                yield None
                continue

            xml_end = buffer.find(marker)

            if xml_end >= 0:
                xml_end += len(marker)

            if nul >= 0 and (
                xml_end < 0 or nul < xml_end
            ):
                frame = bytes(buffer[:nul])
                del buffer[:nul + 1]

            elif xml_end >= 0:
                frame = bytes(buffer[:xml_end])
                del buffer[:xml_end]

            else:
                if len(buffer) > MAX_FRAME_SIZE:
                    buffer.clear()
                    discarding = True
                break

            if len(frame) > MAX_FRAME_SIZE:
                yield None
            elif frame.strip():
                yield frame


def run():
    sequence = 0
    successful = 0
    failed = 0

    for frame in iter_frames(sys.stdin.fileno()):
        sequence += 1

        if frame is None:
            failed += 1
            emit_error(
                sequence,
                "PLIST frame exceeds maximum allowed size"
            )
            continue

        started = time.perf_counter()

        try:
            data = normalize_frame(frame.strip())

            data["sequence"] = sequence
            data["received_at"] = utc_now()
            data["frame_bytes"] = len(frame)

            data["processing_ms"] = round(
                (time.perf_counter() - started) * 1000,
                3
            )

            emit(data)
            successful += 1

        except BrokenPipeError:
            raise

        except Exception as exc:
            failed += 1
            emit_error(
                sequence,
                f"{type(exc).__name__}: {exc}"
            )

    print(
        f"PowerMetrics stream ended: "
        f"samples={sequence} "
        f"successful={successful} "
        f"failed={failed}",
        file=sys.stderr,
        flush=True
    )

    if sequence == 0:
        return 1

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(run())

    except KeyboardInterrupt:
        sys.exit(130)

    except BrokenPipeError:
        sys.exit(1)
