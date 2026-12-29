"""Backend lifecycle hooks set by app.serve (restart in place, e.g. after a restore)."""
RESTART = None  # callable set by app.serve
STOP = None     # callable set by app.serve: clean stop (hand over to the background service)
# True once Ctrl+C was pressed: live streams (SSE, WebSocket) end themselves.
STOPPING = False


def can_restart():
    return RESTART is not None


def request_restart():
    if RESTART is None:
        return False
    RESTART()
    return True


def can_stop():
    return STOP is not None


def request_stop():
    if STOP is None:
        return False
    STOP()
    return True
