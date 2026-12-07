"""Self checks shared by ``main.py --check`` and ``scripts/self_check.py``.

The checks are layered so they are useful without a running Minecraft client:

1. project layout / pyproject dependencies,
2. resolved configuration (workspace ``.env`` discovery, DeepSeek defaults),
3. schema models against ``protocol/schema.json`` (enums, required fields,
   all ten action parameter models),
4. state snapshot round-trip + compressor quality (terrain merging, cursor item,
   GT tool durability, open container slots),
5. optional live probes: ``GET /health`` on the loopback bridge and the
   DeepSeek API.
"""

from __future__ import annotations

import asyncio
import json
import platform
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from rich.console import Console
from rich.table import Table

from .compressor import BlockKind, StateCompressor, classify_block, estimate_tokens
from .config import ConfigError, Settings, load_settings
from .samples import (
    error_response,
    hello_event,
    make_drop,
    make_hostile,
    make_item,
    ping_response,
    safety_pause_event,
    sample_not_in_world_dict,
    sample_state,
    sample_state_dict,
)
from .schemas import (
    ACTION_PARAM_MODELS,
    ActionName,
    BridgeEvent,
    BridgeRequest,
    BridgeResponse,
    Command,
    DropInfo,
    ErrorCode,
    EventName,
    HostileInfo,
    ItemInfo,
    OpenGuiInfo,
    PauseReason,
    QuestInfo,
    QuestProgress,
    StateSnapshot,
    build_action_request,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

REQUIRED_DEPENDENCIES = ("openai", "websockets", "pydantic", "python-dotenv", "rich")
REQUIRED_MODULES = (
    "config",
    "schemas",
    "bridge_client",
    "compressor",
    "planner",
    "monitor",
    "selfcheck",
    "samples",
)


@dataclass(slots=True)
class CheckResult:
    """One named check result."""

    name: str
    ok: bool
    detail: str = ""
    skipped: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "detail": self.detail,
            "skipped": self.skipped,
        }


def all_passed(results: Sequence[CheckResult]) -> bool:
    return all(result.ok or result.skipped for result in results)


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def _check_python_version() -> tuple[bool, str]:
    version = platform.python_version()
    ok = sys.version_info >= (3, 12)
    return ok, f"Python {version} ({'ok' if ok else 'requires 3.12+'})"


def _check_project_layout(settings: Settings) -> tuple[bool, str]:
    pyproject = PROJECT_ROOT / "pyproject.toml"
    if not pyproject.is_file():
        return False, f"missing {pyproject}"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = data.get("project", {})
    requires = str(project.get("requires-python", ""))
    dependencies = [str(dep).lower() for dep in project.get("dependencies", [])]
    missing = [dep for dep in REQUIRED_DEPENDENCIES if not any(dep in dep_name for dep_name in dependencies)]

    missing_modules = [name for name in REQUIRED_MODULES if not (PROJECT_ROOT / "brain" / f"{name}.py").is_file()]
    has_main = (PROJECT_ROOT / "main.py").is_file()
    has_skills_cli = (PROJECT_ROOT / "skills_cli.py").is_file()
    has_launcher = (PROJECT_ROOT.parent / "skills_cli.py").is_file()
    has_tests = (PROJECT_ROOT / "tests").is_dir()
    has_venv = (PROJECT_ROOT / ".venv" / "Scripts" / "python.exe").is_file() or (
        PROJECT_ROOT / ".venv" / "bin" / "python"
    ).is_file()

    problems: list[str] = []
    if ">=3.12" not in requires:
        problems.append(f"requires-python={requires!r}")
    if missing:
        problems.append(f"missing deps: {', '.join(missing)}")
    if missing_modules:
        problems.append(f"missing brain modules: {', '.join(missing_modules)}")
    if not has_main:
        problems.append("missing main.py")
    if not has_skills_cli:
        problems.append("missing ai-brain/skills_cli.py")
    if not has_launcher:
        problems.append("missing workspace skills_cli.py launcher")
    if problems:
        return False, "; ".join(problems)
    return True, (
        f"pyproject ok ({len(dependencies)} deps), modules ok, "
        f"venv={'yes' if has_venv else 'no'}, tests={'yes' if has_tests else 'no'}, "
        f"skills_cli={'yes' if has_skills_cli and has_launcher else 'no'}"
    )


