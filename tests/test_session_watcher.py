"""Tests for the filesystem watcher (src/session_watcher.py).

Organized by the project's seven required test categories:
Security, Performance, Retry, Unit, Integration, Functional, Frame.
"""

import threading
import time

import pytest

import src.session_watcher as sw
from src.session_watcher import (
    WATCHDOG_AVAILABLE,
    SessionWatcher,
    _SessionEventHandler,
    is_session_path,
)


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------
class _FakeEvent:
    """Minimal stand-in for a watchdog filesystem event."""

    def __init__(self, src_path="", is_directory=False, dest_path=""):
        self.src_path = src_path
        self.is_directory = is_directory
        self.dest_path = dest_path


def _collector():
    """Return (callback, list) where callback appends its path arg to list."""
    seen = []
    return (lambda path: seen.append(path)), seen


# ---------------------------------------------------------------------------
# Unit
# ---------------------------------------------------------------------------
def test_unit_is_session_path_matches_jsonl_and_registry():
    """is_session_path accepts .jsonl transcripts and sessions.json."""
    assert is_session_path("/state/agents/main/sessions/abc.jsonl") is True
    assert is_session_path("/state/agents/main/sessions/sessions.json") is True
    assert is_session_path("abc.jsonl") is True


def test_unit_is_session_path_rejects_unrelated_and_empty():
    """is_session_path ignores directories, empty paths, and other files."""
    assert is_session_path("") is False
    assert is_session_path("/state/agents/main/sessions") is False
    assert is_session_path("/state/notes.txt") is False
    assert is_session_path("/state/config.yaml") is False


def test_unit_handler_fires_only_for_session_files():
    """The event handler forwards session-file events and drops the rest."""
    callback, seen = _collector()
    handler = _SessionEventHandler(callback)

    handler.on_modified(_FakeEvent(src_path="/x/sessions/a.jsonl"))
    handler.on_created(_FakeEvent(src_path="/x/sessions/sessions.json"))
    handler.on_modified(_FakeEvent(src_path="/x/unrelated.log"))
    handler.on_modified(_FakeEvent(src_path="/x/sessions", is_directory=True))

    assert seen == ["/x/sessions/a.jsonl", "/x/sessions/sessions.json"]


def test_unit_handler_uses_dest_path_on_move():
    """on_moved reacts to the destination path of a rename."""
    callback, seen = _collector()
    handler = _SessionEventHandler(callback)
    handler.on_moved(_FakeEvent(src_path="/x/tmp", dest_path="/x/sessions/b.jsonl"))
    assert seen == ["/x/sessions/b.jsonl"]


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------
def test_security_ignores_non_session_files(tmp_path):
    """Writes to arbitrary/sensitive files must not trigger a refresh.

    The watcher only reacts to files it owns (.jsonl / sessions.json), so a
    stray secret or config file dropped into the tree cannot cause the
    monitor to parse it.
    """
    callback, seen = _collector()
    handler = _SessionEventHandler(callback)

    for name in ("secrets.env", "id_rsa", "passwords.txt", "sessions.json.bak"):
        handler.on_created(_FakeEvent(src_path=str(tmp_path / name)))

    assert seen == []


# ---------------------------------------------------------------------------
# Performance
# ---------------------------------------------------------------------------
def test_performance_event_dispatch_is_cheap():
    """Dispatching a large burst of events is fast and O(events)."""
    callback, seen = _collector()
    handler = _SessionEventHandler(callback)

    start = time.perf_counter()
    for i in range(20000):
        handler.on_modified(_FakeEvent(src_path=f"/x/sessions/{i}.jsonl"))
    elapsed = time.perf_counter() - start

    assert len(seen) == 20000
    # Pure in-memory path check -- should be well under a second.
    assert elapsed < 2.0


def test_performance_bursts_coalesce_via_event():
    """A burst of changes collapses to a single pending refresh signal.

    Modeling the CLI loop: many events set one threading.Event, so the
    consumer does at most one re-parse per drain regardless of burst size.
    """
    changed = threading.Event()
    handler = _SessionEventHandler(lambda _p: changed.set())
    for i in range(1000):
        handler.on_modified(_FakeEvent(src_path=f"/x/sessions/{i}.jsonl"))

    # 1000 events -> exactly one "dirty" signal to drain.
    assert changed.is_set()
    changed.clear()
    assert not changed.is_set()


# ---------------------------------------------------------------------------
# Retry / resilience (graceful fallback)
# ---------------------------------------------------------------------------
def test_retry_falls_back_when_watchdog_unavailable(tmp_path, monkeypatch):
    """When watchdog is missing, the watcher reports unavailable and start()
    returns False so callers can fall back to polling instead of crashing."""
    monkeypatch.setattr(sw, "WATCHDOG_AVAILABLE", False)
    monkeypatch.setattr(sw, "Observer", None)

    watcher = SessionWatcher(tmp_path, on_change=lambda _p: None)
    assert watcher.available is False
    assert watcher.start() is False
    watcher.stop()  # must be a safe no-op


# ---------------------------------------------------------------------------
# Integration (exercise the real watchdog observer)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not WATCHDOG_AVAILABLE, reason="watchdog not installed")
def test_integration_detects_real_modification(tmp_path):
    """A real modification to a .jsonl file fires on_change within ~1s."""
    session_file = tmp_path / "session.jsonl"
    session_file.write_text('{"type":"message"}\n')

    changed = threading.Event()
    paths = []

    def on_change(path):
        paths.append(path)
        changed.set()

    watcher = SessionWatcher(tmp_path, on_change=on_change)
    assert watcher.start() is True
    try:
        time.sleep(0.4)  # let the observer settle
        with open(session_file, "a") as f:
            f.write('{"type":"message","id":"2"}\n')
        assert changed.wait(timeout=5), "modification event not detected"
        assert any(p.endswith("session.jsonl") for p in paths)
    finally:
        watcher.stop()


# ---------------------------------------------------------------------------
# Functional (end-user behavior: new session file appears)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not WATCHDOG_AVAILABLE, reason="watchdog not installed")
def test_functional_detects_new_session_file(tmp_path):
    """Creating a brand-new session transcript triggers a refresh signal."""
    nested = tmp_path / "agents" / "main" / "sessions"
    nested.mkdir(parents=True)

    changed = threading.Event()
    watcher = SessionWatcher(tmp_path, on_change=lambda _p: changed.set())
    assert watcher.start() is True
    try:
        time.sleep(0.4)
        (nested / "new-session.jsonl").write_text('{"type":"message"}\n')
        assert changed.wait(timeout=5), "new-file event not detected"
    finally:
        watcher.stop()


# ---------------------------------------------------------------------------
# Frame (lifecycle / smoke: construct, start, stop cleanly)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not WATCHDOG_AVAILABLE, reason="watchdog not installed")
def test_frame_start_stop_lifecycle(tmp_path):
    """The full watcher lifecycle runs and tears down without error."""
    watcher = SessionWatcher(tmp_path, on_change=lambda _p: None)
    assert watcher.available is True
    assert watcher.start() is True
    watcher.stop()
    # A second stop is harmless.
    watcher.stop()
