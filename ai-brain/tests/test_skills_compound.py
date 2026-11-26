"""Compound skill tests: ``chop_tree``, ``craft`` and ``eat``.

These use the stateful :class:`tests.fake_skills.FakeSkillClient` so every
safety/exception path can be driven deterministically (damage, out of reach,
diminishing food returns, GT tool retention, residual cursor items, ...).
"""

from __future__ import annotations

import pytest

import skills_cli
from brain.samples import make_block, make_drop, make_item
from brain.schemas import PauseReason
from tests.fake_skills import (
    FakeSkillClient,
    default_inventory,
    ground_blocks,
    skill_state_dict,
    wood_blocks,
)
from tests.helpers import run_async


async def _no_sleep(delay: float) -> None:
    return None


def make_skills(client: FakeSkillClient, **kwargs) -> skills_cli.Skills:
    kwargs.setdefault("sleep", _no_sleep)
    kwargs.setdefault("drop_delay", 0.0)
    return skills_cli.Skills(client, **kwargs)


def run(coroutine):
    return run_async(coroutine)


# ---------------------------------------------------------------------------
# chop_tree
# ---------------------------------------------------------------------------


def test_chop_tree_fells_logs_swaps_the_axe_and_collects_drops():
    blocks = ground_blocks() + wood_blocks()
    drops = [
        make_drop(1, (14.5, 62.5, -4.5), 4.0, make_item("minecraft:log", 0, 2, "Oak Wood")),
        make_drop(
            2,
            (14.5, 62.5, -3.5),
            4.0,
            make_item("minecraft:apple", 0, 1, "Apple", is_food=True, food_heal=4),
        ),
        make_drop(3, (14.5, 62.5, -2.5), 4.0, make_item("minecraft:stone", 0, 1, "Stone")),
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks, drops=drops))
    result = run(make_skills(client).chop_tree(max_logs=16, radius=24))

    assert result["logs_felled"] == 3
    assert result["trunk"] == [14, 62, -4]
    assert result["axe_hotbar"] == 1
    assert len(result["collected"]) == 2  # the stone drop is not a pickup target

    names = client.action_names()
    assert "open_inventory" in names  # the axe was moved from main inventory
    assert "select_hotbar" in names
    assert "mine_block" in names
    assert "goto" not in names  # goto is a compound helper, not a bridge action
    select = client.find("select_hotbar")[-1]
    assert select.params == {"slot": 1}
    # The whole tree was removed from the world.
    remaining = [block for block in client.state["nearbyBlocks"] if block["block"] == "minecraft:log"]
    assert remaining == []
    # Drop pickup walked to the drop coordinates.
    assert len([record for record in client.find("move_step")]) > 0


def test_chop_tree_respects_max_logs():
    blocks = ground_blocks() + wood_blocks(height=4)
    client = FakeSkillClient(skill_state_dict(blocks=blocks))
    result = run(make_skills(client).chop_tree(max_logs=2))
    assert result["logs_felled"] == 2
    assert len(client.find("mine_block")) == 2


def test_chop_tree_without_a_tree_fails_cleanly():
    client = FakeSkillClient(skill_state_dict(blocks=ground_blocks()))
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).chop_tree())
    assert "NO_TREE" in str(excinfo.value)
    assert "stop_all" not in client.action_names()


def test_chop_tree_without_an_axe_still_chops_by_hand():
    inventory = default_inventory()
    inventory.pop(10)  # no axe anywhere
    client = FakeSkillClient(skill_state_dict(blocks=ground_blocks() + wood_blocks(), inventory=inventory))
    result = run(make_skills(client).chop_tree(max_logs=3))
    assert result["logs_felled"] == 3
    assert result["axe_hotbar"] is None
    assert "open_inventory" not in client.action_names()


def test_chop_tree_ignores_a_broken_axe():
    inventory = default_inventory()
    inventory[10]["damage"] = inventory[10]["maxDamage"]  # 0 durability left
    client = FakeSkillClient(skill_state_dict(blocks=ground_blocks() + wood_blocks(), inventory=inventory))
    result = run(make_skills(client).chop_tree(max_logs=1))
    assert result["axe_hotbar"] is None


