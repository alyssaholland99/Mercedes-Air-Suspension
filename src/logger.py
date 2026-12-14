import logging
import sys


def configure_logging():
    """Configures timestamped stdout logging and quiets noisy Werkzeug polling logs."""
    root = logging.getLogger()
    if root.handlers:
        return

    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter(
        fmt="%(asctime)s.%(msecs)03d [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    handler.setFormatter(formatter)

    root.setLevel(logging.INFO)
    root.addHandler(handler)

    # Suppress repetitive 200 OK logs from /api/sensors polling
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def get_logger(name):
    """Returns a configured logger instance."""
    configure_logging()
    return logging.getLogger(name)
