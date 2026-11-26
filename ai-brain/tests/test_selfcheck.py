"""Integration test for the shared self-check used by CLI and scripts."""

from __future__ import annotations

import json
from pathlib import Path

from brain.selfcheck import all_passed, results_to_json, run_checks
from brain.config import load_settings


def test_offline_self_check_passes(workspace_root: Path) -> None:
    settings = load_settings(
        workspace_root=workspace_root,
        env_file=workspace_root / ".env.example",
        use_process_env=False,
        environ={},
    )
    results = run_checks(settings, live=False, deepseek=False)
    assert all_passed(results) is True

    names = {result.name for result in results}
    assert {
        "python-version",
        "project-layout",
        "config",
        "deepseek-defaults",
        "protocol-schema",
        "state-roundtrip",
        "action-models",
        "bridge-frame-routing",
        "state-compressor",
    } <= names

    skipped = {result.name for result in results if result.skipped}
    assert skipped == {"bridge-health", "deepseek-api"}

    compressed = next(result for result in results if result.name == "state-compressor")
    assert "GT tool" not in compressed.detail  # the detail stays short
    assert "42 blocks" in compressed.detail

    payload = json.loads(results_to_json(results))
    assert payload["ok"] is True
    assert len(payload["results"]) == len(results)