def test_chop_tree_aborts_immediately_when_hurt():
    client = FakeSkillClient(skill_state_dict(blocks=ground_blocks() + wood_blocks()))
    client.hurt_after(5)
    with pytest.raises(skills_cli.EmergencyAbort) as excinfo:
        run(make_skills(client).chop_tree())
    assert excinfo.value.exit_code == 2
    assert "EMERGENCY_ABORT: PLAYER_HURT" in str(excinfo.value)
    assert "stop_all" in client.action_names()


def test_chop_tree_retries_out_of_reach_logs_after_stepping_closer():
    client = FakeSkillClient(skill_state_dict(blocks=ground_blocks() + wood_blocks()))
    client.out_of_reach_first.add("14,62,-4")
    result = run(make_skills(client).chop_tree(max_logs=3))
    assert result["logs_felled"] == 3
    attempts = [record for record in client.find("mine_block") if record.params["pos"] == [14, 62, -4]]
    assert len(attempts) == 2  # rejected once, retried after closing the distance


def test_chop_tree_unblocks_the_line_of_sight_with_leaves():
    leaf_pos = (12, 63, -4)
    blocks = ground_blocks() + wood_blocks() + [
        make_block(
            "minecraft:leaves",
            0,
            "Oak Leaves",
            leaf_pos,
            1.8,
            tier=2,
            tier_name="TERRAIN",
            solid=True,
        )
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks))
    result = run(make_skills(client).chop_tree(max_logs=2))
    assert leaf_pos in client.mined
    assert result["logs_felled"] == 2


def test_chop_tree_refuses_a_paused_bridge():
    client = FakeSkillClient(skill_state_dict(paused=True, pause_reason=PauseReason.API_PAUSED))
    with pytest.raises(skills_cli.BridgePaused):
        run(make_skills(client).chop_tree())


def test_chop_tree_requires_a_world():
    state = skill_state_dict()
    state["inWorld"] = False
    state["player"] = None
    client = FakeSkillClient(state)
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).chop_tree())
    assert "NOT_IN_WORLD" in str(excinfo.value)


# ---------------------------------------------------------------------------
# craft: named recipes / station handling
# ---------------------------------------------------------------------------


def _craft_client(**kwargs) -> FakeSkillClient:
    kwargs.setdefault("craft_output", make_item("minecraft:planks", 0, 4, "Oak Wood Planks"))
    return FakeSkillClient(skill_state_dict(), **kwargs)


def test_craft_planks_in_the_2x2_inventory_grid():
    client = _craft_client()
    result = run(make_skills(client).craft("planks", count=1, station="inventory"))

    assert result["ok"] is True
    assert result["recipe"] == "planks"
    assert result["station"] == "inventory"
    crafted = result["crafted"][0]
    assert crafted["output"] == {
        "item": "minecraft:planks",
        "meta": 0,
        "count": 4,
        "displayName": "Oak Wood Planks",
    }
    assert crafted["fallback"] is False
    assert "open_inventory" in client.action_names()

    # The output slot was shift-clicked and the grid was cleaned up.
    clicks = client.find("window_click")
    assert any(record.params.get("slot") == 0 and record.params.get("mode") == 1 for record in clicks)
    assert client.gui_kind is None
    assert client.grid == {}
    assert client.output is None
    # 8 logs - 1 used by the recipe.
    assert client.player_items[14]["count"] == 7


def test_craft_count_repeats_the_recipe():
    client = _craft_client()
    result = run(make_skills(client).craft("planks", count=2, station="inventory"))
    assert len(result["crafted"]) == 2
    assert client.player_items[14]["count"] == 6


def test_craft_zero_count_still_crafts_once():
    client = _craft_client()
    result = run(make_skills(client).craft("planks", count=0))
    assert len(result["crafted"]) == 1


