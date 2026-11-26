"""Pytest fixtures for the GTNH AI brain test suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:  # pragma: no cover - import bootstrap
    sys.path.insert(0, str(PROJECT_ROOT))

from brain.config import find_workspace_root  # noqa: E402
from brain.samples import sample_state  # noqa: E402


@pytest.fixture(scope="session")
def project_root() -> Path:
    return PROJECT_ROOT


@pytest.fixture(scope="session")
def workspace_root() -> Path:
    return find_workspace_root()


@pytest.fixture(scope="session")
def protocol_schema(workspace_root: Path) -> dict:
    import json

    return json.loads((workspace_root / "protocol" / "schema.json").read_text(encoding="utf-8"))


@pytest.fixture()
def state():
    return sample_state()
