"""Stops the same Telegram text being sent twice within a short window.

The two scanners and the stop manager run in one workflow job and share this file, so a
message sent by one of them is recognised by the others. Runs in separate jobs do not
share it. If the file cannot be read or written, the message is sent (never lost).
"""
import hashlib
import json
import os
import tempfile
import time

PATH = os.environ.get("TG_DEDUPE_FILE") or os.path.join(tempfile.gettempdir(), "tg_sent_recent.json")
WINDOW = 600  # seconds


def duplicate(text):
    key = hashlib.sha256(str(text).encode("utf-8")).hexdigest()
    now = time.time()
    try:
        with open(PATH) as f:
            seen = json.load(f)
    except Exception:          # noqa: BLE001  (missing or unreadable file = nothing seen yet)
        seen = {}
    seen = {k: v for k, v in seen.items() if now - v < WINDOW}
    dup = key in seen
    if not dup:
        seen[key] = now
    try:
        with open(PATH, "w") as f:
            json.dump(seen, f)
    except Exception:          # noqa: BLE001
        pass
    return dup
