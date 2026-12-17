"""Skips a scan when another run finished less than MIN_RUN_GAP seconds ago.

A second trigger for the same 15-minute slot (external scheduler plus the schedule, or a
manual dispatch) would otherwise scan again and try to open the same trade twice. The
workflow queues runs, so the duplicate starts right after the first one saved its state
and sees its recent run_done time.
"""
import json
import os
import time

MIN_RUN_GAP = int(os.environ.get("MIN_RUN_GAP", "300"))  # seconds


def too_soon(paths):
    last = 0
    for p in paths:
        try:
            with open(p) as f:
                d = json.load(f)
        except Exception:          # noqa: BLE001  (missing file: nothing to compare)
            continue
        last = max(last, int(d.get("run_done") or 0), int(d.get("last_run") or 0))
    return last > 0 and (time.time() * 1000 - last) < MIN_RUN_GAP * 1000