def _check_config(settings: Settings) -> tuple[bool, str]:
    problems: list[str] = []
    if not (settings.workspace_root / "protocol" / "schema.json").is_file():
        problems.append(f"no protocol/schema.json under {settings.workspace_root}")
    if settings.env_file is None:
        problems.append("no .env / .env.example found")
    if not settings.bridge_ws_url.startswith(("ws://", "wss://")):
        problems.append(f"bad BRIDGE_WS_URL {settings.bridge_ws_url!r}")
    if not settings.bridge_http_url.startswith(("http://", "https://")):
        problems.append(f"bad BRIDGE_HTTP_URL {settings.bridge_http_url!r}")
    if settings.action_timeout_seconds <= 0:
        problems.append("ACTION_TIMEOUT_SECONDS must be > 0")
    if problems:
        return False, "; ".join(problems)
    key_state = "configured" if settings.is_api_key_configured() else "not configured (copy .env.example to .env)"
    return True, (
        f"env={settings.env_file.name if settings.env_file else 'none'}"
        f", ws={settings.bridge_ws_url}"
        f", model={settings.deepseek_model}, api key: {key_state}"
    )


def _check_deepseek_defaults() -> tuple[bool, str]:
    defaults = Settings(workspace_root=PROJECT_ROOT.parent)
    checks = {
        "base_url": defaults.deepseek_base_url == "https://api.deepseek.com",
        "model": defaults.deepseek_model == "deepseek-chat",
        "ws": defaults.bridge_ws_url == "ws://127.0.0.1:17710/ws",
        "http": defaults.bridge_http_url == "http://127.0.0.1:17710",
        "placeholder rejected": not Settings(
            workspace_root=PROJECT_ROOT.parent, deepseek_api_key="sk-replace-with-your-deepseek-api-key"
        ).is_api_key_configured(),
        "real key accepted": Settings(
            workspace_root=PROJECT_ROOT.parent, deepseek_api_key="sk-0123456789abcdef"
        ).is_api_key_configured(),
        "masked": "***" in Settings(
            workspace_root=PROJECT_ROOT.parent, deepseek_api_key="sk-0123456789abcdef"
        ).masked_api_key(),
    }
    failed = [name for name, ok in checks.items() if not ok]
    if failed:
        return False, f"failed: {', '.join(failed)}"
    return True, "https://api.deepseek.com / deepseek-chat / ws://127.0.0.1:17710/ws + key handling"


