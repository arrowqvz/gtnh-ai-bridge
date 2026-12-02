"""Tests for GTNH AI Bridge v1.3.0 upgrades across skills_cli and quest_cli."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import quest_cli
import skills_cli
from brain.samples import make_block, make_drop, make_hostile, make_item
from tests.fake_skills import FakeSkillClient, default_inventory, ground_blocks, skill_state_dict, wood_blocks
from tests.helpers import run_async


async def _no_sleep(delay: float) -> None:
    return None


def make_skills(client: FakeSkillClient, **kwargs) -> skills_cli.Skills:
    kwargs.setdefault("sleep", _no_sleep)
    kwargs.setdefault("drop_delay", 0.0)
    return skills_cli.Skills(client, **kwargs)


def run(coroutine):
    return run_async(coroutine)


def test_help_runs_offline_and_covers_commands(capsys):
    assert skills_cli.main(["help"]) == 0
    out = capsys.readouterr().out
    assert "screenshot" in out
    assert "chop_tree" in out
    assert "gather_block" in out
    assert "quest_cli.py" in out

    assert skills_cli.main(["help", "macro"]) == 0
    assert "macro" in capsys.readouterr().out


def test_screenshot_generates_unique_files_and_surfaces_duplicate_warning(tmp_path, monkeypatch):
    shots_dir = tmp_path / "shots"
    latest = tmp_path / "latest_view.png"
    monkeypatch.setattr(skills_cli, "DEFAULT_SCREENSHOT_DIR", shots_dir)
    monkeypatch.setattr(skills_cli, "DEFAULT_SCREENSHOT_PATH", latest)

    client = FakeSkillClient(skill_state_dict())
    skills = make_skills(client)

    first = run(skills.screenshot(as_json=True))
    second = run(skills.screenshot(as_json=True))

    assert first["path"] != second["path"]
    assert Path(first["path"]).is_file()
    assert Path(second["path"]).is_file()
    assert latest.is_file()
    assert second["frameSeq"] == 2
    assert second["identicalToPrevious"] is True

    text = run(skills.screenshot(as_json=False))
    assert "identical to previous frame" in text


def test_scan_passes_block_filter_to_bridge():
    blocks = ground_blocks() + [
        make_block("minecraft:gravel", 0, "Gravel", (11, 62, -3), 1.4, solid=True),
        make_block("minecraft:clay", 0, "Clay", (12, 62, -3), 2.1, solid=True),
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks))
    payload = run(make_skills(client).scan("gravel,clay", radius=24, as_json=True))
    assert payload["count"] == 2
    assert {b["block"] for b in payload["blocks"]} == {"minecraft:gravel", "minecraft:clay"}


def test_choose_best_tool_and_mine_never_uses_food():
    inv = default_inventory()
    # Put food in heldSlot 0 and two pickaxes in main inventory
    inv[0] = make_item("minecraft:apple", 0, 3, "Apple", slot=0, is_food=True, food_heal=4)
    inv[22] = make_item("minecraft:stone_pickaxe", 0, 1, "Stone Pickaxe", slot=22, damage=5, max_damage=131)
    inv[22]["toolClasses"] = ["pickaxe"]
    inv[22]["harvestLevels"] = {"pickaxe": 1}
    inv[23] = make_item("minecraft:diamond_pickaxe", 0, 1, "Diamond Pickaxe", slot=23, damage=5, max_damage=1561)
    inv[23]["toolClasses"] = ["pickaxe"]
    inv[23]["harvestLevels"] = {"pickaxe": 3}

    blocks = ground_blocks() + [
        make_block("minecraft:stone", 0, "Stone", (11, 62, -4), 1.4, solid=True),
        make_block("minecraft:sponge", 0, "Sponge", (12, 62, -4), 1.9, solid=True),
    ]
    blocks[-2]["harvestTool"] = "pickaxe"

    client = FakeSkillClient(skill_state_dict(blocks=blocks, inventory=inv, held_slot=0))
    skills = make_skills(client)

    res = run(skills.mine(11, 62, -4))
    assert res["auto_tool"] == "pickaxe"
    held_after = client.player_items[client.state["player"]["heldSlot"]]
    assert held_after["item"] == "minecraft:diamond_pickaxe"

    # Reset held slot back to Apple (slot 0) and mine sponge (no tool class) -> must switch off food!
    client.state["player"]["heldSlot"] = 0
    run(skills.mine(12, 62, -4))
    assert client.state["player"]["heldSlot"] != 0


def test_craft_sticks_prefers_single_wood_variant():
    inv = {
        0: make_item("minecraft:planks", 0, 1, "Oak Wood Planks", slot=0),
        10: make_item("minecraft:planks", 1, 4, "Spruce Wood Planks", slot=10),
    }
    output = make_item("minecraft:stick", 0, 4, "Stick")
    client = FakeSkillClient(skill_state_dict(inventory=inv), craft_output=output)
    result = run(make_skills(client).craft("sticks", station="inventory"))
    assert result["ok"] is True
    # Slot 0 Oak planks (count=1) must remain untouched; Spruce planks (count=4) supplied both slots!
    assert client.player_items[0]["count"] == 1
    assert client.player_items[10]["count"] == 2


def test_goto_truncated_scan_no_false_cliff_and_long_distance_sprint_with_foliage_escape():
    # Minimal sparse floor + truncated flag -> should NOT fail with HAZARD_DROP_OR_LAVA
    blocks = [
        make_block("minecraft:grass", 0, "Grass Block", (10, 61, -4), 1.0, tier=2, tier_name="TERRAIN", solid=True),
        make_block("minecraft:leaves", 0, "Oak Leaves", (11, 62, -4), 1.2, tier=2, tier_name="TERRAIN", solid=True),
    ]
    state = skill_state_dict(pos=(10.5, 63.62, -3.5), food=16, blocks=blocks)
    state["nearbyBlocksTruncated"] = True
    state["nearbyBlocksTotalFound"] = 2000

    client = FakeSkillClient(state, speed=2.0)
    res = run(make_skills(client).goto(25, 62, -4, range_=3.5, timeout=10.0))
    assert res["ok"] is True
    forwards = [a for a in client.find("move_step") if a.params.get("direction") == "forward"]
    assert any(a.params.get("sprint") is True for a in forwards)
    assert "jump" not in [a.params.get("direction") for a in client.find("move_step")]


def test_chop_tree_tall_overhead_uses_scaffolds_tears_down_and_protects_terrain():
    # 8-block tall trunk: y=62..69 with cobblestone scaffold in inventory
    blocks = ground_blocks() + wood_blocks(trunk=(14, 62, -4), height=8)
    inv = default_inventory()
    client = FakeSkillClient(skill_state_dict(blocks=blocks, inventory=inv), speed=2.0)
    result = run(make_skills(client).chop_tree(max_logs=16, radius=24))

    assert result["logs_felled"] == 8
    assert result["scaffolds_used"] >= 1
    # All grass/dirt blocks MUST remain untouched (never mined during chop_tree!)
    for mined_pos in client.mined:
        # Only logs at x=14 or temporary scaffolds placed above 62 should be mined
        assert mined_pos[1] >= 62
    grass_blocks = [b for b in client.state["nearbyBlocks"] if b["block"] == "minecraft:grass"]
    assert len(grass_blocks) == len(ground_blocks())


def test_gather_block_pickup_retreat_attack_gui_triggers_macro_and_summarize(tmp_path):
    blocks = ground_blocks() + [
        make_block("minecraft:gravel", 0, "Gravel", (11, 62, -4), 1.4, solid=True),
        make_block("minecraft:gravel", 0, "Gravel", (12, 62, -4), 2.1, solid=True),
        make_block("minecraft:crafting_table", 0, "Crafting Table", (10, 62, -3), 1.0, tier=0, tier_name="INTERACTIVE", solid=True),
    ]
    drops = [
        make_drop(1, (11.5, 62.5, -3.5), 1.0, make_item("minecraft:flint", 0, 1, "Flint")),
    ]
    hostiles = [make_hostile(7, "Zombie", (12.0, 62.0, -4.0), dist=2.5, health=18.0)]
    inv = default_inventory()
    inv[5] = make_item("minecraft:iron_sword", 0, 1, "Iron Sword", slot=5, damage=1, max_damage=250)
    state = skill_state_dict(food=12, blocks=blocks, drops=drops, hostiles=hostiles, inventory=inv)
    client = FakeSkillClient(state, speed=2.0)
    skills = make_skills(client)

    gb = run(skills.gather_block("gravel", target=2, radius=16))
    assert gb["mined"] == 2

    pk = run(skills.pickup(radius=12.0))
    assert pk["count"] == 1

    att = run(skills.attack())
    assert att["entityName"] == "Zombie"
    assert att["weapon"] == "Iron Sword"

    ret = run(skills.retreat(eat_food=True, target_food=16))
    assert ret["ok"] is True

    gclick = run(skills.gui_click(x=0.5, y=0.5, normalized=True))
    assert gclick["ok"] is True

    tr = run(skills.triggers(ack=True))
    assert tr["triggers"][0]["text"] == "collect gravel"
    assert client.pending_triggers == []

    # Macro persistence + run
    macro_file = tmp_path / "custom_skills.json"
    skills_cli.save_macro_entry(
        "prep",
        [{"command": "equip", "args": {"query": "pickaxe"}}],
        description="equip pick",
        path=macro_file,
    )
    loaded = skills_cli.load_macros(macro_file)
    assert "prep" in loaded
    mres = run(skills.run_macro_steps(loaded["prep"]["steps"]))
    assert mres["steps_executed"] == 1
    assert skills_cli.delete_macro_entry("prep", path=macro_file) is True

    # Auto memory summarize
    mem_file = tmp_path / "AGENT_MEMORY.md"
    sres = run(skills.summarize(milestone="Stone Age", next_step="Craft furnace", memory_path=mem_file))
    assert sres["ok"] is True
    mem_text = mem_file.read_text(encoding="utf-8")
    assert "Stone Age" in mem_text
    assert "Craft furnace" in mem_text
    assert "Crafting Table" in mem_text


def test_quest_cli_check_and_claim_subcommands(tmp_path):
    from tests.test_quest_cli import CHAPTERS, QUEST_FIXTURES, write_json

    inst = tmp_path / "GTNH 2.9.2"
    db_root = inst / "config" / "betterquesting" / "DefaultQuests"
    order = []
    for high, low, slug, name_en, _zh in CHAPTERS:
        folder = f"{slug}-{quest_cli.encode_uuid_padded(high, low)}"
        order.append(f"{folder}: {name_en}")
        write_json(db_root / "QuestLines" / folder / "QuestLine.json", {"lineIDHigh:4": high, "lineIDLow:4": low, "properties:10": {"betterquesting:10": {"name:8": name_en}}, "quests:9": {}})
    (db_root / "QuestLinesOrder.txt").write_text("\n".join(order), encoding="utf-8")
    for (_ch, doc, _x, _y) in QUEST_FIXTURES:
        high = doc["questIDHigh:4"]
        low = doc["questIDLow:4"]
        write_json(db_root / "Quests" / "Multiple" / f"Quest-{quest_cli.encode_uuid(high, low)}.json", doc)

    sent: list[tuple[str, dict]] = []

    def fake_sender(ws_url: str, params: dict, timeout: float) -> dict:
        sent.append((ws_url, params))
        return {"dispatched": True}

    out = __import__("io").StringIO()
    args = quest_cli.build_parser().parse_args(["--instance", str(inst), "check", "0", "--task-index", "1"])
    code = quest_cli.run(args, action_sender=fake_sender, out=out)
    assert code == 0
    assert sent[-1][1]["op"] == "checkbox"
    assert sent[-1][1]["taskIndex"] == 1

    out2 = __import__("io").StringIO()
    args2 = quest_cli.build_parser().parse_args(["--instance", str(inst), "claim", "0"])
    code2 = quest_cli.run(args2, action_sender=fake_sender, out=out2)
    assert code2 == 0
    assert sent[-1][1]["op"] == "claim"


def test_water_swimming_and_drop_filtering():
    from brain.schemas import MoveStepParams, PlayerInfo

    # Schema wire support for simultaneous jump and inWater
    step_params = MoveStepParams(direction="forward", jump=True, ticks=8)
    assert step_params.to_params() == {"direction": "forward", "jump": True, "ticks": 8}

    player_info = PlayerInfo.model_validate(
        {
            "pos": [10.5, 62.62, -3.5],
            "yaw": 0.0,
            "pitch": 0.0,
            "health": 20.0,
            "maxHealth": 20.0,
            "food": 20,
            "heldSlot": 0,
            "onGround": False,
            "inWater": True,
            "dimension": 0,
        }
    )
    assert player_info.in_water is True

    # Submerged player at feet=61 (water at y=61 and y=62) next to a grass shore bank at y=62:
    # _plan_step must recognize the shore bank as climbable ("jump") using water surface elevation
    # and goto must pass jump=True alongside forward movement.
    blocks = [
        make_block("minecraft:water", 0, "Water", (10, 61, -4), 0.5, solid=False),
        make_block("minecraft:water", 0, "Water", (10, 62, -4), 0.5, solid=False),
        make_block("minecraft:dirt", 0, "Dirt", (11, 61, -4), 1.0, solid=True),
        make_block("minecraft:grass", 0, "Grass Block", (11, 62, -4), 1.0, solid=True),
        make_block("minecraft:grass", 0, "Grass Block", (12, 62, -4), 2.0, solid=True),
        make_block("minecraft:grass", 0, "Grass Block", (13, 62, -4), 3.0, solid=True),
    ]
    state = skill_state_dict(pos=(10.5, 62.62, -3.5), blocks=blocks)
    state["player"]["inWater"] = True
    state["player"]["onGround"] = False
    client = FakeSkillClient(state, speed=1.5)
    skills = make_skills(client)
    res = run(skills.goto(13, 63, -4, range_=2.5, timeout=5.0))
    assert res["ok"] is True
    move_calls = client.find("move_step")
    assert any(
        c.params.get("direction") == "forward" and c.params.get("jump") is True
        for c in move_calls
    )

    # _collect_drops skips water-submerged saplings by default, but collects them when allow_water=True.
    drop_blocks = ground_blocks() + [
        make_block("minecraft:water", 0, "Water", (12, 62, -4), 2.0, solid=False),
    ]
    drop_state = skill_state_dict(blocks=drop_blocks)
    drop_state["nearbyDrops"] = [
        {
            "entityId": 501,
            "pos": [12.5, 62.6, -3.5],
            "dist": 2.0,
            "item": make_item("minecraft:sapling", 0, 1, "Oak Sapling"),
        }
    ]
    client2 = FakeSkillClient(drop_state, speed=1.5)
    skills2 = make_skills(client2)
    skipped = run(skills2.pickup(radius=8.0, allow_water=False))
    assert skipped["count"] == 0
    assert len(client2.find("move_step")) == 0

    collected = run(skills2.pickup(radius=8.0, allow_water=True))
    assert collected["count"] == 1

