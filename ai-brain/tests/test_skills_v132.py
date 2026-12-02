"""Unit tests for v1.3.2 infrastructure upgrades in skills_cli and schemas."""

from __future__ import annotations

import asyncio
import math
import sys
from pathlib import Path
from typing import Any

import pytest

AI_BRAIN_ROOT = Path(__file__).resolve().parent.parent
if str(AI_BRAIN_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_BRAIN_ROOT))

import skills_cli  # noqa: E402
from brain.samples import make_block, make_drop, make_item  # noqa: E402
from brain.schemas import (  # noqa: E402
    PauseReason,
    SendChatParams,
    parse_state_snapshot,
)
from tests.fake_skills import FakeSkillClient, skill_state_dict  # noqa: E402


def _corridor_blocks(px: int = 0, py: int = 40, pz: int = 0) -> list[dict[str, Any]]:
    """Build a 1-wide underground tunnel along +X with a +1 Y step at x=2 and tallgrass."""

    blocks: list[dict[str, Any]] = []
    for x in range(px - 1, px + 7):
        floor_y = py - 1 if x < px + 2 else py
        dist = round(math.dist((px + 0.5, py + 0.5, pz + 0.5), (x + 0.5, floor_y + 0.5, pz + 0.5)), 2)
        blocks.append(make_block("minecraft:stone", 0, "Stone", (x, floor_y, pz), dist, solid=True))
        for z_side in (pz - 1, pz + 1):
            for dy in (0, 1, 2):
                d_wall = round(
                    math.dist((px + 0.5, py + 0.5, pz + 0.5), (x + 0.5, py + dy + 0.5, z_side + 0.5)),
                    2,
                )
                blocks.append(
                    make_block("minecraft:stone", 0, "Stone", (x, py + dy, z_side), d_wall, solid=True)
                )
        d_ceil = round(math.dist((px + 0.5, py + 0.5, pz + 0.5), (x + 0.5, py + 3.5, pz + 0.5)), 2)
        blocks.append(make_block("minecraft:stone", 0, "Stone", (x, py + 3, pz), d_ceil, solid=True))
    blocks.append(
        make_block("minecraft:tallgrass", 1, "Grass", (px + 1, py, pz), 1.0, solid=False)
    )
    return blocks


def test_narrow_corridor_detection_and_axis_escape() -> None:
    blocks = _corridor_blocks(0, 40, 0)
    # Minecraft 1.7.10 reports player eye Y = feet_y + 1.62
    raw = skill_state_dict(pos=(0.5, 41.62, 0.5), blocks=blocks)
    client = FakeSkillClient(raw)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))
    snap = parse_state_snapshot(raw)

    assert skills._is_narrow_corridor(snap, snap.player, (4.5, 41.0, 0.5))
    escape = skills._corridor_axis_escape(snap, snap.player, (4.5, 41.0, 0.5))
    assert escape is not None
    assert escape[0] == "step"

    step_raw = skill_state_dict(pos=(1.5, 41.62, 0.5), blocks=blocks)
    step_snap = parse_state_snapshot(step_raw)
    escape_up = skills._corridor_axis_escape(step_snap, step_snap.player, (4.5, 41.0, 0.5))
    assert escape_up is not None
    assert escape_up[0] == "jump"


def test_goto_succeeds_in_narrow_stair_corridor_with_tallgrass() -> None:
    blocks = _corridor_blocks(0, 40, 0)
    raw = skill_state_dict(pos=(0.5, 41.62, 0.5), blocks=blocks)
    client = FakeSkillClient(raw, speed=0.8)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    result = asyncio.run(skills.goto(4.5, 41.0, 0.5, range_=1.2, max_iterations=40))
    assert result["ok"] is True
    assert client.state["player"]["pos"][0] >= 3.0