def _load_protocol_schema(settings: Settings) -> dict[str, Any]:
    path = settings.workspace_root / "protocol" / "schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _check_schema_parity(settings: Settings) -> tuple[bool, str]:
    schema = _load_protocol_schema(settings)
    definitions = schema["definitions"]
    messages = schema["messages"]

    expected_enums = {
        "PauseReason": {member.value for member in PauseReason},
        "action": {member.value for member in ActionName},
        "event": {member.value for member in EventName},
        "cmd": {member.value for member in Command},
        "error.code": {member.value for member in ErrorCode},
    }
    actual_enums = {
        "PauseReason": set(definitions["PauseReason"]["enum"]),
        "action": set(messages["clientToServer"]["properties"]["action"]["enum"]),
        "event": set(messages["serverToClientEvent"]["properties"]["event"]["enum"]),
        "cmd": set(messages["clientToServer"]["properties"]["cmd"]["enum"]),
        "error.code": set(
            messages["serverToClientResponse"]["properties"]["error"]["properties"]["code"]["enum"]
        ),
    }
    problems = [
        f"{name}: model={sorted(expected_enums[name])} schema={sorted(actual_enums[name])}"
        for name in expected_enums
        if expected_enums[name] != actual_enums[name]
    ]

    required_pairs = {
        "StateSnapshot": (StateSnapshot, definitions["StateSnapshot"]["required"]),
        "ItemInfo": (ItemInfo, definitions["ItemInfo"]["required"]),
        "OpenGuiInfo": (OpenGuiInfo, definitions["OpenGuiInfo"]["required"]),
        "QuestInfo": (QuestInfo, definitions["QuestInfo"]["required"]),
        "QuestProgress": (QuestProgress, definitions["QuestProgress"]["required"]),
        "response": (BridgeResponse, messages["serverToClientResponse"]["required"]),
        "event": (BridgeEvent, messages["serverToClientEvent"]["required"]),
        "request": (BridgeRequest, messages["clientToServer"]["required"]),
    }
    for name, (model, schema_required) in required_pairs.items():
        model_required = {
            (field.alias or field_name)
            for field_name, field in model.model_fields.items()
            if field.is_required()
        }
        # 'type' is a const protocol discriminator: the models default it but the
        # schema still lists it as required, so it is compared separately.
        expected_required = set(schema_required) - {"type"}
        model_required -= {"type"}
        if model_required != expected_required:
            problems.append(
                f"{name} required mismatch: model={sorted(model_required)} schema={sorted(expected_required)}"
            )

    missing_actions = {member.value for member in ActionName} - set(ACTION_PARAM_MODELS)
    if missing_actions:
        problems.append(f"no params model for: {', '.join(sorted(missing_actions))}")

    if problems:
        return False, "; ".join(problems)
    return True, f"schema v{schema.get('version')} — enums and required fields match ({len(ActionName)} actions)"


def _check_state_roundtrip() -> tuple[bool, str]:
    payload = sample_state_dict()
    snapshot = StateSnapshot.model_validate(payload)
    dumped = snapshot.model_dump(mode="json", by_alias=True, exclude_none=True)
    problems: list[str] = []
    for key in ("inWorld", "tick", "paused", "pauseReason"):
        if key not in dumped:
            problems.append(f"missing {key}")
    if dumped["player"]["heldSlot"] != payload["player"]["heldSlot"]:
        problems.append("heldSlot mismatch")
    if dumped["inventory"]["cursorItem"]["item"] != "minecraft:planks":
        problems.append("cursorItem lost")
    if not dumped["openGui"]["containerSlots"]:
        problems.append("containerSlots lost")
    if len(dumped["nearbyBlocks"]) != len(payload["nearbyBlocks"]):
        problems.append("nearbyBlocks truncated")

    empty = StateSnapshot.model_validate(sample_not_in_world_dict())
    if empty.in_world or empty.player is not None:
        problems.append("not-in-world snapshot accepted invalid data")
    if empty.nearby_drops or empty.nearby_hostiles:
        problems.append("not-in-world snapshot invented drops/hostiles")

    # 1.1.0: drops and hostiles must parse and survive a round-trip.
    payload["nearbyDrops"] = [
        make_drop(7, (1.0, 64.0, 2.0), 1.4, make_item("minecraft:apple", 0, 1, "Apple", is_food=True, food_heal=4))
    ]
    payload["nearbyHostiles"] = [make_hostile(9, "Zombie", (4.0, 64.0, 4.0), dist=5.6, health=18.0)]
    enriched = StateSnapshot.model_validate(payload)
    if not isinstance(enriched.nearby_drops[0], DropInfo) or enriched.nearby_drops[0].item is None:
        problems.append("nearbyDrops parse failed")
    if not isinstance(enriched.nearby_hostiles[0], HostileInfo):
        problems.append("nearbyHostiles parse failed")
    enriched_dump = enriched.model_dump(mode="json", by_alias=True, exclude_none=True)
    if "nearbyDrops" not in enriched_dump or "nearbyHostiles" not in enriched_dump:
        problems.append("nearbyDrops/nearbyHostiles lost in round-trip")
    if not enriched.nearby_drops[0].item.is_food or enriched.nearby_drops[0].item.food_heal != 4:
        problems.append("food flags lost")

    raw_event = BridgeEvent.model_validate(hello_event())
    if raw_event.event is not EventName.BRIDGE_HELLO:
        problems.append("hello event parse failed")
    raw_response = BridgeResponse.model_validate(error_response("req-1", "AI_PAUSED", "paused"))
    if raw_response.ok or raw_response.error_code is not ErrorCode.AI_PAUSED:
        problems.append("error response parse failed")
    if problems:
        return False, "; ".join(problems)
    return True, (
        f"round-trip ok ({len(dumped['nearbyBlocks'])} blocks, "
        f"{len(dumped['inventory']['slots'])} slots, cursor + container preserved)"
    )


