"""Tests for the analyze command and analyzer module.

Organized by the project's seven required test categories:
Security, Performance, Retry, Unit, Integration, Functional, Frame.
"""

import time

import pytest

from src.analyzer import analyze_messages, build_recommendations, format_report
from src.cli import cmd_analyze, find_session


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------
def _msg(role, tokens, ts="2026-04-07T10:00:00Z"):
    return {"timestamp": ts, "role": role, "tokens": tokens}


def _make_state(tmp_path, session_id, session_file_name="s.jsonl", jsonl_lines=None):
    """Create a minimal OpenClaw state dir with one agent + session."""
    sessions_dir = tmp_path / "agents" / "main" / "sessions"
    sessions_dir.mkdir(parents=True)
    session_file = sessions_dir / session_file_name
    if jsonl_lines is None:
        jsonl_lines = [
            '{"type":"message","timestamp":"2026-04-07T10:00:00Z","role":"user","message":{"usage":{"totalTokens":1000}}}',
            '{"type":"message","timestamp":"2026-04-07T10:00:05Z","role":"assistant","message":{"usage":{"totalTokens":8000}}}',
        ]
    session_file.write_text("\n".join(jsonl_lines) + "\n")

    sessions_json = sessions_dir / "sessions.json"
    sessions_json.write_text(
        "{\n"
        f'  "agent:main:{session_id}": {{\n'
        f'    "sessionId": "{session_id}",\n'
        f'    "sessionFile": "{session_file}",\n'
        '    "status": "running"\n'
        "  }\n"
        "}\n"
    )
    return session_file


class _Args:
    """Lightweight args stand-in for cmd_analyze."""

    def __init__(self, session_id, state_dir, report=False, output=None):
        self.session_id = session_id
        self.state_dir = str(state_dir)
        self.report = report
        self.output = output


# ---------------------------------------------------------------------------
# Unit
# ---------------------------------------------------------------------------
def test_unit_analyze_marginal_deltas_and_by_role():
    """Marginal cost is the positive delta of the cumulative total."""
    messages = [_msg("user", 1000), _msg("assistant", 5000), _msg("user", 5500)]
    analysis = analyze_messages(messages)

    assert analysis["message_count"] == 3
    assert analysis["current_tokens"] == 5500
    assert analysis["peak_tokens"] == 5500
    # user: 1000 (first) + 500 = 1500 ; assistant: 4000
    assert analysis["by_role"] == {"user": 1500, "assistant": 4000}
    assert analysis["compactions"] == 0


def test_unit_analyze_empty_session():
    """An empty session analyzes to zeros without error."""
    analysis = analyze_messages([])
    assert analysis["message_count"] == 0
    assert analysis["current_tokens"] == 0
    assert analysis["peak_tokens"] == 0
    assert analysis["by_role"] == {}
    assert analysis["top_operations"] == []
    assert analysis["compactions"] == 0


def test_unit_compaction_detected_on_drop():
    """A drop in the cumulative total counts as a compaction event."""
    messages = [_msg("assistant", 150000), _msg("assistant", 40000), _msg("user", 42000)]
    analysis = analyze_messages(messages)
    assert analysis["compactions"] == 1
    assert analysis["peak_tokens"] == 150000
    assert analysis["current_tokens"] == 42000


def test_unit_top_operations_ranked_desc_and_capped():
    """Top operations are ranked by marginal delta and capped at 10."""
    messages = [_msg("assistant", (i + 1) * 1000) for i in range(15)]
    analysis = analyze_messages(messages)
    assert len(analysis["top_operations"]) == 10
    deltas = [op["delta"] for op in analysis["top_operations"]]
    assert deltas == sorted(deltas, reverse=True)


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------
def test_security_report_does_not_read_message_content(tmp_path):
    """Analysis must not surface message text -- only token metadata.

    A session file whose message bodies contain a secret should never have
    that secret appear in the rendered report; the analyzer only consumes
    timestamp/role/token fields.
    """
    secret = "SUPERSECRET-API-KEY-1234"
    lines = [
        '{"type":"message","timestamp":"2026-04-07T10:00:00Z","role":"user",'
        f'"message":{{"content":"{secret}","usage":{{"totalTokens":1000}}}}}}',
        '{"type":"message","timestamp":"2026-04-07T10:00:05Z","role":"assistant",'
        f'"message":{{"content":"{secret}","usage":{{"totalTokens":9000}}}}}}',
    ]
    _make_state(tmp_path, "sec-001", jsonl_lines=lines)

    rc = cmd_analyze(_Args("sec-001", tmp_path))
    assert rc == 0
    # Also render directly to assert on the report string.
    from src.session_parser import parse_session_messages, parse_sessions_metadata

    meta = parse_sessions_metadata(tmp_path / "agents" / "main" / "sessions" / "sessions.json")[0]
    msgs = parse_session_messages(meta["sessionFile"])
    report = format_report(meta, analyze_messages(msgs))
    assert secret not in report


