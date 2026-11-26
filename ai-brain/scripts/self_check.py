#!/usr/bin/env python3
"""Offline (and optional live) self check for the GTNH AI brain.

Usage::

    python scripts/self_check.py                 # offline: config, schema, action models, compressor
    python scripts/self_check.py --live          # + probe the local client mod GET /health
    python scripts/self_check.py --deepseek      # + call the DeepSeek API with DEEPSEEK_API_KEY
    python scripts/self_check.py --json          # machine readable output

Exit code 0 means every enabled check passed (skipped checks do not fail).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from brain.config import ConfigError, load_settings  # noqa: E402
from brain.selfcheck import (  # noqa: E402
    all_passed,
    print_results,
    results_to_json,
    run_checks,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="self_check.py",
        description="Validate the GTNH AI brain without (or with) a running Minecraft client.",
    )
    parser.add_argument("--live", action="store_true", help="probe the loopback bridge GET /health")
    parser.add_argument("--deepseek", action="store_true", help="call the DeepSeek API (models.list)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    parser.add_argument("--workspace", type=Path, default=None, help="override the workspace root")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(workspace_root=args.workspace)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    results = run_checks(settings, live=args.live, deepseek=args.deepseek)
    if args.json:
        print(results_to_json(results))
    else:
        print_results(results)
    return 0 if all_passed(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
