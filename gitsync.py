"""Tiny git helpers for GitHub Actions: publish the manager's state file and read the
scanners' state files from the remote without touching the working tree."""
import logging
import os
import subprocess
import threading
import time

log = logging.getLogger("gitsync")

_GIT_ID = ["-c", "user.name=stop-manager", "-c", "user.email=stop-manager@users.noreply.github.com"]


def _git(*args, timeout=60, check=False):
    return subprocess.run(["git", *_GIT_ID, *args], capture_output=True, text=True,
                          timeout=timeout, check=check)


def enabled():
    return os.environ.get("GIT_SYNC", "0") == "1"


def branch():
    b = os.environ.get("GITHUB_REF_NAME")
    if b:
        return b
    try:
        return _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() or "main"
    except Exception:                         # noqa: BLE001
        return "main"


def read_remote(paths):
    """{path: text or None} as committed on origin/<branch> (None if unavailable)."""
    out = {p: None for p in paths}
    try:
        b = branch()
        f = _git("fetch", "-q", "origin", b, timeout=60)
        if f.returncode != 0:
            log.warning("git fetch failed: %s", f.stderr.strip()[:200])
            return out
        for p in paths:
            r = _git("show", f"origin/{b}:{p}")
            if r.returncode == 0:
                out[p] = r.stdout
    except Exception as e:                    # noqa: BLE001
        log.warning("reading remote state failed: %s", e)
    return out


def push(paths, message, attempts=4):
    """Commit `paths` and push, rebasing over concurrent scanner pushes. True on success."""
    for i in range(attempts):
        try:
            _git("add", "--", *paths)
            if _git("diff", "--cached", "--quiet").returncode == 0:
                return True                    # nothing new
            c = _git("commit", "-q", "-m", message)
            if c.returncode != 0:
                log.warning("git commit failed: %s", c.stderr.strip()[:200])
                return False
            if _git("push", "-q").returncode == 0:
                return True
            _git("pull", "-q", "--rebase", "--autostash")
            if _git("push", "-q").returncode == 0:
                return True
        except Exception as e:                # noqa: BLE001
            log.warning("git push attempt %d failed: %s", i + 1, e)
        time.sleep(1 + 2 * i)
    log.error("could not push %s after %d attempts", paths, attempts)
    return False


class Pusher:
    """Throttled background pushes so a slow git never delays a manager cycle."""

    def __init__(self, paths, message="manager state [skip ci]", min_interval=60,
                 enabled_fn=enabled, push_fn=push):
        self.paths, self.message = list(paths), message
        self.min_interval = min_interval
        self._enabled, self._push = enabled_fn, push_fn
        self._dirty = False
        self._last = 0.0
        self._t = None
        self._lock = threading.Lock()

    def mark_dirty(self):
        self._dirty = True

    def maybe_push(self, force=False):
        if not self._enabled() or not self._dirty:
            return
        with self._lock:
            if self._t and self._t.is_alive():
                return
            if not force and time.time() - self._last < self.min_interval:
                return
            self._dirty = False
            self._last = time.time()
            self._t = threading.Thread(target=self._run, daemon=True)
            self._t.start()

    def _run(self):
        if not self._push(self.paths, self.message):
            self._dirty = True                # retry on a later cycle

    def flush(self):
        """Final synchronous push at shutdown."""
        if self._t and self._t.is_alive():
            self._t.join(60)
        if self._enabled() and self._dirty:
            self._dirty = False
            self._push(self.paths, self.message)