def test_craft_explicit_grid_with_gt_hammer_retains_the_tool():
    output = make_item("minecraft:crafting_table", 0, 1, "Crafting Table")
    client = FakeSkillClient(skill_state_dict(), craft_output=output)
    result = run(
        make_skills(client).craft("1=Hammer,2=iron_ingot,5=iron_ingot", station="table")
    )

    crafted = result["crafted"][0]
    assert crafted["grid"] == {1: "Hammer", 2: "iron_ingot", 5: "iron_ingot"}
    assert "interact_block" in client.action_names()  # 3x3 table was opened

    clicks = client.find("window_click")
    grid_cleanup = {
        record.params.get("slot")
        for record in clicks
        if record.params.get("mode") == 1 and record.params.get("slot") in (1, 2, 5)
    }
    # The consumable iron ingots were used up; the GT tool is returned to the
    # inventory by the residual cleanup pass.
    assert 1 in grid_cleanup
    # GT tools are picked up with a left click, never a right click.
    assert any(
        record.params.get("slot") == 1 and record.params.get("button") == 0 for record in clicks
    )
    hammers = [
        item
        for item in client.player_items.values()
        if item["item"] == "gregtech:gt.metatool.01" and item["meta"] == 1
    ]
    assert len(hammers) == 1
    assert client.grid == {}


def test_craft_accepts_a_json_recipe_spec():
    client = _craft_client()
    spec = '{"grid": {"1": "log"}, "station": "inventory"}'
    result = run(make_skills(client).craft(spec))
    assert result["recipe"] == "custom"
    assert result["station"] == "inventory"
    assert result["crafted"][0]["output"]["item"] == "minecraft:planks"


def test_craft_flint_falls_back_to_the_3x3_layout():
    def resolver(grid):
        if set(grid) == {1, 5, 9}:
            return make_item("minecraft:flint", 0, 1, "Flint")
        return None

    client = FakeSkillClient(skill_state_dict(), craft_resolver=resolver)
    result = run(make_skills(client).craft("flint"))

    crafted = result["crafted"][0]
    assert crafted["fallback"] is True
    assert set(crafted["grid"]) == {1, 5, 9}
    assert [attempt["station"] for attempt in crafted["attempts"]] == ["inventory", "table"]
    assert crafted["output"]["item"] == "minecraft:flint"
    assert "interact_block" in client.action_names()


def test_craft_fails_and_cleans_up_when_no_output_appears():
    client = FakeSkillClient(skill_state_dict(), craft_output=None)
    with pytest.raises(skills_cli.CraftError) as excinfo:
        run(make_skills(client).craft("planks"))
    assert "produced no output" in str(excinfo.value)
    assert excinfo.value.exit_code == 6
    assert client.action_names()[-1] == "close_gui"
    assert client.gui_kind is None


def test_craft_missing_ingredient_closes_the_gui():
    client = FakeSkillClient(skill_state_dict(), craft_output=make_item("minecraft:planks", 0, 4, "Planks"))
    with pytest.raises(skills_cli.CraftError) as excinfo:
        run(make_skills(client).craft("1=unobtainium", station="table"))
    assert "missing ingredient" in str(excinfo.value)
    assert client.action_names()[-1] == "close_gui"
    assert client.gui_kind is None


def test_craft_requires_a_reachable_crafting_table():
    client = FakeSkillClient(skill_state_dict(blocks=ground_blocks()), craft_output=make_item("minecraft:planks", 0, 4, "Planks"))
    with pytest.raises(skills_cli.CraftError) as excinfo:
        run(make_skills(client).craft("chest"))
    assert "crafting_table" in str(excinfo.value)
    assert client.gui_kind is None


def test_craft_rejects_a_3x3_recipe_pinned_to_the_inventory():
    with pytest.raises(skills_cli.CraftError):
        skills_cli.parse_recipe_spec("chest", station_override="inventory")


def test_craft_can_force_a_2x2_recipe_onto_the_table():
    client = _craft_client()
    result = run(make_skills(client).craft("planks", station="table"))
    assert result["station"] == "table"
    assert "interact_block" in client.action_names()
    assert result["crafted"][0]["grid"] == {1: "log"}


def test_craft_clears_a_lingering_cursor_item_first():
    state = skill_state_dict()
    state["inventory"]["cursorItem"] = make_item("minecraft:stick", 0, 2, "Stick")
    client = FakeSkillClient(state, craft_output=make_item("minecraft:planks", 0, 4, "Planks"))
    result = run(make_skills(client).craft("planks"))
    assert result["ok"] is True
    assert client.cursor is None
    first_click = client.find("window_click")[0]
    assert first_click.params.get("mode") == 0 and first_click.params.get("button") == 0


def test_craft_refuses_a_paused_bridge():
    client = FakeSkillClient(
        skill_state_dict(paused=True, pause_reason=PauseReason.API_PAUSED),
        craft_output=make_item("minecraft:planks", 0, 4, "Planks"),
    )
    with pytest.raises(skills_cli.BridgePaused):
        run(make_skills(client).craft("planks"))


