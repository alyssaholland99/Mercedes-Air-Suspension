import threading
import time
from collections import deque
import config

safety_lock = threading.RLock()
usage_history = deque()  # Stores (start_time, end_time) tuples
active_start_time = None


def get_recent_run_time():
    """Calculates total active relay seconds within the rolling window."""
    with safety_lock:
        now = time.time()
        cutoff = now - config.WINDOW_SIZE
        total_seconds = 0.0

        while usage_history and usage_history[0][1] < cutoff:
            usage_history.popleft()

        for start, end in usage_history:
            effective_start = max(start, cutoff)
            total_seconds += (end - effective_start)

        if active_start_time is not None:
            effective_start = max(active_start_time, cutoff)
            total_seconds += (now - effective_start)

        return total_seconds


def can_activate():
    """Returns True if unused runtime remains within the rolling window."""
    return get_recent_run_time() < config.MAX_RUN_TIME


def record_start():
    """Marks the start of an active relay period without resetting an ongoing session."""
    global active_start_time
    with safety_lock:
        if active_start_time is None:
            active_start_time = time.time()


def record_stop():
    """Logs active duration upon relay de-activation."""
    global active_start_time
    with safety_lock:
        if active_start_time is not None:
            usage_history.append((active_start_time, time.time()))
            active_start_time = None