"""CLI entry point for session-monitor command."""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from src.analyzer import analyze_messages, format_report
from src.dashboard import Dashboard
from src.monitor import SessionMonitor
from src.session_parser import parse_session_messages, parse_sessions_metadata


def main():
    """Main entry point for CLI."""
    parser = argparse.ArgumentParser(
        prog="session-monitor",
        description="Real-time token usage monitoring for OpenClaw sessions"
    )

    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # Watch command
    watch_parser = subparsers.add_parser("watch", help="Start live monitoring dashboard")
    watch_parser.add_argument("--agent", help="Monitor specific agent only")
    watch_parser.add_argument("--simple", action="store_true", help="Simple output (no colors)")
    watch_parser.add_argument("--refresh-rate", type=float, default=2.0, help="Dashboard refresh rate in seconds")
    watch_parser.add_argument("--state-dir", help="Override OpenClaw state directory")
    watch_parser.add_argument("--exclude", help="Exclude sessions matching pattern (e.g., 'dreaming')")
    watch_parser.add_argument("--include-only", help="Include only sessions matching pattern")

    # Analyze command
    analyze_parser = subparsers.add_parser("analyze", help="Analyze a session")
    analyze_parser.add_argument("session_id", help="Session ID to analyze")
    analyze_parser.add_argument("--report", action="store_true", help="Generate markdown report")
    analyze_parser.add_argument("--output", help="Output directory for report")
    analyze_parser.add_argument("--state-dir", help="Override OpenClaw state directory")

    # List command
    list_parser = subparsers.add_parser("list", help="List sessions")
    list_parser.add_argument("--agent", help="Filter by agent")
    list_parser.add_argument("--status", help="Filter by status")

    # Metrics command
    metrics_parser = subparsers.add_parser("metrics", help="Historical metrics")
    metrics_subparsers = metrics_parser.add_subparsers(dest="metrics_command")

    export_parser = metrics_subparsers.add_parser("export", help="Export metrics to JSONL")
    export_parser.add_argument("--interval", type=int, default=5, help="Export interval in minutes")

    view_parser = metrics_subparsers.add_parser("view", help="View historical metrics")
    view_parser.add_argument("--days", type=int, default=7, help="Number of days to view")
    view_parser.add_argument("--agent", help="Filter by agent")

    report_parser = metrics_subparsers.add_parser("report", help="Generate weekly report")

    # Cleanup command
    cleanup_parser = subparsers.add_parser("cleanup", help="Clean up old sessions via OpenClaw")
    cleanup_parser.add_argument("--state-dir", help="OpenClaw state directory (default: ~/.openclaw-primary)")
    cleanup_parser.add_argument("--dry-run", action="store_true",
                                help="Preview what would be cleaned without actually cleaning")
    cleanup_parser.add_argument("--force", action="store_true",
                                help="Skip confirmation prompt")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    if args.command == "watch":
        return cmd_watch(args)
    elif args.command == "cleanup":
        return cmd_cleanup(args)
    elif args.command == "analyze":
        return cmd_analyze(args)
    else:
        print(f"Command '{args.command}' not yet implemented.")
        print("See PLAN.md for implementation phases.")
        return 1


def _resolve_state_dir(state_dir_arg):
    """Resolve the OpenClaw state directory from arg, env, or default."""
    if state_dir_arg:
        return Path(state_dir_arg)
    env_dir = os.environ.get('OPENCLAW_STATE_DIR')
    if env_dir:
        return Path(env_dir)
    return Path.home() / '.openclaw-primary'


def find_session(state_dir, session_id):
    """Locate a session by (prefix of) its ID across all agents.

    Returns a list of ``(metadata, session_file_path)`` tuples whose
    ``sessionId`` starts with ``session_id`` (exact matches take priority).
    """
    state_dir = Path(state_dir)
    agents_dir = state_dir / 'agents'
    if not agents_dir.exists():
        return []

    exact = []
    prefix = []
    for agent_dir in sorted(agents_dir.iterdir()):
        sessions_file = agent_dir / 'sessions' / 'sessions.json'
        if not sessions_file.exists():
            continue
        try:
            metadata_list = parse_sessions_metadata(sessions_file)
        except Exception:
            continue
        for metadata in metadata_list:
            sid = metadata.get('sessionId', '')
            if sid == session_id:
                exact.append((metadata, Path(metadata['sessionFile'])))
            elif sid.startswith(session_id):
                prefix.append((metadata, Path(metadata['sessionFile'])))

    return exact if exact else prefix


def cmd_analyze(args):
    """Analyze a single session's token usage."""
    state_dir = _resolve_state_dir(getattr(args, 'state_dir', None))
    if not state_dir.exists():
        print(f"Error: OpenClaw state directory not found: {state_dir}")
        print("Set OPENCLAW_STATE_DIR environment variable or use --state-dir")
        return 1

    matches = find_session(state_dir, args.session_id)
    if not matches:
        print(f"Error: no session found matching '{args.session_id}'")
        return 1
    if len(matches) > 1:
        print(f"Error: '{args.session_id}' matches multiple sessions:")
        for metadata, _ in matches:
            print(f"  {metadata['sessionId']}  ({metadata.get('label', '—')})")
        print("Provide a longer/exact session ID.")
        return 1

    metadata, session_file = matches[0]
    if not session_file.exists():
        print(f"Error: session file not found: {session_file}")
        return 1

    context_limit = int(os.environ.get('OPENCLAW_CONTEXT_TOKENS', '200000'))
    messages = parse_session_messages(session_file)
    analysis = analyze_messages(messages)
    report = format_report(metadata, analysis, context_limit=context_limit)

    print(report)

    if getattr(args, 'report', False):
        output_dir = Path(args.output) if args.output else Path.cwd()
        output_dir.mkdir(parents=True, exist_ok=True)
        report_path = output_dir / f"{metadata['sessionId']}-analysis.md"
        report_path.write_text(report)
        print(f"\nReport written to {report_path}")

    return 0


