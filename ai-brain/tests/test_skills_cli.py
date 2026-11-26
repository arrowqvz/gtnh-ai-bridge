"""Tests for ``ai-brain/skills_cli.py``: helpers, status, goto and direct skills.

The compound skills (chop_tree/craft/eat) live in ``test_skills_compound.py``;
the workspace launcher / auto-venv bootstrap is covered here as well.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import skills_cli
from brain.bridge_client import BridgeConnectionError
from brain.samples import make_block, make_drop, make_hostile, make_item
from brain.schemas import (
    ActionName,
    BlockInfo,
    BridgeResponse,
    ItemInfo,
    PauseReason,
    parse_state_snapshot,
)
from tests.fake_skills import FakeSkillClient, ground_blocks, skill_state_dict, wood_blocks
from tests.helpers import ThreadedBridgeServer, run_async
from tests.mock_bridge import MockBridgeServer


async def _no_sleep(delay: float) -> None:
    return None


def make_skills(client: FakeSkillClient, **kwargs) -> skills_cli.Skills:
    kwargs.setdefault("sleep", _no_sleep)
    kwargs.setdefault("drop_delay", 0.0)
    return skills_cli.Skills(client, **kwargs)


def run(coroutine):
    return run_async(coroutine)


def lava_field(cx: int = 10, cz: int = -4, feet: int = 62, radius: int = 6) -> list[dict]:
    blocks = []
    for dx in range(-radius, radius + 1):
        for dz in range(-radius, radius + 1):
            blocks.append(
                make_block(
                    "minecraft:lava",
                    0,
                    "Lava",
                    (cx + dx, feet, cz + dz),
                    float(abs(dx) + abs(dz)),
                    tier=2,
                    tier_name="TERRAIN",
                    solid=False,
                )
            )
    return blocks


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_feet_y_compensates_the_eye_height():
    state = skill_state_dict(pos=(10.5, 64.0, -3.5))
    snapshot = parse_state_snapshot(state)
    assert skills_cli.feet_y(snapshot.player) == 62
    assert snapshot.player.feet_y == 62


def test_yaw_pitch_towards_cardinal_directions():
    assert skills_cli.yaw_pitch_towards([0, 64, 0], [0, 64, 10])[0] == pytest.approx(0.0)
    assert abs(skills_cli.yaw_pitch_towards([0, 64, 0], [-10, 64, 0])[0]) == pytest.approx(90.0)
    assert abs(skills_cli.yaw_pitch_towards([0, 64, 0], [10, 64, 0])[0]) == pytest.approx(90.0)
    yaw, pitch = skills_cli.yaw_pitch_towards([0, 64, 0], [10, 54, 0])
    assert pitch > 0  # looking down


@pytest.mark.parametrize(
    "world_time, expected",
    [
        (0, "DAY"),
        (6000, "DAY"),
        (11999, "DAY"),
        (12000, "DUSK WARNING"),
        (12999, "DUSK WARNING"),
        (13000, "PITCH-BLACK NIGHT DANGER"),
        (18000, "PITCH-BLACK NIGHT DANGER"),
        (None, "UNKNOWN"),
    ],
)
def test_day_phase(world_time, expected):
    assert skills_cli.day_phase(world_time) == expected


def test_log_block_and_item_detection():
    wood = BlockInfo.model_validate(
        make_block("minecraft:log", 0, "Oak Wood", (1, 62, 1), 2.0, is_wood=True)
    )
    assert skills_cli.is_log_block(wood)
    legacy = BlockInfo.model_validate(
        make_block("minecraft:log2", 1, "Dark Oak Wood", (1, 62, 1), 2.0)
    )
    assert skills_cli.is_log_block(legacy)
    stone = BlockInfo.model_validate(make_block("minecraft:stone", 0, "Stone", (1, 62, 1), 2.0))
    assert not skills_cli.is_log_block(stone)
    # 1.2.0 regression: crafted wood items/blocks (wooden_door, planks, signs, chests) must NOT be treated as logs!
    door = BlockInfo.model_validate(make_block("minecraft:wooden_door", 0, "Wooden Door", (1, 62, 1), 2.0))
    planks_block = BlockInfo.model_validate(make_block("minecraft:planks", 0, "Oak Wood Planks", (1, 62, 1), 2.0))
    sign_block = BlockInfo.model_validate(make_block("minecraft:standing_sign", 0, "Sign", (1, 62, 1), 2.0))
    assert not skills_cli.is_log_block(door)
    assert not skills_cli.is_log_block(planks_block)
    assert not skills_cli.is_log_block(sign_block)
    assert skills_cli.is_log_block_placeholder(
        ItemInfo.model_validate(make_item("minecraft:log", 0, 4, "Oak Wood"))
    )


def test_screenshot_skill_saves_and_works_while_paused(tmp_path):
    state = skill_state_dict(paused=True, pause_reason=PauseReason.USER_HOTKEY_F8)
    client = FakeSkillClient(state)
    out_file = tmp_path / "runtime" / "latest_view.png"
    summary = run(make_skills(client).screenshot(output_path=out_file))
    assert "Screenshot saved:" in summary
    assert str(out_file) in summary
    json_res = run(make_skills(client).screenshot(output_path=out_file, max_dimension=960, as_json=True))
    assert json_res["ok"] is True
    assert json_res["width"] == 1280
    shot_call = client.find("screenshot")[-1]
    assert shot_call.params["maxDimension"] == 960


def test_item_matches_grammar():
    item = ItemInfo.model_validate(make_item("minecraft:iron_ingot", 0, 4, "Iron Ingot"))
    hammer = ItemInfo.model_validate(
        make_item(
            "gregtech:gt.metatool.01",
            1,
            1,
            "Iron Hammer",
            damage=0,
            max_damage=100000,
            tool_material="Iron",
        )
    )
    assert skills_cli.item_matches(item, "minecraft:iron_ingot")
    assert skills_cli.item_matches(item, "minecraft:iron_ingot:0")
    assert not skills_cli.item_matches(item, "minecraft:iron_ingot:3")
    assert skills_cli.item_matches(item, "iron_ingot")
    assert skills_cli.item_matches(item, "Iron")
    assert skills_cli.item_matches(hammer, "Hammer")
    assert skills_cli.item_matches(hammer, "gregtech:gt.metatool.01:1")
    assert not skills_cli.item_matches(item, "Hammer")
    broken = ItemInfo.model_validate(
        make_item(
            "gregtech:gt.metatool.01",
            1,
            1,
            "Iron Hammer",
            damage=100000,
            max_damage=100000,
            tool_material="Iron",
        )
    )
    assert not skills_cli.item_matches(broken, "Hammer")


def test_safe_food_filtering():
    apple = ItemInfo.model_validate(
        make_item("minecraft:apple", 0, 1, "Apple", is_food=True, food_heal=4)
    )
    rotten = ItemInfo.model_validate(
        make_item("minecraft:rotten_flesh", 0, 1, "Rotten Flesh", is_food=True, food_heal=1)
    )
    stick = ItemInfo.model_validate(make_item("minecraft:stick", 0, 1, "Stick"))
    assert skills_cli.is_food_item(apple)
    assert skills_cli.is_safe_food(apple)
    assert skills_cli.is_food_item(rotten)
    assert not skills_cli.is_safe_food(rotten)
    assert not skills_cli.is_safe_food(stick)


def test_recipe_parsing_named_compact_and_json():
    planks = skills_cli.parse_recipe_spec("planks")
    assert planks.station == "inventory"
    assert planks.grid == {1: "log"}

    compact = skills_cli.parse_recipe_spec("1=Hammer,2=iron_ingot,5=iron_ingot", station_override="table")
    assert compact.grid == {1: "Hammer", 2: "iron_ingot", 5: "iron_ingot"}
    assert compact.station == "table"
    assert compact.explicit_station is True

    payload = json.dumps({"grid": {"1": "Hammer", "2": "minecraft:iron_ingot"}, "station": "table"})
    structured = skills_cli.parse_recipe_spec(payload)
    assert structured.grid == {1: "Hammer", 2: "minecraft:iron_ingot"}
    assert structured.station == "table"


@pytest.mark.parametrize(
    "spec, station",
    [
        ("", "auto"),
        ("not_a_recipe", "auto"),
        ("1=Hammer,5=iron_ingot", "inventory"),
        ("1=Hammer,10=iron_ingot", "auto"),
        ("{}", "auto"),
        ('{"grid": {}}', "auto"),
        ("1=", "auto"),
    ],
)
def test_recipe_parsing_rejects_invalid_specs(spec, station):
    with pytest.raises(skills_cli.CraftError):
        skills_cli.parse_recipe_spec(spec, station_override=station)


def test_builtin_recipes_are_well_formed():
    assert set(skills_cli.RECIPES) >= {
        "planks",
        "sticks",
        "crafting_table",
        "flint",
        "torch",
        "chest",
        "furnace",
        "wooden_pickaxe",
        "wooden_axe",
        "wooden_shovel",
        "wooden_sword",
        "stone_pickaxe",
        "bed",
    }
    for name, recipe in skills_cli.RECIPES.items():
        assert recipe.name == name
        assert recipe.grid, name
        assert all(1 <= slot <= 9 for slot in recipe.grid)
        assert recipe.station in ("inventory", "table")
        if recipe.station == "inventory":
            assert max(recipe.grid) <= 4, f"{name} must fit the 2x2 grid"
    chest = skills_cli.RECIPES["chest"]
    assert 5 not in chest.grid and len(chest.grid) == 8
    assert skills_cli.parse_recipe_spec("workbench").name == "crafting_table"


def test_adapt_grid_between_layouts():
    assert skills_cli.adapt_grid({1: "log"}, skills_cli.INVENTORY_LAYOUT) == {1: "log"}
    assert skills_cli.adapt_grid({1: "log"}, skills_cli.TABLE_LAYOUT) == {1: "log"}
    assert skills_cli.adapt_grid({1: "a", 2: "a", 4: "a", 5: "a"}, skills_cli.INVENTORY_LAYOUT) == {
        1: "a",
        2: "a",
        3: "a",
        4: "a",
    }
    assert skills_cli.adapt_grid({3: "a"}, skills_cli.INVENTORY_LAYOUT) == {3: "a"}  # 2x2 slot 3
    with pytest.raises(skills_cli.CraftError):
        skills_cli.adapt_grid({1: "a", 9: "a"}, skills_cli.INVENTORY_LAYOUT)


def test_group_inventory_merges_and_tracks_slots():
    state = skill_state_dict()
    snapshot = parse_state_snapshot(state)
    groups = skills_cli.group_inventory(snapshot.inventory)
    assert groups
    assert all(group["slots"] for group in groups)
    assert skills_cli.group_inventory(None) == []


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def test_status_reports_player_world_and_inventory():
    state = skill_state_dict(
        drops=[make_drop(1, (10.5, 63.9, -2.5), 1.1, make_item("minecraft:stick", 0, 2, "Stick"))],
        hostiles=[make_hostile(9, "Zombie", (14.0, 64.0, 2.0), dist=6.0, health=18.0)],
    )
    state["player"]["hurtTime"] = 4
    client = FakeSkillClient(state)
    text = run(make_skills(client).status(radius=16))
    assert "GTNH bridge: ACTIVE" in text
    assert "feet_y=62" in text
    assert "eye_pos=(10.5, 64, -3.5)" in text
    assert "Dimension: 0" in text
    assert "Phase: DAY" in text
    assert "Health: 20/20" in text
    assert "ALERT: player is hurt (hurtTime=4)" in text
    assert "hostile mob(s) nearby" in text
    assert "crafting_table" in text
    assert "Wood logs:" in text
    assert "Ground drops (1)" in text
    assert "GT tool 50.0%" in text or "GT tool" in text
    assert client.get_state_calls[-1] == (16, 512)


def test_status_works_while_paused_and_marks_night():
    state = skill_state_dict(paused=True, pause_reason=PauseReason.USER_HOTKEY_F8, world_time=18000)
    client = FakeSkillClient(state)
    text = run(make_skills(client).status())
    assert "PAUSED (pauseReason=USER_HOTKEY_F8)" in text
    assert "PITCH-BLACK NIGHT DANGER" in text


def test_status_json_document():
    client = FakeSkillClient(skill_state_dict())
    data = run(make_skills(client).status(radius=8, as_json=True))
    assert data["bridge"]["status"] == "ACTIVE"
    assert data["player"]["feet_y"] == 62
    assert data["player"]["phase"] == "DAY"
    assert data["blocks"]["interactive"]
    assert data["inventory"]
    assert data["cursor"] is None
    assert data["safety"]["hurt"] is False


def test_status_flags_cursor_item_and_wood():
    state = skill_state_dict(blocks=ground_blocks() + wood_blocks())
    state["inventory"]["cursorItem"] = make_item("minecraft:planks", 0, 2, "Oak Wood Planks")
    client = FakeSkillClient(state)
    text = run(make_skills(client).status())
    assert "WARNING: cursor item" in text
    assert "Wood logs (3)" in text
    assert "Cursor: empty" not in text


def test_status_works_without_a_loaded_world():
    state = skill_state_dict()
    state["inWorld"] = False
    state["player"] = None
    state["nearbyBlocks"] = []
    state["inventory"] = None
    client = FakeSkillClient(state)
    text = run(make_skills(client).status())
    assert "inWorld=False" in text
    assert "no player loaded" in text
    assert "Inventory (0 items, 0 stacks)" in text
    data = run(make_skills(client).status(as_json=True))
    assert data["player"] is None
    assert data["inventory"] == []


# ---------------------------------------------------------------------------
# goto
# ---------------------------------------------------------------------------


def test_goto_walks_until_inside_range():
    client = FakeSkillClient(skill_state_dict())
    result = run(make_skills(client).goto(14, 62, -4, range_=3.5, timeout=5.0))
    assert result["ok"] is True
    assert result["distance"] <= 3.5
    assert "look_at" in client.action_names()
    assert "move_step" in client.action_names()


def test_goto_returns_immediately_when_already_in_range():
    client = FakeSkillClient(skill_state_dict())
    result = run(make_skills(client).goto(10, 63, -4))
    assert result["iterations"] == 1
    assert "move_step" not in client.action_names()


def test_goto_aborts_on_hurt_time():
    client = FakeSkillClient(skill_state_dict())
    client.hurt_after(2)
    with pytest.raises(skills_cli.EmergencyAbort) as excinfo:
        run(make_skills(client).goto(30, 62, -4, timeout=5.0))
    assert excinfo.value.exit_code == 2
    assert "PLAYER_HURT" in str(excinfo.value)
    assert "stop_all" in client.action_names()


def test_goto_aborts_when_health_drops_without_hurt_time():
    client = FakeSkillClient(skill_state_dict())
    client.drop_health_after(2)
    with pytest.raises(skills_cli.EmergencyAbort):
        run(make_skills(client).goto(30, 62, -4, timeout=5.0))
    assert client.state["player"]["hurtTime"] == 0
    assert "stop_all" in client.action_names()


def test_goto_aborts_on_lava_and_detours_are_unsafe():
    client = FakeSkillClient(skill_state_dict(blocks=lava_field()))
    with pytest.raises(skills_cli.HazardAbort) as excinfo:
        run(make_skills(client).goto(30, 62, -4, timeout=5.0))
    assert excinfo.value.exit_code == 3
    assert "HAZARD_DROP_OR_LAVA" in str(excinfo.value)
    assert "stop_all" in client.action_names()
    # Safe detours were attempted before giving up.
    assert "look_at" in client.action_names()


def test_goto_stuck_timeout_after_sidesteps():
    client = FakeSkillClient(skill_state_dict(), stuck=True)
    with pytest.raises(skills_cli.StuckTimeout) as excinfo:
        run(make_skills(client).goto(30, 62, -4, timeout=5.0))
    assert excinfo.value.exit_code == 4
    assert "STUCK_TIMEOUT" in str(excinfo.value)
    assert "stop_all" in client.action_names()


def test_goto_timeout_when_too_slow():
    client = FakeSkillClient(skill_state_dict(), speed=0.01, latency=0.01)
    with pytest.raises(skills_cli.StuckTimeout):
        run(make_skills(client).goto(60, 62, -4, timeout=0.12))


def test_goto_refuses_a_paused_bridge_but_auto_resume_works():
    client = FakeSkillClient(skill_state_dict(paused=True, pause_reason=PauseReason.USER_HOTKEY_F8))
    with pytest.raises(skills_cli.BridgePaused) as excinfo:
        run(make_skills(client).goto(10, 63, -4))
    assert excinfo.value.exit_code == 5
    assert client.paused_calls == []

    client = FakeSkillClient(skill_state_dict(paused=True, pause_reason=PauseReason.USER_HOTKEY_F8))
    result = run(make_skills(client).goto(10, 63, -4, auto_resume=True))
    assert result["ok"] is True
    assert client.paused_calls == [False]


def test_goto_requires_a_world():
    state = skill_state_dict()
    state["inWorld"] = False
    state["player"] = None
    client = FakeSkillClient(state)
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).goto(12, 62, -4))
    assert "NOT_IN_WORLD" in str(excinfo.value)


def test_goto_jumps_over_a_one_block_step():
    blocks = ground_blocks() + [
        make_block(
            "minecraft:cobblestone",
            0,
            "Cobblestone",
            (11, 62, -4),
            1.5,
            tier=2,
            tier_name="TERRAIN",
            solid=True,
        )
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks))
    result = run(make_skills(client).goto(14, 62, -4, range_=3.5, timeout=5.0))
    assert result["ok"] is True
    directions = [record.params.get("direction") for record in client.find("move_step")]
    assert "jump" in directions


# ---------------------------------------------------------------------------
# Direct helpers: mine / interact / place / pause / resume
# ---------------------------------------------------------------------------


def test_resume_and_pause_call_set_paused():
    client = FakeSkillClient(skill_state_dict(paused=True))
    skills = make_skills(client)
    data = run(skills.resume())
    assert data["paused"] is False
    data = run(skills.pause())
    assert data["paused"] is True
    assert client.paused_calls == [False, True]


def test_mine_sends_the_block_position():
    client = FakeSkillClient(skill_state_dict())
    result = run(make_skills(client).mine(10, 61, -4, max_ticks=120))
    assert result["ok"] is True
    action = client.find("mine_block")[-1]
    assert action.params == {"pos": [10, 61, -4], "maxTicks": 120}
    assert client.mined == [(10, 61, -4)]


def test_mine_reports_bridge_failure():
    client = FakeSkillClient(skill_state_dict())
    client.fail_action("mine_block", "EXECUTION_ERROR", "boom")
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).mine(14, 62, -4))
    assert "MINE_BLOCK" in str(excinfo.value)


def test_interact_passes_sneak_and_side():
    client = FakeSkillClient(skill_state_dict())
    result = run(make_skills(client).interact(12, 62, -4, sneak=True, side=2))
    assert result["ok"] is True
    action = client.find("interact_block")[-1]
    assert action.params == {"pos": [12, 62, -4], "sneak": True, "side": 2}


def test_place_selects_the_item_and_interacts():
    client = FakeSkillClient(skill_state_dict())
    result = run(make_skills(client).place(12, 62, -4, "torch", side=1))
    assert result["ok"] is True
    assert result["item"] == "Torch"
    action = client.find("interact_block")[-1]
    assert action.params == {"pos": [12, 62, -4], "side": 1}


def test_place_moves_a_main_inventory_item_to_the_hotbar():
    client = FakeSkillClient(skill_state_dict())
    result = run(make_skills(client).place(12, 62, -4, "planks", side=1))
    assert result["ok"] is True
    assert "open_inventory" in client.action_names()
    assert "select_hotbar" in client.action_names()
    assert result["hotbar"] == 1


def test_place_rejects_a_missing_item():
    client = FakeSkillClient(skill_state_dict())
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).place(12, 62, -4, "diamond_pickaxe"))
    assert "ITEM_NOT_FOUND" in str(excinfo.value)


def test_mine_refuses_while_paused():
    client = FakeSkillClient(skill_state_dict(paused=True, pause_reason=PauseReason.API_PAUSED))
    with pytest.raises(skills_cli.BridgePaused):
        run(make_skills(client).mine(14, 62, -4))


def test_action_helpers_use_preempt_flag():
    client = FakeSkillClient(skill_state_dict())
    run(make_skills(client).mine(10, 61, -4))
    assert client.find("mine_block")[-1].preempt is True


# ---------------------------------------------------------------------------
# CLI dispatch (run_command) for every subcommand
# ---------------------------------------------------------------------------


def _parse(*argv):
    return skills_cli.build_parser().parse_args(list(argv))


def test_run_command_status_json(capsys):
    client = FakeSkillClient(skill_state_dict())
    code = run(skills_cli.run_command(_parse("status", "--json"), make_skills(client)))
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["bridge"]["status"] == "ACTIVE"


def test_run_command_goto(capsys):
    client = FakeSkillClient(skill_state_dict())
    code = run(skills_cli.run_command(_parse("goto", "10", "63", "-4", "--json"), make_skills(client)))
    assert code == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_run_command_chop_tree(capsys):
    blocks = ground_blocks() + wood_blocks()
    client = FakeSkillClient(skill_state_dict(blocks=blocks))
    code = run(skills_cli.run_command(_parse("chop_tree", "--max-logs", "1", "--json"), make_skills(client)))
    assert code == 0
    assert json.loads(capsys.readouterr().out)["logs_felled"] == 1


def test_run_command_craft(capsys):
    client = FakeSkillClient(skill_state_dict(), craft_output=make_item("minecraft:planks", 0, 4, "Oak Wood Planks"))
    code = run(skills_cli.run_command(_parse("craft", "planks", "--json"), make_skills(client)))
    assert code == 0
    assert json.loads(capsys.readouterr().out)["recipe"] == "planks"


def test_run_command_eat(capsys):
    client = FakeSkillClient(skill_state_dict(food=17))
    code = run(skills_cli.run_command(_parse("eat", "--json"), make_skills(client)))
    assert code == 0
    assert json.loads(capsys.readouterr().out)["food"] >= 18


def test_run_command_pause_resume(capsys):
    client = FakeSkillClient(skill_state_dict())
    skills = make_skills(client)
    assert run(skills_cli.run_command(_parse("pause"), skills)) == 0
    assert json.loads(capsys.readouterr().out)["paused"] is True
    assert run(skills_cli.run_command(_parse("resume"), skills)) == 0
    assert json.loads(capsys.readouterr().out)["paused"] is False


def test_run_command_mine_interact_place(capsys):
    client = FakeSkillClient(skill_state_dict())
    skills = make_skills(client)
    assert run(skills_cli.run_command(_parse("mine", "10", "61", "-4"), skills)) == 0
    assert run(skills_cli.run_command(_parse("interact", "12", "62", "-4", "--sneak"), skills)) == 0
    assert run(skills_cli.run_command(_parse("place", "12", "62", "-4", "torch"), skills)) == 0
    capsys.readouterr()


def test_run_command_rejects_unknown_command():
    with pytest.raises(skills_cli.SkillError):
        run(skills_cli.run_command(SimpleNamespace(command="teleport"), make_skills(FakeSkillClient())))


# ---------------------------------------------------------------------------
# main() wiring: fake transport injected through BridgeClient
# ---------------------------------------------------------------------------


class _MainFakeClient(FakeSkillClient):
    connected = False
    closed = False

    async def connect(self) -> None:
        self.connected = True

    async def close(self) -> None:
        self.closed = True


def test_main_status_uses_the_bridge(monkeypatch, capsys):
    injected = {}

    def factory(**kwargs):
        injected["client"] = _MainFakeClient(skill_state_dict())
        return injected["client"]

    monkeypatch.setattr(skills_cli, "BridgeClient", factory)
    assert skills_cli.main(["status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["bridge"]["status"] == "ACTIVE"
    assert injected["client"].connected is True
    assert injected["client"].closed is True


def test_main_maps_emergency_abort_to_exit_code_two(monkeypatch, capsys):
    monkeypatch.setattr(skills_cli, "BridgeClient", lambda **kwargs: _MainFakeClient(skill_state_dict()))

    async def boom(args, skills):
        raise skills_cli.EmergencyAbort("PLAYER_HURT")

    monkeypatch.setattr(skills_cli, "run_command", boom)
    assert skills_cli.main(["status"]) == 2
    assert "EMERGENCY_ABORT: PLAYER_HURT" in capsys.readouterr().out


def test_main_reports_an_unreachable_bridge(monkeypatch, capsys):
    class Unreachable(_MainFakeClient):
        async def connect(self) -> None:
            raise BridgeConnectionError("connection refused")

    monkeypatch.setattr(skills_cli, "BridgeClient", lambda **kwargs: Unreachable(skill_state_dict()))
    assert skills_cli.main(["status"]) == 1
    assert "bridge unreachable" in capsys.readouterr().out.lower()


def test_main_reports_bridge_request_rejection(monkeypatch, capsys):
    monkeypatch.setattr(skills_cli, "BridgeClient", lambda **kwargs: _MainFakeClient(skill_state_dict()))

    async def rejected(args, skills):
        raise skills_cli.BridgeRequestRejected(
            BridgeResponse.model_validate(
                {
                    "type": "response",
                    "reqId": "x",
                    "ok": False,
                    "paused": True,
                    "pauseReason": "API_PAUSED",
                    "error": {"code": "AI_PAUSED", "message": "paused"},
                }
            )
        )

    monkeypatch.setattr(skills_cli, "run_command", rejected)
    assert skills_cli.main(["status"]) == 1
    assert "AI_PAUSED" in capsys.readouterr().out


def test_main_runs_against_the_real_mock_bridge(monkeypatch, capsys):
    server = MockBridgeServer(paused=False)
    with ThreadedBridgeServer(server):
        monkeypatch.setenv("BRIDGE_WS_URL", server.ws_url)
        monkeypatch.setenv("BRIDGE_HTTP_URL", server.http_url)

        assert skills_cli.main(["status", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["bridge"]["status"] == "ACTIVE"
        assert payload["player"]["feet_y"] == 62

        assert skills_cli.main(["goto", "10", "63", "-4", "--json"]) == 0
        moved = json.loads(capsys.readouterr().out)
        assert moved["ok"] is True

        assert skills_cli.main(["resume"]) == 0
        capsys.readouterr()

    get_state_frames = [frame for frame in server.received if frame.get("cmd") == "get_state"]
    assert get_state_frames
    assert get_state_frames[0]["params"]["radius"] == 16
    assert get_state_frames[0]["params"]["maxBlocks"] == 512


# ---------------------------------------------------------------------------
# Auto-venv bootstrap (ai-brain/skills_cli.py)
# ---------------------------------------------------------------------------


def test_missing_modules_is_empty_inside_the_venv():
    assert skills_cli.missing_modules() == []


def test_ensure_runtime_is_a_noop_when_dependencies_exist():
    assert skills_cli.ensure_runtime() is None


def test_ensure_runtime_reexecutes_through_the_venv(tmp_path, monkeypatch):
    target = tmp_path / "skills_cli.py"
    target.write_text("# stub", encoding="utf-8")
    other_python = tmp_path / "other-python.exe"
    other_python.write_text("", encoding="utf-8")
    recorded: list[list[str]] = []

    def runner(command):
        recorded.append(list(command))
        return 7

    monkeypatch.setattr(skills_cli, "missing_modules", lambda *args, **kwargs: ["pydantic"])
    code = skills_cli.ensure_runtime(
        ["status", "--json"],
        script_path=target,
        executable=str(Path(__import__("sys").executable)),
        venv_python=other_python,
        call=runner,
    )
    assert code == 7
    assert recorded and recorded[0][0] == str(other_python)
    assert recorded[0][1] == str(target)
    assert recorded[0][2:] == ["status", "--json"]


def test_ensure_runtime_fails_when_the_venv_is_the_current_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(skills_cli, "missing_modules", lambda *args, **kwargs: ["pydantic"])
    code = skills_cli.ensure_runtime(script_path=tmp_path / "skills_cli.py", venv_python=Path(__import__("sys").executable))
    assert code == 1


def test_ensure_runtime_fails_without_a_venv(tmp_path, monkeypatch):
    monkeypatch.setattr(skills_cli, "missing_modules", lambda *args, **kwargs: ["pydantic"])
    code = skills_cli.ensure_runtime(script_path=tmp_path / "skills_cli.py", venv_python=None)
    assert code == 1


def test_venv_python_path_detects_windows_and_posix_layouts(tmp_path):
    assert skills_cli.venv_python_path(tmp_path) is None
    win = tmp_path / ".venv" / "Scripts" / "python.exe"
    win.parent.mkdir(parents=True)
    win.write_text("", encoding="utf-8")
    assert skills_cli.venv_python_path(tmp_path) == win


def test_skills_cli_never_calls_an_llm_api():
    source = Path(skills_cli.__file__).read_text(encoding="utf-8").lower()
    assert "openai" not in source
    assert "api.deepseek.com" not in source
    assert "deepseek_api_key" not in source
    assert not hasattr(skills_cli, "Planner")


# ---------------------------------------------------------------------------
# Workspace-root launcher
# ---------------------------------------------------------------------------


def _load_root_launcher(workspace_root: Path):
    spec = importlib.util.spec_from_file_location("root_skills_launcher", workspace_root / "skills_cli.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def root_launcher(workspace_root):
    return _load_root_launcher(workspace_root)


def test_root_launcher_points_at_ai_brain_script(root_launcher, workspace_root):
    assert root_launcher.WORKSPACE_ROOT == workspace_root
    assert root_launcher.TARGET_SCRIPT == workspace_root / "ai-brain" / "skills_cli.py"
    assert root_launcher.TARGET_SCRIPT.is_file()


def test_root_launcher_ensure_runtime_noop(root_launcher):
    assert root_launcher.ensure_runtime() is None


def test_root_launcher_reexecutes_with_the_venv(root_launcher, tmp_path, monkeypatch):
    target = tmp_path / "skills_cli.py"
    target.write_text("# stub", encoding="utf-8")
    venv_python = tmp_path / "venv-python.exe"
    venv_python.write_text("", encoding="utf-8")
    recorded: list[list[str]] = []

    monkeypatch.setattr(root_launcher, "missing_modules", lambda *args, **kwargs: ["websockets"])

    def runner(command):
        recorded.append(list(command))
        return 3

    code = root_launcher.ensure_runtime(target=target, venv_python=venv_python, call=runner)
    assert code == 3
    assert recorded[0][:2] == [str(venv_python), str(target)]


def test_root_launcher_ensure_runtime_without_venv(root_launcher, tmp_path, monkeypatch):
    monkeypatch.setattr(root_launcher, "missing_modules", lambda *args, **kwargs: ["websockets"])
    code = root_launcher.ensure_runtime(target=tmp_path / "skills_cli.py", venv_python=None)
    assert code == 1


def test_root_launcher_venv_python_path(tmp_path):
    assert skills_cli.venv_python_path(tmp_path) is None
    posix = tmp_path / ".venv" / "bin" / "python"
    posix.parent.mkdir(parents=True)
    posix.write_text("", encoding="utf-8")
    assert skills_cli.venv_python_path(tmp_path) == posix