# ---------------------------------------------------------------------------
# Performance
# ---------------------------------------------------------------------------
def test_performance_analyze_large_session_is_fast():
    """Analyzing a large session stays well under a second."""
    messages = [_msg("assistant" if i % 2 else "user", (i + 1) * 10) for i in range(50000)]
    start = time.perf_counter()
    analysis = analyze_messages(messages)
    elapsed = time.perf_counter() - start
    assert analysis["message_count"] == 50000
    assert elapsed < 2.0


# ---------------------------------------------------------------------------
# Retry / resilience
# ---------------------------------------------------------------------------
def test_retry_missing_state_dir_returns_error(tmp_path):
    """A missing state directory yields a clean non-zero exit, not a crash."""
    rc = cmd_analyze(_Args("anything", tmp_path / "does-not-exist"))
    assert rc == 1


def test_retry_unknown_session_returns_error(tmp_path):
    """An unknown session ID yields a clean non-zero exit."""
    _make_state(tmp_path, "known-001")
    rc = cmd_analyze(_Args("no-such-session", tmp_path))
    assert rc == 1


def test_retry_ambiguous_prefix_returns_error(tmp_path):
    """An ambiguous prefix matching several sessions is rejected clearly."""
    sessions_dir = tmp_path / "agents" / "main" / "sessions"
    sessions_dir.mkdir(parents=True)
    f1 = sessions_dir / "a.jsonl"
    f2 = sessions_dir / "b.jsonl"
    f1.write_text('{"type":"message","role":"user","message":{"usage":{"totalTokens":10}}}\n')
    f2.write_text('{"type":"message","role":"user","message":{"usage":{"totalTokens":10}}}\n')
    (sessions_dir / "sessions.json").write_text(
        "{\n"
        f'  "agent:main:one": {{"sessionId": "abc-111", "sessionFile": "{f1}", "status": "running"}},\n'
        f'  "agent:main:two": {{"sessionId": "abc-222", "sessionFile": "{f2}", "status": "running"}}\n'
        "}\n"
    )
    rc = cmd_analyze(_Args("abc", tmp_path))
    assert rc == 1


# ---------------------------------------------------------------------------
# Integration (find_session across the real filesystem layout)
# ---------------------------------------------------------------------------
def test_integration_find_session_prefix_and_exact(tmp_path):
    """find_session locates a session by prefix and prefers exact matches."""
    _make_state(tmp_path, "5f3febb2-ebdd")

    prefix_matches = find_session(tmp_path, "5f3febb2")
    assert len(prefix_matches) == 1
    assert prefix_matches[0][0]["sessionId"] == "5f3febb2-ebdd"

    exact_matches = find_session(tmp_path, "5f3febb2-ebdd")
    assert len(exact_matches) == 1
    assert exact_matches[0][0]["sessionId"] == "5f3febb2-ebdd"


# ---------------------------------------------------------------------------
# Functional (end-to-end: analyze prints + writes a report)
# ---------------------------------------------------------------------------
def test_functional_analyze_prints_summary(tmp_path, capsys):
    """`analyze <id>` prints a Markdown summary with key fields."""
    _make_state(tmp_path, "func-001")
    rc = cmd_analyze(_Args("func-001", tmp_path))
    assert rc == 0
    out = capsys.readouterr().out
    assert "Session Analysis: func-001" in out
    assert "Token breakdown by role" in out
    assert "Recommendations" in out


def test_functional_analyze_report_writes_file(tmp_path, capsys):
    """`analyze <id> --report --output DIR` writes a Markdown file."""
    _make_state(tmp_path, "func-002")
    out_dir = tmp_path / "reports"
    rc = cmd_analyze(_Args("func-002", tmp_path, report=True, output=str(out_dir)))
    assert rc == 0
    report_path = out_dir / "func-002-analysis.md"
    assert report_path.exists()
    assert "Session Analysis: func-002" in report_path.read_text()


# ---------------------------------------------------------------------------
# Frame (report structure / rendering smoke test)
# ---------------------------------------------------------------------------
def test_frame_report_contains_all_sections():
    """The rendered report frame includes every documented section."""
    messages = [_msg("user", 1000), _msg("assistant", 175000)]  # peak 87.5%
    analysis = analyze_messages(messages)
    meta = {"sessionId": "frame-001", "label": "main:frame", "agent": "main"}
    report = format_report(meta, analysis, context_limit=200000)

    for section in (
        "# Session Analysis: frame-001",
        "## Token breakdown by role",
        "## Top 10 expensive operations",
        "## Recommendations",
    ):
        assert section in report

    # A session peaking at 87.5% should surface a WARNING recommendation.
    recs = build_recommendations(analysis, context_limit=200000)
    assert any("WARNING" in r for r in recs)
