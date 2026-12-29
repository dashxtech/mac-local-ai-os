import os
import signal
import subprocess
import sys

from supervisor_config import (
    COMMAND,
    STREAM_FILE,
    SOURCE_SHUTDOWN_TIMEOUT,
    STREAM_SHUTDOWN_TIMEOUT,
    STREAM_TERMINATE_TIMEOUT
)


class CollectorProcesses:

    def __init__(self, log):
        self.log = log
        self.source = None
        self.stream = None

    def start(self):
        if self.source is not None or self.stream is not None:
            raise RuntimeError("Collector processes already initialized")

        if os.geteuid() == 0:
            raise RuntimeError("Refusing to run collector as root")

        try:
            self.source = subprocess.Popen(
                COMMAND,
                stdout=subprocess.PIPE,
                start_new_session=True
            )

            self.log(
                f"PowerMetrics launcher PID={self.source.pid}"
            )

            self.stream = subprocess.Popen(
                [sys.executable, "-u", str(STREAM_FILE)],
                stdin=self.source.stdout,
                stdout=subprocess.PIPE,
                bufsize=0,
                start_new_session=True
            )

            self.source.stdout.close()

            self.log(f"Stream PID={self.stream.pid}")

        except BaseException:
            self.stop()
            raise

    @property
    def stdout(self):
        if self.stream is None:
            raise RuntimeError("Stream not initialized")

        return self.stream.stdout

    def failure_reason(self):
        if self.source is None or self.stream is None:
            return "Collector not initialized"

        source_code = self.source.poll()

        if source_code is not None:
            return f"Unexpected PowerMetrics exit: {source_code}"

        stream_code = self.stream.poll()

        if stream_code is not None:
            return f"Unexpected stream exit: {stream_code}"

        return None

    def _stop_source(self):
        if self.source is None:
            return True

        if self.source.poll() is not None:
            return True

        self.log("Stopping PowerMetrics")

        try:
            self.source.terminate()
            self.source.wait(
                timeout=SOURCE_SHUTDOWN_TIMEOUT
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f"PowerMetrics shutdown pending: {exc}")

        return self.source.poll() is not None

    def _stop_stream(self, force=False):
        if self.stream is None:
            return True

        if self.stream.poll() is not None:
            return True

        if not force:
            try:
                self.stream.wait(
                    timeout=STREAM_SHUTDOWN_TIMEOUT
                )
                return True
            except subprocess.TimeoutExpired:
                pass

        self.log("Terminating stream")

        try:
            self.stream.terminate()

            if self.stream.poll() is None:
                self.stream.send_signal(signal.SIGCONT)

            self.stream.wait(
                timeout=STREAM_TERMINATE_TIMEOUT
            )

        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f"Stream termination pending: {exc}")

        if self.stream.poll() is None:
            self.log("Force-stopping stream")

            try:
                self.stream.kill()
                self.stream.wait(
                    timeout=STREAM_TERMINATE_TIMEOUT
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                self.log(f"Stream shutdown failed: {exc}")

        return self.stream.poll() is not None

    def stop(self):
        if self.stream is not None:
            if self.stream.stdout is not None:
                self.stream.stdout.close()

        if self.source is not None:
            if self.source.stdout is not None:
                self.source.stdout.close()

        source_stopped = self._stop_source()

        if not source_stopped:
            self.log(
                "PowerMetrics shutdown delayed; "
                "releasing downstream stream"
            )

        self._stop_stream(force=not source_stopped)

        if not source_stopped:
            self.log(
                "Rechecking PowerMetrics after stream cleanup"
            )
            self._stop_source()

        if self.source is not None:
            if self.source.poll() is not None:
                self.source = None

        if self.stream is not None:
            if self.stream.poll() is not None:
                self.stream = None

        success = (
            self.source is None
            and self.stream is None
        )

        if success:
            self.log("Collector process cleanup complete")
        else:
            self.log("Collector process cleanup incomplete")

        return success