def test_craft_requires_a_world():
    state = skill_state_dict()
    state["inWorld"] = False
    state["player"] = None
    client = FakeSkillClient(state, craft_output=make_item("minecraft:planks", 0, 4, "Planks"))
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).craft("planks"))
    assert "NOT_IN_WORLD" in str(excinfo.value)


@pytest.mark.parametrize(
    "recipe, expected_slots",
    [
        ("planks", {1}),
        ("sticks", {2, 3}),
        ("crafting_table", {1, 2, 3, 4}),
        ("flint", {1, 2, 3}),
        ("torch", {1, 3}),
        ("chest", set(range(1, 10)) - {5}),
        ("furnace", set(range(1, 10)) - {5}),
        ("wooden_pickaxe", {1, 2, 3, 5, 8}),
        ("wooden_axe", {1, 2, 4, 5, 8}),
        ("wooden_shovel", {2, 5, 8}),
        ("wooden_sword", {1, 4, 7}),
        ("stone_pickaxe", {1, 2, 3, 5, 8}),
        ("bed", {4, 5, 6, 7, 8, 9}),
    ],
)
def test_builtin_recipe_grids(recipe, expected_slots):
    parsed = skills_cli.parse_recipe_spec(recipe)
    assert set(parsed.grid) == expected_slots


# ---------------------------------------------------------------------------
# eat
# ---------------------------------------------------------------------------


def test_eat_moves_food_to_the_hotbar_and_reaches_the_target():
    client = FakeSkillClient(skill_state_dict(food=10))
    result = run(make_skills(client).eat(target_food=18))

    assert result["ok"] is True
    assert result["food"] == 18
    assert len(result["eaten"]) == 2
    assert all(entry["item"] == "Apple" for entry in result["eaten"])
    assert "open_inventory" in client.action_names()
    assert "select_hotbar" in client.action_names()
    assert "use_item" in client.action_names()
    used = client.find("use_item")[-1]
    assert used.params.get("ticks") == 38


def test_eat_does_nothing_when_already_full():
    client = FakeSkillClient(skill_state_dict(food=18))
    result = run(make_skills(client).eat(target_food=18))
    assert result["eaten"] == []
    assert result["food"] == 18
    assert "use_item" not in client.action_names()


def test_eat_skips_food_with_diminishing_returns():
    client = FakeSkillClient(
        skill_state_dict(food=10),
        food_gain={("minecraft:apple", 0): 0},
    )
    result = run(make_skills(client).eat(target_food=18))

    assert result["food"] >= 18
    assert "minecraft:apple:0" in result["exhausted"]
    used = [name for name, _meta in client.used_items]
    assert used[0] == "minecraft:apple"
    assert "minecraft:bread" in used
    assert all(entry["item"] == "Bread" for entry in result["eaten"])


def test_eat_never_eats_rotten_flesh():
    inventory = {
        0: make_item("minecraft:rotten_flesh", 0, 3, "Rotten Flesh", slot=0, is_food=True, food_heal=1),
    }
    client = FakeSkillClient(skill_state_dict(food=10, inventory=inventory))
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).eat(target_food=18))
    assert "NO_SAFE_FOOD" in str(excinfo.value)
    assert "use_item" not in client.action_names()


def test_eat_reports_food_that_never_restores_hunger():
    inventory = {
        0: make_item("minecraft:apple", 0, 3, "Apple", slot=0, is_food=True, food_heal=4),
    }
    client = FakeSkillClient(
        skill_state_dict(food=10, inventory=inventory),
        food_gain={("minecraft:apple", 0): 0},
    )
    with pytest.raises(skills_cli.SkillError):
        run(make_skills(client).eat(target_food=18))


def test_eat_selects_food_already_in_the_hotbar_without_opening_inventory():
    inventory = {
        1: make_item("minecraft:apple", 0, 3, "Apple", slot=1, is_food=True, food_heal=4),
    }
    client = FakeSkillClient(skill_state_dict(food=10, inventory=inventory))
    result = run(make_skills(client).eat(target_food=18))
    assert result["food"] == 18
    assert "open_inventory" not in client.action_names()
    assert client.find("select_hotbar")[-1].params == {"slot": 1}


