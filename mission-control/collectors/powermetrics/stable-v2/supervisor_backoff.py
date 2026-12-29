import math

from supervisor_config import (
    BACKOFF_INITIAL,
    BACKOFF_MAX,
    BACKOFF_RESET_AFTER
)


class RestartBackoff:

    def __init__(self):
        self.current_delay = BACKOFF_INITIAL
        self.consecutive_failures = 0
        self.total_failures = 0
        self.total_resets = 0

    def next_delay(self):
        delay = self.current_delay

        self.consecutive_failures += 1
        self.total_failures += 1

        self.current_delay = min(
            self.current_delay * 2,
            BACKOFF_MAX
        )

        return delay

    def mark_stable(self, healthy_seconds):
        if (
            isinstance(healthy_seconds, bool)
            or not isinstance(healthy_seconds, (int, float))
            or not math.isfinite(healthy_seconds)
            or healthy_seconds < 0
        ):
            raise ValueError("Invalid healthy duration")

        if healthy_seconds < BACKOFF_RESET_AFTER:
            return False

        if self.consecutive_failures == 0:
            return False

        self.current_delay = BACKOFF_INITIAL
        self.consecutive_failures = 0
        self.total_resets += 1

        return True

    def statistics(self):
        return {
            "consecutive_failures": self.consecutive_failures,
            "total_failures": self.total_failures,
            "total_resets": self.total_resets,
            "next_delay_seconds": self.current_delay,
            "maximum_delay_seconds": BACKOFF_MAX,
            "reset_after_seconds": BACKOFF_RESET_AFTER
        }
