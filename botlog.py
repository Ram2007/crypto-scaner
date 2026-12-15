"""One-line logging setup shared by every module (stdout, UTC timestamps)."""
import logging
import os
import sys
import time

_DONE = False


def setup(level=None):
    global _DONE
    if _DONE:
        return
    _DONE = True
    lvl = (level or os.environ.get("LOG_LEVEL", "INFO")).upper()
    h = logging.StreamHandler(sys.stdout)
    fmt = logging.Formatter("%(asctime)sZ %(levelname)-7s %(name)s: %(message)s",
                            "%H:%M:%S")
    fmt.converter = time.gmtime
    h.setFormatter(fmt)
    root = logging.getLogger()
    # do not stack handlers if pytest / another caller already configured logging
    if not any(getattr(x, "_cs", False) for x in root.handlers):
        h._cs = True
        root.addHandler(h)
    root.setLevel(getattr(logging, lvl, logging.INFO))


def kv(**kw):
    """key=value pairs for greppable log lines."""
    return " ".join(f"{k}={v}" for k, v in kw.items())