def test_collect_drops_filters_large_vertical_dy_and_caps_total_timeout() -> None:
    far_vertical_drop = make_drop(
        101,
        (1.5, 52.0, 0.5),
        10.5,
        make_item("minecraft:cobblestone", 0, 4, "Cobblestone"),
    )
    reachable_drop = make_drop(
        102,
        (4.5, 62.0, 0.5),
        4.0,
        make_item("minecraft:iron_ore", 0, 2, "Iron Ore"),
    )
    floor = [
        make_block("minecraft:stone", 0, "Stone", (x, 61, 0), float(x) + 1.0, solid=True)
        for x in range(-1, 6)
    ]
    raw = skill_state_dict(
        pos=(0.5, 63.62, 0.5),
        blocks=floor,
        drops=[far_vertical_drop, reachable_drop],
    )
    client = FakeSkillClient(raw, stuck=True)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    parsed = parse_state_snapshot(client.state)
    collected = asyncio.run(
        skills._collect_drops(
            parsed,
            max_radius=16.0,
            all_items=True,
            max_dy=3.5,
            per_drop_timeout=0.35,
            total_timeout=0.5,
            max_drops=3,
        )
    )
    assert collected == []
    assert any(a.action == "move_step" for a in client.actions)


def test_chat_skill_and_send_chat_params_validation() -> None:
    params = SendChatParams(message="/home")
    assert params.to_params() == {"message": "/home"}

    with pytest.raises(ValueError):
        SendChatParams(message="   ")
    with pytest.raises(ValueError):
        SendChatParams(message="hello\n/op me")

    raw = skill_state_dict(pos=(10.5, 63.62, -4.5))
    client = FakeSkillClient(raw)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    parser = skills_cli.build_parser()
    args = parser.parse_args(["chat", "/home", "--json"])
    exit_code = asyncio.run(skills_cli.run_command(args, skills))
    assert exit_code == 0
    assert client.sent_chats == ["/home"]


def test_recipe_skill_works_while_paused_and_renders_nei_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = skill_state_dict(
        pos=(10.5, 63.62, -4.5),
        paused=True,
        pause_reason=PauseReason.USER_HOTKEY_F8,
    )
    client = FakeSkillClient(raw)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    parser = skills_cli.build_parser()
    args = parser.parse_args(["recipe", "minecraft:chest"])
    exit_code = asyncio.run(skills_cli.run_command(args, skills))
    assert exit_code == 0

    captured = capsys.readouterr().out
    assert "NEI Recipe Query" in captured
    assert "craft_grid:" in captured
    assert "Shaped Crafting" in captured

    json_payload = asyncio.run(skills.recipe("minecraft:chest", as_json=True))
    assert isinstance(json_payload, dict)
    assert json_payload["ok"] is True
    assert json_payload["source"] == "nei"


def test_split_storage_slots_respects_modular_ui_ownership_and_excludes_phantom() -> None:
    raw = skill_state_dict(pos=(10.5, 63.62, -4.5))
    raw["openGui"] = {
        "isOpen": True,
        "windowId": 7,
        "guiClass": "com.gtnewhorizons.modularui.common.internal.wrapper.ModularGui",
        "guiType": "gt_modular_ui",
        "containerSlots": [
            {
                "slotNumber": 0,
                "isPlayerInventory": False,
                "isPhantom": True,
                "slotGroup": "phantom_config",
                "item": None,
            },
            {
                "slotNumber": 1,
                "isPlayerInventory": False,
                "isPhantom": False,
                "slotGroup": "input_slots",
                "item": None,
            },
            {
                "slotNumber": 2,
                "isPlayerInventory": True,
                "isPhantom": False,
                "slotGroup": "player_inventory",
                "item": None,
            },
            {
                "slotNumber": 3,
                "isPlayerInventory": True,
                "isPhantom": False,
                "slotGroup": "player_hotbar",
                "item": None,
            },
        ],
    }
    snap = parse_state_snapshot(raw)
    storage, player = skills_cli.Skills._split_storage_slots(snap.open_gui)
    assert [s.slot_number for s in storage] == [1]
    assert [s.slot_number for s in player] == [2, 3]


def test_help_text_includes_v132_commands_and_nei_rule() -> None:
    text = skills_cli.render_help_text()
    assert "recipe <query>" in text
    assert 'chat "<text_or_/cmd>"' in text
    assert "isPlayerInventory" in text
    assert "isPhantom" in text
    assert "yRadius" in text
