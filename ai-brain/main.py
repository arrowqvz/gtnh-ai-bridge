"""Command line entry point for the GTNH off-board decision layer.

Examples
--------
``python main.py --check``          offline configuration/schema/compressor self test
``python main.py --check --live``   also probe the local client mod ``GET /health``
``python main.py --check --deepseek`` also call the DeepSeek API
``python main.py --state``          print the compressed state of the running client
``python main.py --goal "craft a wooden pickaxe"`` run the closed DeepSeek loop
``python main.py --goal "..." --dry-run``          run the loop with the offline heuristic planner
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, Sequence

from rich.console import Console
from rich.table import Table

from brain.bridge_client import (
    BridgeClient,
    BridgeConnectionError,
    BridgeError,
    BridgeRequestRejected,
    BridgeTimeout,
)
from brain.compressor import StateCompressor
from brain.config import ConfigError, Settings, load_settings
from brain.monitor import ClosedLoopBrain, LoopReport, Monitor
from brain.planner import HeuristicPlanner, Planner
from brain.selfcheck import all_passed, print_results, results_to_json, run_checks

console = Console()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai-brain",
        description="GTNH 1.7.10 AI takeover — Python decision layer (DeepSeek + loopback bridge).",
        epilog="Use `--check` when unsure: it validates config, protocol models and the compressor offline.",
    )
    command = parser.add_mutually_exclusive_group()
    command.add_argument(
        "--check",
        action="store_true",
        help="run the offline self-check (schema/compressor/config); add --live/--deepseek for network probes",
    )
    command.add_argument("--state", action="store_true", help="fetch and print the current client state")
    command.add_argument("--goal", metavar="TEXT", help="run the closed planner/monitor loop towards GOAL")
    command.add_argument("--health", action="store_true", help="probe the bridge HTTP /health endpoint")
    command.add_argument(
        "--set-paused",
        metavar="{on,off}",
        choices=("on", "off", "true", "false"),
        help="pause or resume the bridge through set_paused",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="with --goal: use the deterministic heuristic planner instead of DeepSeek",
    )
    parser.add_argument("--max-steps", type=int, default=None, help="loop step budget (default from env)")
    parser.add_argument("--interval", type=float, default=None, help="seconds between loop steps")
    parser.add_argument("--json", action="store_true", help="machine readable output")
    parser.add_argument("--live", action="store_true", help="with --check: probe the local bridge")
    parser.add_argument("--deepseek", action="store_true", help="with --check: call the DeepSeek API")
    parser.add_argument("--workspace", type=Path, default=None, help="override the workspace root")
    parser.add_argument("--verbose", "-v", action="store_true", help="debug logging")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)

    try:
        settings = load_settings(workspace_root=args.workspace)
    except ConfigError as exc:
        console.print(f"[red]configuration error:[/red] {exc}")
        return 2

    if args.check:
        return _cmd_check(settings, args)
    if args.health:
        return _cmd_health(settings, args)
    if args.state:
        return asyncio.run(_cmd_state(settings, args))
    if args.goal:
        return asyncio.run(_cmd_goal(settings, args))
    if args.set_paused:
        return asyncio.run(_cmd_set_paused(settings, args))

    parser.print_help()
    console.print(
        "\n[dim]Hint: start with `python main.py --check` to validate the configuration offline.[/dim]"
    )
    return 0


def cli() -> None:
    """Console script entry point (``ai-brain``)."""

    raise SystemExit(main())


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _cmd_check(settings: Settings, args: argparse.Namespace) -> int:
    results = run_checks(settings, live=args.live, deepseek=args.deepseek)
    if args.json:
        print(results_to_json(results))
    else:
        print_results(results, console)
    return 0 if all_passed(results) else 1


def _cmd_health(settings: Settings, args: argparse.Namespace) -> int:
    url = f"{settings.bridge_http_url}/health"
    try:
        payload = BridgeClient.probe_http(url, timeout=5.0)
    except BridgeError as exc:
        console.print(f"[red]bridge health check failed:[/red] {exc}")
        return 1
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        table = Table(title=f"GET {url}", show_header=False)
        table.add_column("key", style="cyan")
        table.add_column("value")
        for key, value in payload.items():
            table.add_row(str(key), json.dumps(value) if isinstance(value, (dict, list)) else str(value))
        console.print(table)
    return 0


async def _cmd_state(settings: Settings, args: argparse.Namespace) -> int:
    client = BridgeClient.from_settings(settings)
    try:
        await client.connect()
    except BridgeConnectionError as exc:
        console.print(f"[red]bridge unreachable:[/red] {exc}")
        console.print("[dim]Is the Minecraft client running with the gtnhaibridge mod loaded?[/dim]")
        return 1
    try:
        snapshot = await client.get_state()
    except BridgeRequestRejected as exc:
        console.print(f"[red]bridge rejected get_state:[/red] {exc}")
        return 1
    except (BridgeConnectionError, BridgeTimeout) as exc:
        console.print(f"[red]bridge error:[/red] {exc}")
        return 1
    finally:
        await client.close()

    payload = snapshot.model_dump(mode="json", by_alias=True, exclude_none=True)
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    console.print(StateCompressor().compress(snapshot))
    console.print(
        f"\n[dim]tick={snapshot.tick} paused={snapshot.paused} "
        f"pauseReason={snapshot.pause_reason.value} inWorld={snapshot.in_world}[/dim]"
    )
    return 0


async def _cmd_goal(settings: Settings, args: argparse.Namespace) -> int:
    if not args.dry_run:
        try:
            settings.require_api_key()
        except ConfigError as exc:
            console.print(f"[red]DeepSeek is not configured:[/red] {exc}")
            console.print("[dim]Use --dry-run for the offline heuristic planner.[/dim]")
            return 2

    client = BridgeClient.from_settings(settings)
    try:
        await client.connect()
    except BridgeConnectionError as exc:
        console.print(f"[red]bridge unreachable:[/red] {exc}")
        return 1

    planner: Any = HeuristicPlanner() if args.dry_run else Planner(settings)
    brain = ClosedLoopBrain(
        client,
        planner,
        Monitor(),
        settings=settings,
        interval_seconds=args.interval if args.interval is not None else settings.brain_interval_seconds,
        max_steps=args.max_steps if args.max_steps is not None else settings.brain_max_steps,
        max_retries=settings.max_consecutive_retries,
    )
    try:
        report = await brain.run(goal=args.goal)
    except KeyboardInterrupt:  # pragma: no cover - interactive
        console.print("[yellow]interrupted[/yellow]")
        return 130
    finally:
        await client.close()

    if args.json:
        print(json.dumps(report.as_dict(), indent=2, ensure_ascii=False))
    else:
        _render_report(report)
    return 0 if report.finished else 1


async def _cmd_set_paused(settings: Settings, args: argparse.Namespace) -> int:
    wanted = args.set_paused in ("on", "true")
    client = BridgeClient.from_settings(settings)
    try:
        await client.connect()
    except BridgeConnectionError as exc:
        console.print(f"[red]bridge unreachable:[/red] {exc}")
        return 1
    try:
        data = await client.set_paused(wanted)
    except BridgeRequestRejected as exc:
        console.print(f"[red]set_paused rejected:[/red] {exc}")
        return 1
    except BridgeError as exc:
        console.print(f"[red]bridge error:[/red] {exc}")
        return 1
    finally:
        await client.close()
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        console.print(f"paused={data.get('paused')} pauseReason={data.get('pauseReason')}")
    return 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def _render_report(report: LoopReport) -> None:
    console.print(
        f"[bold]goal:[/bold] {report.goal or '(none)'} | steps={report.steps} | "
        f"api_calls={report.api_calls} | finished={report.finished} | stop={report.stop_reason}"
    )
    if report.actions:
        table = Table(title="actions")
        table.add_column("#", justify="right")
        table.add_column("action")
        table.add_column("params")
        table.add_column("ok")
        table.add_column("verification")
        for entry in report.actions:
            table.add_row(
                str(entry.get("step", "")),
                str(entry.get("action", "")),
                json.dumps(entry.get("params", {})),
                "[green]yes[/green]" if entry.get("ok") else "[red]no[/red]",
                str(entry.get("verification", "")),
            )
        console.print(table)
    for pause in report.pauses:
        console.print(f"[yellow]paused:[/yellow] {pause}")
    for error in report.errors:
        console.print(f"[red]error:[/red] {error}")


if __name__ == "__main__":
    raise SystemExit(main())
