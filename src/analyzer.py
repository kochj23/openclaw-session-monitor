"""Token-usage analysis for a single OpenClaw session.

Session transcripts record a *cumulative* ``totalTokens`` on each message
(the full context size at that point). This module derives the marginal
cost of each message (the positive delta of the cumulative total), a
breakdown by role, the most expensive operations, and compaction events
(points where the cumulative total dropped).

The functions here are pure -- they take already-parsed message dicts (as
produced by ``session_parser.parse_session_messages``) so they are easy to
test without touching the filesystem.
"""

from typing import Any, Dict, List


def analyze_messages(messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute a token-usage analysis from parsed session messages.

    Args:
        messages: List of dicts with ``timestamp``, ``role``, and a
            cumulative ``tokens`` value.

    Returns:
        Dict with ``message_count``, ``current_tokens`` (last cumulative
        value), ``peak_tokens`` (max cumulative value), ``by_role`` (marginal
        tokens summed per role), ``top_operations`` (up to 10 costliest
        messages by marginal delta), and ``compactions`` (count of drops in
        the cumulative total).
    """
    per_message: List[Dict[str, Any]] = []
    by_role: Dict[str, int] = {}
    compactions = 0
    prev = 0
    peak = 0

    for msg in messages:
        cur = int(msg.get("tokens", 0) or 0)
        role = msg.get("role") or "unknown"

        delta = cur - prev
        if delta < 0:
            # Cumulative total dropped -> a compaction/reset happened.
            compactions += 1
            delta = 0

        peak = max(peak, cur)
        by_role[role] = by_role.get(role, 0) + delta
        per_message.append(
            {
                "timestamp": msg.get("timestamp", ""),
                "role": role,
                "tokens": cur,
                "delta": delta,
            }
        )
        prev = cur

    current = int(messages[-1].get("tokens", 0) or 0) if messages else 0
    top_operations = sorted(per_message, key=lambda m: m["delta"], reverse=True)[:10]

    return {
        "message_count": len(messages),
        "current_tokens": current,
        "peak_tokens": peak,
        "by_role": by_role,
        "top_operations": top_operations,
        "compactions": compactions,
    }


def build_recommendations(analysis: Dict[str, Any], context_limit: int = 200000) -> List[str]:
    """Return human-readable optimization recommendations for an analysis."""
    recs: List[str] = []
    peak = analysis.get("peak_tokens", 0)
    pct = (peak / context_limit * 100) if context_limit else 0.0

    if pct >= 90:
        recs.append(
            f"CRITICAL: peaked at {pct:.0f}% of the context window -- "
            "compact or reset this session to avoid hitting the limit."
        )
    elif pct >= 80:
        recs.append(
            f"WARNING: peaked at {pct:.0f}% of the context window -- " "consider compacting soon."
        )

    by_role = analysis.get("by_role", {})
    if by_role:
        top_role, top_role_tokens = max(by_role.items(), key=lambda kv: kv[1])
        if top_role_tokens > 0:
            recs.append(
                f"'{top_role}' messages account for the most context growth "
                f"({top_role_tokens:,} tokens) -- the place to trim first."
            )

    spikes = [op for op in analysis.get("top_operations", []) if op["delta"] > 10000]
    if spikes:
        recs.append(
            f"{len(spikes)} large operation(s) added >10K tokens each -- "
            "review these for redundant tool output or oversized inputs."
        )

    if analysis.get("compactions", 0) > 0:
        recs.append(
            f"{analysis['compactions']} compaction event(s) detected -- "
            "compaction is already reclaiming context."
        )

    if not recs:
        recs.append("Usage looks healthy; no action needed.")

    return recs


def format_report(
    session_meta: Dict[str, Any],
    analysis: Dict[str, Any],
    context_limit: int = 200000,
) -> str:
    """Render a Markdown analysis report for a session."""
    peak = analysis.get("peak_tokens", 0)
    current = analysis.get("current_tokens", 0)
    pct = (peak / context_limit * 100) if context_limit else 0.0

    lines: List[str] = []
    lines.append(f"# Session Analysis: {session_meta.get('sessionId', 'unknown')}")
    lines.append("")
    lines.append(f"- **Label:** {session_meta.get('label', '—')}")
    lines.append(f"- **Agent:** {session_meta.get('agent', '—')}")
    lines.append(f"- **Model:** {session_meta.get('model') or '—'}")
    lines.append(f"- **Status:** {session_meta.get('status') or '—'}")
    lines.append(f"- **Messages:** {analysis.get('message_count', 0)}")
    lines.append(f"- **Current context:** {current:,} tokens")
    lines.append(f"- **Peak context:** {peak:,} tokens " f"({pct:.1f}% of {context_limit:,})")
    lines.append(f"- **Compaction events:** {analysis.get('compactions', 0)}")
    lines.append("")

    lines.append("## Token breakdown by role")
    lines.append("")
    by_role = analysis.get("by_role", {})
    if by_role:
        for role, tokens in sorted(by_role.items(), key=lambda kv: kv[1], reverse=True):
            lines.append(f"- **{role}:** {tokens:,} tokens")
    else:
        lines.append("- (no messages)")
    lines.append("")

    lines.append("## Top 10 expensive operations")
    lines.append("")
    top = [op for op in analysis.get("top_operations", []) if op["delta"] > 0]
    if top:
        lines.append("| # | Timestamp | Role | Added tokens |")
        lines.append("|---|-----------|------|--------------|")
        for i, op in enumerate(top, start=1):
            lines.append(f"| {i} | {op['timestamp'] or '—'} | {op['role']} | {op['delta']:,} |")
    else:
        lines.append("- (no measurable per-message growth)")
    lines.append("")

    lines.append("## Recommendations")
    lines.append("")
    for rec in build_recommendations(analysis, context_limit):
        lines.append(f"- {rec}")
    lines.append("")

    return "\n".join(lines)
