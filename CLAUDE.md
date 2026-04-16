# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

OpenClaw Session Memory Monitor — real-time token usage monitoring for OpenClaw sessions. Prevents context window limits by providing live visibility into what's consuming the 200K token budget.

## Development Setup

```bash
# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install in development mode
pip install -e ".[dev]"
```

## Core Commands

### Running the Monitor
```bash
# Start monitoring all sessions
session-monitor watch

# Monitor specific agent
session-monitor watch --agent main

# Use custom state directory
session-monitor watch --state-dir ~/.openclaw-custom

# Simple mode (no colors)
session-monitor watch --simple
```

### Testing
```bash
# Run all tests with coverage
pytest

# Run specific test file
pytest tests/test_session_parser.py

# Run tests without coverage report
pytest --no-cov

# Run with verbose output
pytest -v
```

### Code Quality
```bash
# Format code (must run before commits)
black src/ tests/

# Lint code
ruff check src/ tests/

# Fix auto-fixable lint issues
ruff check --fix src/ tests/
```

### Session Cleanup
```bash
# Preview what would be cleaned
session-monitor cleanup --dry-run

# Interactive cleanup with confirmation
session-monitor cleanup

# Force cleanup without confirmation
session-monitor cleanup --force
```

## Architecture

### Data Flow
```
OpenClaw sessions.json → SessionMonitor → Session objects → Dashboard
          ↓
    session.jsonl files → parse_session_messages → token aggregation
```

### Key Components

**SessionMonitor** (`src/monitor.py`)
- Discovers active sessions from `~/.openclaw-primary/agents/*/sessions/`
- Parses `sessions.json` for metadata (sessionId, label, agent, status, model)
- Filters archived sessions (`.reset`, `.deleted` suffixes)
- Tracks token usage by reading session JSONL files
- Removes stale sessions that no longer exist in metadata

**Session Parser** (`src/session_parser.py`)
- `parse_sessions_metadata()`: Reads sessions.json, returns active session metadata
- `parse_session_messages()`: Parses JSONL files, extracts token data from usage.totalTokens
- `parse_session_messages_incremental()`: Reads only new messages from byte position
- Gracefully handles malformed lines (skips and logs warnings)

**Data Models** (`src/models.py`)
- `Session`: Tracks session metadata, token counts, and status
  - `window_percent`: Calculates % of context window used
  - `alert_level`: Returns "critical" (≥90%), "warning" (≥80%), or "none"
  - `format_age()`: Human-readable age (e.g., "2m", "5h", "3d")
- `Message`: Represents individual message with spike detection
- `Alert`: Alert notifications for display

**Dashboard** (`src/dashboard.py`)
- Terminal UI using `rich` library
- Updates every 1 second
- Color-coded alerts (OK/WARNING/CRITICAL)
- Smart sorting: active sessions first, by usage % descending

### Critical Implementation Details

**Token Counting**
- `usage.totalTokens` is cumulative (includes full context at that point)
- **Take the max value, not sum**, as each message reports the total context size
- This is the current context window usage, not per-message tokens

**Session Status**
- `status` field from sessions.json: "running", "done", or None
- None is treated as active (running)
- Active sessions (RUNNING/—) sort before completed (DONE)

**Session Discovery**
- Scans all agent directories: `agents/main/`, `agents/claude/`, `agents/rescue/`, etc.
- Each has a `sessions/sessions.json` with session registry
- Session files are absolute paths in production OpenClaw
- Filters out archived sessions with `.reset` or `.deleted` in filename

**Model Field**
- New field added to Session dataclass and sessions.json parsing
- Format: `"kimi-k2.5:cloud"`, `"claude-sonnet-3.5"`, etc.
- Optional field (may be None in older sessions)
- Displayed in dashboard when available

## Testing Guidelines

**Test Data Location**: `tests/fixtures/`
- Sample `sessions.json` files
- Sample session JSONL files with realistic message data

**Fixtures** (`tests/conftest.py`)
- `fixtures_dir`: Path to test fixtures directory
- `sample_sessions_json`: Sample sessions.json file
- `sample_session_jsonl`: Sample session JSONL file

**Test Coverage**
- Focus on parser logic (malformed JSON, missing fields)
- Session discovery edge cases (missing files, archived sessions)
- Token aggregation accuracy
- Alert level calculations

## OpenClaw Integration

**State Directory Structure**
```
~/.openclaw-primary/
└── agents/
    ├── main/
    │   └── sessions/
    │       ├── sessions.json          # Session registry
    │       ├── abc123-session.jsonl   # Active session
    │       └── xyz456.reset.jsonl     # Archived (filtered out)
    ├── claude/
    └── rescue/
```

**sessions.json Format**
```json
{
  "agent:main:label": {
    "sessionId": "abc123",
    "sessionFile": "/absolute/path/to/session.jsonl",
    "startedAt": 1234567890000,
    "status": "running",
    "model": "kimi-k2.5:cloud"
  }
}
```

**Session JSONL Message Format**
```json
{
  "type": "message",
  "timestamp": "2026-04-15T12:00:00Z",
  "role": "assistant",
  "message": {
    "usage": {
      "totalTokens": 15234
    }
  }
}
```

## Performance Targets

- Memory: <30MB
- CPU: <2% during active monitoring
- Latency: <1s from file change to display update
- I/O: Incremental reads only (not full file rereads)

## Common Patterns

**Adding New Session Fields**
1. Update `Session` dataclass in `src/models.py`
2. Update `parse_sessions_metadata()` in `src/session_parser.py` to extract field
3. Update `SessionMonitor.discover_sessions()` to pass field to Session constructor
4. Update dashboard display if field should be shown
5. Add tests for the new field

**Modifying Alert Thresholds**
- Default: warning=80%, critical=90%
- Thresholds defined in `Session.alert_level` property
- Can be made configurable via config file in future

## Dependencies

- `watchdog`: File monitoring (currently polling at 1s intervals)
- `rich`: Terminal UI and formatting
- `jsonlines`: JSONL parsing helper
- Development: `pytest`, `pytest-cov`, `black`, `ruff`

## Known Limitations

- File watcher currently polls every 1s (inotify integration planned)
- No historical metrics storage (planned for future)
- Dashboard refresh rate fixed at 1s (not configurable yet)
- Cleanup delegates to OpenClaw's native cleanup (no custom orphan file scanning)