def _check_action_models() -> tuple[bool, str]:
    examples: dict[ActionName, dict[str, Any]] = {
        ActionName.LOOK_AT: {"pos": [1.0, 64.0, 2.0]},
        ActionName.MOVE_STEP: {"direction": "forward", "ticks": 5},
        ActionName.SELECT_HOTBAR: {"slot": 3},
        ActionName.MINE_BLOCK: {"pos": [1, 64, 2], "maxTicks": 40},
        ActionName.INTERACT_BLOCK: {"pos": [1, 64, 2], "side": 2},
        ActionName.USE_ITEM: {"ticks": 2},
        ActionName.WINDOW_CLICK: {"slot": 1, "button": 0, "mode": 0},
        ActionName.WINDOW_CLICK_BATCH: {"clicks": [{"slot": 1, "button": 0}], "delayTicks": 1},
        ActionName.OPEN_INVENTORY: {},
        ActionName.CLOSE_GUI: {},
        ActionName.SCREENSHOT: {"maxDimension": 1280},
        ActionName.GUI_CLICK: {"x": 0.5, "y": 0.5, "normalized": True},
        ActionName.ATTACK_ENTITY: {"maxRange": 4.0},
        ActionName.QUEST_ACTION: {"op": "claim", "questId": "AAAAAAAAAAAAAAAAAAAAAA=="},
        ActionName.SEND_CHAT: {"message": "/home"},
        ActionName.SET_FLIGHT: {"flying": True},
        ActionName.OC_INPUT: {"text": "ls", "enter": True},
        ActionName.STOP_ALL: {"reason": "self-check"},
    }
    problems: list[str] = []
    for action in ActionName:
        model = ACTION_PARAM_MODELS.get(action)
        if model is None:
            problems.append(f"{action.value}: no model")
            continue
        try:
            request = build_action_request(f"self-{action.value}", action, examples[action])
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{action.value}: {exc}")
            continue
        wire = request.model_dump(mode="json", by_alias=True, exclude_none=True)
        if wire["type"] != "request" or wire["cmd"] != "action" or wire["action"] != action.value:
            problems.append(f"{action.value}: bad wire document")

    # Invalid parameters must be rejected.
    for action, params in (
        (ActionName.SELECT_HOTBAR, {"slot": 9}),
        (ActionName.LOOK_AT, {}),
        (ActionName.WINDOW_CLICK_BATCH, {"clicks": []}),
    ):
        try:
            build_action_request("bad", action, params)
        except Exception:  # noqa: BLE001 - expected
            continue
        problems.append(f"{action.value}: invalid params were accepted")
    if problems:
        return False, "; ".join(problems)
    return True, f"all {len(ActionName)} action models validate and serialise (invalid params rejected)"