def test_eat_refuses_a_paused_bridge():
    client = FakeSkillClient(skill_state_dict(food=10, paused=True, pause_reason=PauseReason.API_PAUSED))
    with pytest.raises(skills_cli.BridgePaused):
        run(make_skills(client).eat())


# ---------------------------------------------------------------------------
# deposit / withdraw / gather_wood --target 64 (1.2.0)
# ---------------------------------------------------------------------------


def test_deposit_and_withdraw_preserve_item_conservation():
    blocks = ground_blocks() + [
        make_block(
            "minecraft:chest",
            0,
            "Chest",
            (11, 62, -4),
            1.5,
            tier=0,
            tier_name="INTERACTIVE",
            solid=True,
        )
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks))
    skills = make_skills(client)

    # Default inventory starts with 8 Oak Wood in slot 14; keep 2 -> deposit 6
    dep = run(skills.deposit("log", keep=2))
    assert dep["ok"] is True
    assert dep["moved"] == 6
    assert dep["before"] == 8
    assert dep["after"] == 2
    assert client.chest_items[0]["count"] == 6

    # Withdraw 4 back into inventory
    wdr = run(skills.withdraw("log", count=4))
    assert wdr["ok"] is True
    assert wdr["moved"] == 4
    assert wdr["after"] == 6
    assert client.chest_items[0]["count"] == 2


def test_gather_wood_64_spirals_discovers_distant_trees_eats_and_batch_deposits():
    # Large flat grass world from x=-10..65, z=-30..30; ZERO trees within initial 28-block radius of (10, -4)!
    blocks = ground_blocks(cx=25, cz=-4, feet=62, radius=42)
    # Base chest right next to spawn at (11, 62, -4)
    blocks.append(
        make_block(
            "minecraft:chest",
            0,
            "Chest",
            (11, 62, -4),
            1.4,
            tier=0,
            tier_name="INTERACTIVE",
            solid=True,
        )
    )
    # Distant forest stands at x=46..52 (36..42 blocks east — requires spiral exploration!)
    # 4 trees * 4 logs * 4 logs/block = 64+ wood
    for tree_x, tree_z in ((46, -4), (48, -2), (50, -5), (52, -3), (47, 2)):
        blocks.extend(wood_blocks(trunk=(tree_x, 62, tree_z), height=4))

    client = FakeSkillClient(
        skill_state_dict(pos=(10.5, 63.62, -3.5), food=11, blocks=blocks),
        speed=3.2,
        filter_by_player_radius=True,
        auto_pickup_mined_logs=4,
    )
    skills = make_skills(client)
    result = run(
        skills.gather_wood(
            target=64,
            radius=20,
            max_search_radius=60,
            batch_size=24,
        )
    )

    assert result["ok"] is True
    assert result["total_gathered"] >= 64
    assert result["waypoints_visited"] >= 1, "must have spiraled outward to find distant trees"
    assert result["deposited_wood"] >= 24, "must have returned to base chest mid-run to deposit a batch"
    assert result["deposit_trips"] >= 1
    assert "use_item" in client.action_names(), "must have auto-eaten when food started at 11"


def test_gather_wood_aborts_immediately_when_hurt():
    blocks = ground_blocks() + wood_blocks(height=4)
    client = FakeSkillClient(
        skill_state_dict(blocks=blocks),
        auto_pickup_mined_logs=1,
    )
    client.hurt_after(4)
    with pytest.raises(skills_cli.EmergencyAbort) as excinfo:
        run(make_skills(client).gather_wood(target=32))
    assert excinfo.value.exit_code == 2
    assert "stop_all" in client.action_names()


def test_gather_wood_stops_safely_on_nightfall():
    blocks = ground_blocks() + wood_blocks(height=4)
    client = FakeSkillClient(
        skill_state_dict(pos=(25.5, 63.62, -3.5), world_time=13500, blocks=blocks),
        speed=2.5,
    )
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).gather_wood(target=64))
    assert "NIGHTFALL_SAFETY" in str(excinfo.value)


def test_eat_requires_a_world():
    state = skill_state_dict(food=10)
    state["inWorld"] = False
    state["player"] = None
    client = FakeSkillClient(state)
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(client).eat())
    assert "NOT_IN_WORLD" in str(excinfo.value)
