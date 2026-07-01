"""CLI entry point for session-monitor command."""

import argparse
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from src.dashboard import Dashboard
from src.monitor import SessionMonitor
from src.session_watcher import SessionWatcher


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
    else:
        print(f"Command '{args.command}' not yet implemented.")
        print("See PLAN.md for implementation phases.")
        return 1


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

    # Initial render, then hand off to the change-driven watch loop.
    monitor.discover_sessions()
    _render_dashboard(monitor, dashboard, args)

    try:
        _run_watch_loop(monitor, dashboard, args, state_dir)
    except KeyboardInterrupt:
        print("\nMonitoring stopped")
        return 0

    return 0


def _apply_filters(sessions, args):
    """Apply --exclude / --include-only label filters to a sessions dict."""
    filtered = sessions
    if getattr(args, "exclude", None):
        filtered = {
            sid: sess for sid, sess in filtered.items()
            if args.exclude.lower() not in sess.label.lower()
        }
    if getattr(args, "include_only", None):
        filtered = {
            sid: sess for sid, sess in filtered.items()
            if args.include_only.lower() in sess.label.lower()
        }
    return filtered


def _render_dashboard(monitor, dashboard, args):
    """Clear the screen and render the current (filtered) sessions."""
    filtered_sessions = _apply_filters(monitor.sessions, args)
    dashboard.console.clear()
    if filtered_sessions:
        dashboard.console.print(dashboard._render_rich_ui(filtered_sessions))
    else:
        print("No active sessions found")


def _run_watch_loop(monitor, dashboard, args, state_dir):
    """Drive the dashboard from filesystem events, falling back to polling.

    When watchdog is available, session files are only re-parsed when they
    actually change on disk; the loop still wakes every ``refresh_rate``
    seconds to refresh time-based display (e.g. session age). When watchdog
    is unavailable, this degrades to the original fixed-interval polling.
    """
    changed = threading.Event()
    watcher = SessionWatcher(state_dir, on_change=lambda _path: changed.set())

    if watcher.start():
        try:
            while True:
                triggered = changed.wait(timeout=args.refresh_rate)
                if triggered:
                    # A session file changed on disk -- re-parse, then re-render.
                    changed.clear()
                    monitor.discover_sessions()
                _render_dashboard(monitor, dashboard, args)
        finally:
            watcher.stop()
    else:
        # watchdog unavailable: degrade gracefully to polling.
        while True:
            monitor.discover_sessions()
            _render_dashboard(monitor, dashboard, args)
            time.sleep(args.refresh_rate)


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