def _check_event_routing() -> tuple[bool, str]:
    """Offline check that event frames are not mistaken for responses."""

    from .bridge_client import BridgeClient
    from .samples import manual_override_event

    client = BridgeClient(ws_url="ws://127.0.0.1:1/ws")
    events: list[BridgeEvent] = []
    client.add_event_listener(events.append)

    hello = client.handle_frame(json.dumps(hello_event()))
    if not isinstance(hello, BridgeEvent) or not client.hello_received:
        return False, "BRIDGE_HELLO was not recognised as an event frame"
    if not client.paused or client.pause_reason is not PauseReason.INITIAL_SAFE_DEFAULT:
        return False, "BRIDGE_HELLO did not sync the pause mirror"

    safety = client.handle_frame(json.dumps(safety_pause_event()))
    if not isinstance(safety, BridgeEvent) or safety.event is not EventName.SAFETY_AUTO_PAUSED:
        return False, "SAFETY_AUTO_PAUSED was not recognised"
    if client.pause_reason is not PauseReason.PLAYER_DIED:
        return False, "SAFETY_AUTO_PAUSED did not update pauseReason"

    client.handle_frame(json.dumps(manual_override_event(False)))
    if client.paused:
        return False, "resume event did not clear the pause mirror"

    response = client.handle_frame(json.dumps(ping_response("self-check")))
    if not isinstance(response, BridgeResponse) or response.req_id != "self-check":
        return False, "response frame was not parsed as a response"
    if client.stats.orphan_responses != 1:
        return False, "response frames must be routed by reqId, not broadcast as events"
    if len(events) != 3:
        return False, f"expected 3 dispatched events, got {len(events)}"
    return True, (
        "BRIDGE_HELLO / SAFETY_AUTO_PAUSED / MANUAL_OVERRIDE_CHANGED routed as events, "
        "reqId responses routed separately"
    )


def _check_compressor() -> tuple[bool, str]:
    snapshot = sample_state()
    compressor = StateCompressor()
    text = compressor.compress(snapshot, goal="craft a wooden pickaxe")
    summary = compressor.summarize(snapshot)
    raw_json = json.dumps(snapshot.model_dump(mode="json", by_alias=True, exclude_none=True))
    raw_tokens = estimate_tokens(raw_json)
    compressed_tokens = estimate_tokens(text)

    expectations = {
        "crafting table kept": "Crafting Table [minecraft:crafting_table:0]" in text,
        "GT machine kept": "Basic Macerator" in text,
        "terrain merged": "terrain merged: stone x20, dirt x12" in text,
        "terrain collapsed": "[minecraft:stone:0]" not in text,
        "cursor highlighted": "CURSOR: Oak Wood Planks" in text,
        "GT durability (held, 50%)": "GT tool 50.0%" in text,
        "GT durability (wrench, 62%)": "GT tool 62.0%" in text,
        "durability material": "material=Bronze" in text,
        "container slots": "class=net.minecraft.client.gui.inventory.GuiCrafting" in text,
        "container content": "[1] Oak Wood Planks" in text,
        "drops section": "## Nearby drops (EntityItem)" in text and "Stick (minecraft:stick:0 x2)" in text,
        "hostiles section": "## Hostiles (safety)" in text,
        "day phase": "phase=DAY" in text,
        "token reduction": compressed_tokens < raw_tokens,
        "terrain count": summary["nearby"]["terrain_total"] == 38,
        "interactive count": len(summary["nearby"]["interactive"]) == 3,
        "block classification": classify_block("minecraft:stone") is BlockKind.TERRAIN
        and classify_block("minecraft:crafting_table") is BlockKind.INTERACTIVE
        and classify_block("gregtech:gt.blockmachines") is BlockKind.INTERACTIVE
        and classify_block("chisel:marble") is BlockKind.OTHER,
    }
    failed = [name for name, ok in expectations.items() if not ok]
    if failed:
        return False, f"failed: {', '.join(failed)}"
    return True, (
        f"{summary['nearby']['total']} blocks -> {len(text)} chars "
        f"(~{compressed_tokens} vs ~{raw_tokens} raw tokens), cursor/durability/container highlighted"
    )


# ---------------------------------------------------------------------------
# Optional live probes
# ---------------------------------------------------------------------------


