"""CLI smoke tests: the offline self-check plus live commands against the mock bridge."""

from __future__ import annotations

import json

import pytest

from main import main as cli_main
from tests.helpers import ThreadedBridgeServer
from tests.mock_bridge import MockBridgeServer, MockHealthServer


def test_help_without_arguments(capsys):
    assert cli_main([]) == 0
    output = capsys.readouterr().out
    assert "--check" in output
    assert "--state" in output
    assert "--goal" in output


def test_check_json_is_machine_readable(capsys):
    assert cli_main(["--check", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert {entry["name"] for entry in payload["results"]} >= {
        "config",
        "protocol-schema",
        "state-compressor",
    }


def test_state_command_against_bridge(monkeypatch, capsys):
    server = MockBridgeServer(paused=False)
    with ThreadedBridgeServer(server):
        monkeypatch.setenv("BRIDGE_WS_URL", server.ws_url)
        monkeypatch.setenv("BRIDGE_HTTP_URL", server.http_url)

        assert cli_main(["--state"]) == 0
        text = capsys.readouterr().out
        assert "GTNH bridge state" in text
        assert "Crafting Table" in text
        assert "CURSOR: Oak Wood Planks" in text

        assert cli_main(["--state", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["inWorld"] is True
        assert payload["player"]["heldSlot"] == 3


def test_health_command_against_http_document(monkeypatch, capsys):
    health = MockHealthServer().start()
    try:
        monkeypatch.setenv("BRIDGE_HTTP_URL", health.base_url)
        assert cli_main(["--health", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "ok"
        assert payload["mod"] == "gtnhaibridge"
    finally:
        health.stop()


def test_set_paused_command(monkeypatch, capsys):
    from brain.schemas import PauseReason

    server = MockBridgeServer(paused=True, reason=PauseReason.INITIAL_SAFE_DEFAULT)
    with ThreadedBridgeServer(server):
        monkeypatch.setenv("BRIDGE_WS_URL", server.ws_url)
        monkeypatch.setenv("BRIDGE_HTTP_URL", server.http_url)
        assert cli_main(["--set-paused", "off", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["paused"] is False
        assert server.paused is False


def test_goal_dry_run_uses_the_heuristic_planner(monkeypatch, capsys):
    server = MockBridgeServer(paused=False)
    with ThreadedBridgeServer(server):
        monkeypatch.setenv("BRIDGE_WS_URL", server.ws_url)
        monkeypatch.setenv("BRIDGE_HTTP_URL", server.http_url)

        code = cli_main(
            ["--goal", "put the cursor item down", "--dry-run", "--json", "--interval", "0", "--max-steps", "2"]
        )
        report = json.loads(capsys.readouterr().out)

    # The heuristic closes the GUI first, then cannot make progress without a
    # target, so the loop ends with "planner proposed no action".
    assert report["actions"][0]["action"] == "close_gui"
    assert report["actions"][0]["ok"] is True
    assert code == 1
    assert report["stop_reason"] == "planner proposed no action"
    assert report["steps"] == 1


def test_unknown_bridge_returns_failure(monkeypatch, capsys):
    monkeypatch.setenv("BRIDGE_WS_URL", "ws://127.0.0.1:1/ws")
    monkeypatch.setenv("BRIDGE_HTTP_URL", "http://127.0.0.1:1")
    assert cli_main(["--state"]) == 1
    assert "bridge unreachable" in capsys.readouterr().out.lower()
