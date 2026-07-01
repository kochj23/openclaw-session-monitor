"""Filesystem watcher for OpenClaw session files.

Replaces blind polling with watchdog-based change detection so session
files are only re-parsed when they actually change on disk. If watchdog
is unavailable at runtime, callers can detect this via
``SessionWatcher.available`` / ``WATCHDOG_AVAILABLE`` and fall back to
polling.
"""

import logging
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    WATCHDOG_AVAILABLE = True
except ImportError:  # pragma: no cover - only hit when watchdog is missing
    Observer = None
    FileSystemEventHandler = object
    WATCHDOG_AVAILABLE = False


def is_session_path(path: str) -> bool:
    """Return True if a filesystem path is a session file worth reacting to.

    Matches OpenClaw session transcripts (``*.jsonl``) and the session
    registry (``sessions.json``). Everything else -- directories, editor
    swap files, unrelated writes -- is ignored so the monitor does not
    re-parse files it does not own.

    Args:
        path: Filesystem path reported by a watchdog event.

    Returns:
        True if the path should trigger a session refresh.
    """
    if not path:
        return False
    name = Path(path).name
    return name.endswith(".jsonl") or name == "sessions.json"


class _SessionEventHandler(FileSystemEventHandler):
    """Invoke a callback when a relevant session file changes."""

    def __init__(self, on_change: Callable[[str], None]):
        self._on_change = on_change

    def _handle(self, path: str, is_directory: bool):
        if is_directory:
            return
        if is_session_path(path):
            self._on_change(path)

    def on_modified(self, event):
        self._handle(getattr(event, "src_path", ""), getattr(event, "is_directory", False))

    def on_created(self, event):
        self._handle(getattr(event, "src_path", ""), getattr(event, "is_directory", False))

    def on_moved(self, event):
        # A rename lands as the destination path; treat it as a change.
        self._handle(getattr(event, "dest_path", ""), getattr(event, "is_directory", False))


class SessionWatcher:
    """Watch a directory tree for session-file changes via watchdog.

    The ``on_change`` callback is invoked (from a watchdog thread) with the
    changed path each time a ``*.jsonl`` or ``sessions.json`` file is
    created, modified, or moved anywhere under ``watch_dir``.
    """

    def __init__(self, watch_dir, on_change: Callable[[str], None]):
        self.watch_dir = Path(watch_dir)
        self._on_change = on_change
        self._observer = Observer() if WATCHDOG_AVAILABLE else None

    @property
    def available(self) -> bool:
        """True when watchdog is importable and a watcher can run."""
        return self._observer is not None

    def start(self) -> bool:
        """Start watching. Returns False if watchdog is unavailable."""
        if not self.available:
            logger.warning("watchdog unavailable; cannot start filesystem watcher")
            return False
        handler = _SessionEventHandler(self._on_change)
        self._observer.schedule(handler, str(self.watch_dir), recursive=True)
        self._observer.start()
        logger.info("Watching %s for session changes", self.watch_dir)
        return True

    def stop(self):
        """Stop watching and join the observer thread."""
        if self._observer is None:
            return
        self._observer.stop()
        self._observer.join(timeout=5)