def _check_bridge_health(settings: Settings, *, timeout: float = 3.0) -> tuple[bool, str]:
    from .bridge_client import BridgeClient

    url = f"{settings.bridge_http_url}/health"
    try:
        payload = BridgeClient.probe_http(url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return False, f"{url} unreachable: {exc}"
    return True, (
        f"status={payload.get('status')} paused={payload.get('paused')}"
        f" pauseReason={payload.get('pauseReason')} tick={payload.get('tick')}"
        f" wsClients={payload.get('wsClients')}"
    )


async def probe_deepseek(settings: Settings, *, timeout: float = 15.0) -> tuple[bool, str]:
    """Ping the DeepSeek API (``GET /models``) with the configured key."""

    try:
        settings.require_api_key()
    except ConfigError as exc:
        return False, str(exc)
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:  # pragma: no cover - dependency is declared
        return False, f"openai package missing: {exc}"

    client = AsyncOpenAI(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        timeout=timeout,
    )
    try:
        models = await client.models.list()
        identifiers = [getattr(model, "id", "?") for model in getattr(models, "data", [])][:5]
        suffix = f" (e.g. {', '.join(identifiers)})" if identifiers else ""
        return True, f"reachable at {settings.deepseek_base_url}, model={settings.deepseek_model}{suffix}"
    except Exception as exc:  # noqa: BLE001
        return False, f"DeepSeek unreachable at {settings.deepseek_base_url}: {exc}"
    finally:
        with_close = getattr(client, "close", None)
        if with_close is not None:
            try:
                await with_close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run_checks(
    settings: Settings | None = None,
    *,
    live: bool = False,
    deepseek: bool = False,
    workspace_root: str | Path | None = None,
) -> list[CheckResult]:
    """Run every check and return the collected results."""

    results: list[CheckResult] = []

    def run(name: str, fn: Callable[[], tuple[bool, str]]) -> None:
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a crashed check is a failed check
            results.append(CheckResult(name, False, f"{type(exc).__name__}: {exc}"))
            return
        results.append(CheckResult(name, bool(ok), detail))

    resolved = settings
    if resolved is None:
        try:
            resolved = load_settings(workspace_root=workspace_root)
        except ConfigError as exc:
            results.append(CheckResult("config", False, str(exc)))
            return results

    run("python-version", _check_python_version)
    run("project-layout", lambda: _check_project_layout(resolved))
    run("config", lambda: _check_config(resolved))
    run("deepseek-defaults", _check_deepseek_defaults)
    run("protocol-schema", lambda: _check_schema_parity(resolved))
    run("state-roundtrip", _check_state_roundtrip)
    run("action-models", _check_action_models)
    run("bridge-frame-routing", _check_event_routing)
    run("state-compressor", _check_compressor)

    if live:
        run("bridge-health", lambda: _check_bridge_health(resolved))
    else:
        results.append(
            CheckResult("bridge-health", True, "skipped (use --live to probe the local client mod)", skipped=True)
        )

    if deepseek:
        ok, detail = asyncio.run(probe_deepseek(resolved))
        results.append(CheckResult("deepseek-api", ok, detail))
    else:
        results.append(
            CheckResult("deepseek-api", True, "skipped (use --deepseek to call the DeepSeek API)", skipped=True)
        )
    return results


def results_to_json(results: Sequence[CheckResult]) -> str:
    return json.dumps(
        {
            "ok": all_passed(results),
            "results": [result.as_dict() for result in results],
        },
        indent=2,
        ensure_ascii=False,
    )


def print_results(results: Sequence[CheckResult], console: Console | None = None) -> None:
    """Pretty print the self check table with ``rich``."""

    console = console or Console()
    table = Table(title="GTNH AI brain self-check", show_lines=False, expand=True)
    table.add_column("check", style="cyan", no_wrap=True)
    table.add_column("result", no_wrap=True)
    table.add_column("detail", overflow="fold")
    for result in results:
        if result.skipped:
            status, style = "SKIP", "yellow"
        elif result.ok:
            status, style = "PASS", "green"
        else:
            status, style = "FAIL", "red"
        table.add_row(result.name, f"[{style}]{status}[/{style}]", result.detail)
    console.print(table)
    if all_passed(results):
        console.print("[green]self-check: OK[/green]")
    else:
        failed = [result.name for result in results if not result.ok and not result.skipped]
        console.print(f"[red]self-check: FAILED ({', '.join(failed)})[/red]")


__all__ = [
    "CheckResult",
    "PROJECT_ROOT",
    "all_passed",
    "print_results",
    "probe_deepseek",
    "results_to_json",
    "run_checks",
]