def cmd_watch(args):
    """Execute watch command to monitor sessions in real-time."""
    # Determine state directory
    state_dir = args.state_dir
    if not state_dir:
        # Try environment variable first
        state_dir = os.environ.get('OPENCLAW_STATE_DIR')
        if not state_dir:
            # Default location
            state_dir = Path.home() / '.openclaw-primary'
        else:
            state_dir = Path(state_dir)
    else:
        state_dir = Path(state_dir)

    if not state_dir.exists():
        print(f"Error: OpenClaw state directory not found: {state_dir}")
        print("Set OPENCLAW_STATE_DIR environment variable or use --state-dir")
        return 1

    # Initialize monitor and dashboard
    monitor = SessionMonitor(state_dir=state_dir)
    dashboard = Dashboard(test_mode=False)

    # Discover initial sessions
    print(f"Monitoring OpenClaw sessions at {state_dir}")
    print("Press Ctrl+C to exit\n")

    try:
        # Simple polling loop (Task 7 file watcher would make this real-time)
        while True:
            monitor.discover_sessions()

            # Apply filters
            filtered_sessions = monitor.sessions
            if args.exclude:
                filtered_sessions = {
                    sid: sess for sid, sess in filtered_sessions.items()
                    if args.exclude.lower() not in sess.label.lower()
                }
            if args.include_only:
                filtered_sessions = {
                    sid: sess for sid, sess in filtered_sessions.items()
                    if args.include_only.lower() in sess.label.lower()
                }

            # Clear screen and display dashboard
            dashboard.console.clear()

            if filtered_sessions:
                output = dashboard._render_rich_ui(filtered_sessions)
                dashboard.console.print(output)
            else:
                print("No active sessions found")

            time.sleep(args.refresh_rate)

    except KeyboardInterrupt:
        print("\nMonitoring stopped")
        return 0


def cmd_cleanup(args):
    """Execute cleanup command via OpenClaw CLI."""
    # Determine state directory
    state_dir = args.state_dir
    if not state_dir:
        # Try environment variable first
        state_dir = os.environ.get('OPENCLAW_STATE_DIR')
        if not state_dir:
            # Default location
            state_dir = Path.home() / '.openclaw-primary'
        else:
            state_dir = Path(state_dir)
    else:
        state_dir = Path(state_dir)

    if not state_dir.exists():
        print(f"Error: OpenClaw state directory not found: {state_dir}")
        print("Set OPENCLAW_STATE_DIR environment variable or use --state-dir")
        return 1

    # Find all agent directories
    agents_dir = state_dir / 'agents'
    if not agents_dir.exists():
        print(f"Error: Agents directory not found: {agents_dir}")
        return 1

    # Get list of agents
    agent_dirs = [d for d in agents_dir.iterdir() if d.is_dir() and (d / 'sessions' / 'sessions.json').exists()]
    if not agent_dirs:
        print(f"No agents with session stores found in {agents_dir}")
        return 0

    print(f"Checking sessions in {len(agent_dirs)} agent(s) at {state_dir}")
    print()

    # Run cleanup for each agent
    all_output = []
    for agent_dir in agent_dirs:
        agent_name = agent_dir.name
        store_path = agent_dir / 'sessions' / 'sessions.json'

        try:
            result = subprocess.run(
                ['openclaw', 'sessions', 'cleanup', '--dry-run', '--store', str(store_path)],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=120,
                check=False
            )
        except FileNotFoundError:
            print("Error: 'openclaw' command not found")
            print("Make sure OpenClaw CLI is installed and in your PATH")
            return 1
        except subprocess.TimeoutExpired:
            print(f"Error: Cleanup timed out for agent '{agent_name}' after 120 seconds")
            continue

        if result.returncode != 0:
            print(f"Error running cleanup for agent '{agent_name}':")
            print(result.stderr)
            continue

        # Store output for display and enforcement
        all_output.append((agent_name, store_path, result.stdout))
        print(result.stdout)

    if not all_output:
        print("No sessions to clean up.")
        return 0

    if args.dry_run:
        print("Preview only (--dry-run). No sessions were deleted.")
        return 0

    # Confirm with user (unless --force)
    if not args.force:
        response = input("Proceed with cleanup? (y/N): ").strip().lower()
        if response not in ['y', 'yes']:
            print("Cleanup cancelled.")
            return 0

    # Run actual cleanup for each agent
    print("Cleaning up sessions...")
    print()

    for agent_name, store_path, _ in all_output:
        try:
            result = subprocess.run(
                ['openclaw', 'sessions', 'cleanup', '--enforce', '--store', str(store_path)],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=120,
                check=False
            )
        except FileNotFoundError:
            print("Error: 'openclaw' command not found")
            return 1
        except subprocess.TimeoutExpired:
            print(f"Error: Cleanup timed out for agent '{agent_name}' after 120 seconds")
            continue

        if result.returncode != 0:
            print(f"Error during cleanup for agent '{agent_name}':")
            print(result.stderr)
            continue

        print(result.stdout)

    print()
    print("Cleanup complete!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
