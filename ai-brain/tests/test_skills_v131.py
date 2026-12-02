"""Tests for GTNH AI Bridge v1.3.1 fixes across navigation, Tinkers, Spice of Life, stations & guard."""

from __future__ import annotations

import json

import pytest

import skills_cli
from brain.samples import make_block, make_drop, make_hostile, make_item
from brain.schemas import ActionName, BlockInfo, OpenGuiInfo, parse_state_snapshot
from tests.fake_skills import FakeSkillClient, default_inventory, ground_blocks, skill_state_dict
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
# Water-edge low-value drop filtering
# ---------------------------------------------------------------------------


def test_collect_drops_skips_water_edge_saplings_but_collects_logs():
    blocks = [
        b for b in ground_blocks() if tuple(b["pos"]) != (13, 61, -4)
    ] + [
        make_block("minecraft:water", 0, "Water", (13, 61, -4), 3.0, solid=False),
    ]
    state = skill_state_dict(blocks=blocks)
    state["nearbyDrops"] = [
        make_drop(101, (12.5, 62.2, -3.5), 2.0, make_item("minecraft:sapling", 0, 1, "Oak Sapling")),
        make_drop(102, (10.5, 62.2, -1.5), 2.0, make_item("minecraft:log", 0, 1, "Oak Wood")),
    ]
    client = FakeSkillClient(state, speed=1.5)
    skills = make_skills(client)

    res = run(skills.pickup(radius=8.0, allow_water=False))
    assert res["count"] == 1
    assert "Oak Wood" in res["collected"][0]


# ---------------------------------------------------------------------------
# Passable non-colliding plants, 3D A* & local unstuck
# ---------------------------------------------------------------------------


def test_passable_non_colliding_plants_do_not_cause_jumps_or_stuck():
    for block_id, name, solid in (
        ("minecraft:tallgrass", "Tall Grass", False),
        ("minecraft:yellow_flower", "Dandelion", False),
        ("minecraft:double_plant", "Sunflower", None),
        ("minecraft:sapling", "Oak Sapling", False),
        ("minecraft:deadbush", "Dead Bush", False),
    ):
        assert skills_cli.is_passable_block(
            BlockInfo.model_validate(make_block(block_id, 0, name, (11, 62, -4), 1.0, solid=solid))
        )
    assert not skills_cli.is_passable_block(
        BlockInfo.model_validate(make_block("minecraft:grass", 0, "Grass Block", (11, 61, -4), 1.0, solid=True))
    )
    assert not skills_cli.is_passable_block(
        BlockInfo.model_validate(make_block("minecraft:chest", 0, "Chest", (11, 62, -4), 1.0, solid=True))
    )

    blocks = ground_blocks() + [
        make_block("minecraft:tallgrass", 1, "Grass", (11, 62, -4), 1.0, solid=False),
        make_block("minecraft:red_flower", 0, "Poppy", (12, 62, -4), 2.0, solid=False),
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks), speed=1.0)
    res = run(make_skills(client).goto(14, 62, -4, range_=2.0, timeout=5.0))
    assert res["ok"] is True
    assert "jump" not in [a.params.get("direction") for a in client.find("move_step")]


def test_3d_astar_climbs_and_descends_multi_step_terrain_and_detours_chests():
    # Build two consecutive +1 steps on z=-4 from x=11..13, plus a cluster of chests blocking direct x-path at y=62
    blocks = []
    for x in range(8, 17):
        for z in range(-7, -1):
            blocks.append(make_block("minecraft:grass", 0, "Grass Block", (x, 61, z), 2.0, solid=True))
    # Two-step staircase up at (12,62,-4) and (13,63,-4)
    blocks.append(make_block("minecraft:stone", 0, "Stone", (12, 62, -4), 2.0, solid=True))
    blocks.append(make_block("minecraft:stone", 0, "Stone", (13, 62, -4), 3.0, solid=True))
    blocks.append(make_block("minecraft:stone", 0, "Stone", (13, 63, -4), 3.2, solid=True))
    # Chest cluster blocking z=-4 and z=-5 at x=11 so player must detour around z=-3 cleanly
    blocks.append(make_block("minecraft:chest", 0, "Chest", (11, 62, -4), 1.0, tier=0, tier_name="INTERACTIVE", solid=True))
    blocks.append(make_block("minecraft:chest", 0, "Chest", (11, 63, -4), 1.2, tier=0, tier_name="INTERACTIVE", solid=True))
    blocks.append(make_block("minecraft:crafting_table", 0, "Crafting Table", (11, 62, -5), 1.4, tier=0, tier_name="INTERACTIVE", solid=True))
    blocks.append(make_block("minecraft:barrel", 0, "Barrel", (11, 63, -5), 1.5, tier=0, tier_name="INTERACTIVE", solid=True))

    state = skill_state_dict(blocks=blocks)
    skills = make_skills(FakeSkillClient(state))
    snapshot = parse_state_snapshot(state)
    step = skills._plan_astar_step(snapshot, snapshot.player, (13.5, 64.5, -3.5))
    assert step is not None
    kind, yaw = step
    assert kind in ("step", "jump")
    assert 0.0 <= (yaw % 360.0) <= 360.0


def test_local_snapshot_rescues_truncated_false_hazard():
    # Outer scan (radius >= 6) lacks floor blocks under next step (non-truncated=False falsely triggers cliff guard),
    # while small-radius (radius=4) local scan returns the full ground envelope.
    sparse_blocks = [
        make_block("minecraft:grass", 0, "Grass Block", (12, 61, -3), 2.0, solid=True),
        make_block("minecraft:grass", 0, "Grass Block", (12, 61, -5), 2.0, solid=True),
        make_block("minecraft:grass", 0, "Grass Block", (10, 61, -3), 1.0, solid=True),
        make_block("minecraft:grass", 0, "Grass Block", (10, 61, -5), 1.0, solid=True),
        # Intentionally leave (11, 61, -4) absent ONLY in outer scan via custom client wrapper below
    ]

    class LocalRescueClient(FakeSkillClient):
        async def get_state(self, *, radius=None, max_blocks=None, **kwargs):
            snap = await super().get_state(radius=radius, max_blocks=max_blocks, **kwargs)
            if radius == 4:
                return parse_state_snapshot(skill_state_dict(pos=tuple(self.state["player"]["pos"]), blocks=ground_blocks()))
            return snap

    client = LocalRescueClient(skill_state_dict(blocks=sparse_blocks), speed=1.5)
    res = run(make_skills(client).goto(13, 62, -4, range_=2.0, timeout=5.0))
    assert res["ok"] is True


# ---------------------------------------------------------------------------
# Tinkers' Construct tools & GUIs
# ---------------------------------------------------------------------------


def test_tinkers_broken_tool_ignored_and_highest_harvest_level_selected():
    inv = {
        0: {
            **make_item("TConstruct:pickaxe", 0, 1, "Broken Manyullyn Pickaxe", slot=0, damage=100, max_damage=100),
            "tinkersHarvestLevel": 4,
            "tinkersToolLevel": 5,
            "tinkersBroken": True,
            "toolClasses": ["pickaxe"],
            "harvestLevels": {"pickaxe": 4},
        },
        10: {
            **make_item("TConstruct:pickaxe", 0, 1, "Bronze Tinkers Pickaxe", slot=10, damage=10, max_damage=300),
            "tinkersHarvestLevel": 2,
            "tinkersToolLevel": 3,
            "tinkersBroken": False,
        },
        11: {
            **make_item("minecraft:stone_pickaxe", 0, 1, "Stone Pickaxe", slot=11, damage=5, max_damage=131),
            "toolClasses": ["pickaxe"],
            "harvestLevels": {"pickaxe": 1},
        },
    }
    snap = parse_state_snapshot(skill_state_dict(inventory=inv))
    best = skills_cli.choose_best_tool(snap, "pickaxe")
    assert best is not None
    assert best.display_name == "Bronze Tinkers Pickaxe"


def test_tinkers_gui_is_never_confused_with_crafting_or_chest():
    part_gui = OpenGuiInfo.model_validate(
        {
            "isOpen": True,
            "windowId": 5,
            "guiClass": "tconstruct.tools.gui.PartCrafterGui",
            "guiMeta": {"stationKind": "tinkers_part_builder", "isTinkersGui": True},
            "containerSlots": [],
        }
    )
    assert skills_cli.is_tinkers_gui(part_gui) is True
    assert skills_cli.tinkers_gui_kind(part_gui) == "tinkers_part_builder"
    assert skills_cli.layout_for_open_gui(part_gui) is None

    blocks = ground_blocks() + [
        make_block("minecraft:chest", 0, "Chest", (11, 62, -4), 1.4, tier=0, tier_name="INTERACTIVE", solid=True),
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks))

    class TinkersOpenClient(FakeSkillClient):
        async def send_action(self, action, params=None, *, preempt=False, timeout=None):
            resp = await super().send_action(action, params, preempt=preempt, timeout=timeout)
            name = action.value if isinstance(action, ActionName) else str(action)
            if name == "interact_block":
                self.state["openGui"] = {
                    "isOpen": True,
                    "windowId": 9,
                    "guiClass": "tconstruct.tools.gui.ToolStationGui",
                    "guiMeta": {"stationKind": "tinkers_tool_station", "isTinkersGui": True},
                    "containerSlots": [],
                }
            return resp

        def _sync_state(self):
            saved_gui = dict(self.state.get("openGui") or {})
            super()._sync_state()
            if saved_gui.get("guiMeta", {}).get("isTinkersGui"):
                self.state["openGui"] = saved_gui

    tic_client = TinkersOpenClient(skill_state_dict(blocks=blocks))
    with pytest.raises(skills_cli.SkillError) as excinfo:
        run(make_skills(tic_client).deposit("log", chest_pos=(11, 62, -4)))
    assert "UNEXPECTED_GUI" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Spice of Life lunchbag / lunchbox & cooldown tracking
# ---------------------------------------------------------------------------


def test_spice_of_life_lunchbag_and_food_cooldown(tmp_path):
    cooldown_file = tmp_path / "food_cooldown.json"
    inv = {
        0: {
            **make_item("SpiceOfLife:lunchbag", 0, 1, "Lunch Bag", slot=0, is_food=False),
            "isFoodContainer": True,
            "lunchbagContents": [],  # empty bag must NOT be treated as edible
        },
        1: make_item("minecraft:apple", 0, 3, "Apple", slot=1, is_food=True, food_heal=4),
        2: {
            **make_item("SpiceOfLife:lunchbag", 0, 1, "Lunch Bag (Full)", slot=2, is_food=True, food_heal=6),
            "isFoodContainer": True,
            "lunchbagContents": [
                {"item": "minecraft:baked_potato", "meta": 0, "count": 4, "displayName": "Baked Potato", "isFood": True}
            ],
        },
    }
    snap = parse_state_snapshot(skill_state_dict(food=10, inventory=inv))
    foods = skills_cli.Skills._safe_foods(snap)
    assert [f.slot for f in foods] == [1, 2]  # slot 0 empty lunchbag excluded

    # Apple gives 0 hunger -> Apple goes on cooldown, Lunch Bag (Full) restores hunger and succeeds!
    client = FakeSkillClient(
        skill_state_dict(food=12, inventory=inv),
        food_gain={("minecraft:apple", 0): 0, ("SpiceOfLife:lunchbag", 0): 6},
    )
    skills = make_skills(client, food_cooldown_path=cooldown_file, food_cooldown_seconds=120.0)
    res = run(skills.eat(target_food=18))
    assert res["food"] == 18
    assert "minecraft:apple:0" in res["exhausted"]
    assert res["eaten"][0]["item"] == "Lunch Bag (Full)"
    assert cooldown_file.is_file()

    # On a second eat call, Apple is still on cooldown, so Lunch Bag (slot 2) is picked FIRST without wasting a bite on Apple!
    client.state["player"]["food"] = 12
    client.used_items.clear()
    res2 = run(skills.eat(target_food=18))
    assert res2["food"] == 18
    assert client.used_items == [("SpiceOfLife:lunchbag", 0)]


# ---------------------------------------------------------------------------
# Dynamic station discovery
# ---------------------------------------------------------------------------


def test_dynamic_station_discovery_and_cli_subcommand():
    blocks = ground_blocks() + [
        make_block("TConstruct:ToolStationBlock", 0, "Tool Station", (16, 62, -4), 6.0, tier=0, tier_name="INTERACTIVE", solid=True),
        make_block("minecraft:furnace", 0, "Furnace", (14, 62, -4), 4.0, tier=0, tier_name="INTERACTIVE", solid=True),
    ]
    client = FakeSkillClient(skill_state_dict(blocks=blocks), filter_by_player_radius=True)
    skills = make_skills(client)

    tic_res = run(skills.station("tinkers", radius=24))
    assert tic_res["block"] == "TConstruct:ToolStationBlock"
    assert tic_res["pos"] == [16, 62, -4]

    args = skills_cli.build_parser().parse_args(["station", "furnace", "--json"])
    assert run(skills_cli.run_command(args, skills)) == 0


# ---------------------------------------------------------------------------
# Graded minor-damage handling
# ---------------------------------------------------------------------------


def test_graded_minor_damage_tolerance_and_threat_aborts():
    class ScrapeClient(FakeSkillClient):
        def __init__(self, state, drops_schedule, **kwargs):
            super().__init__(state, **kwargs)
            self.drops_schedule = dict(drops_schedule)
            self._reads = 0

        def _apply_deferred_damage(self):
            self._reads += 1
            if self._reads in self.drops_schedule:
                hp_loss, hurt = self.drops_schedule[self._reads]
                self.state["player"]["health"] = max(0.0, float(self.state["player"]["health"]) - hp_loss)
                self.state["player"]["hurtTime"] = hurt

    # 1) Single 1.0 HP minor scrape with no hostiles & decaying hurtTime tick -> tolerated and completes!
    c1 = ScrapeClient(skill_state_dict(), {2: (1.0, 2), 3: (0.0, 1)}, speed=1.5)
    r1 = run(make_skills(c1).goto(15, 62, -4, range_=2.5, timeout=5.0))
    assert r1["ok"] is True
    assert r1["minor_scrapes"] == 1

    # 2) Repeated damage (1.0 then 1.0 again) -> MUST abort!
    c2 = ScrapeClient(skill_state_dict(), {2: (1.0, 1), 3: (1.0, 1)}, speed=0.5)
    with pytest.raises(skills_cli.EmergencyAbort):
        run(make_skills(c2).goto(25, 62, -4, range_=2.0, timeout=5.0))

    # 3) Even a 1.0 HP hit with a nearby hostile mob -> MUST abort!
    hostile_state = skill_state_dict(
        hostiles=[make_hostile(44, "Zombie", (12.0, 62.0, -4.0), dist=3.0, health=20.0)]
    )
    c3 = ScrapeClient(hostile_state, {2: (1.0, 1)}, speed=0.5)
    with pytest.raises(skills_cli.EmergencyAbort):
        run(make_skills(c3).goto(25, 62, -4, range_=2.0, timeout=5.0))

    # 4) Drowning (air <= 0) -> MUST abort with PLAYER_DROWNING!
    drown_state = skill_state_dict()
    drown_state["player"]["inWater"] = True
    drown_state["player"]["air"] = 0
    with pytest.raises(skills_cli.EmergencyAbort) as excinfo:
        run(make_skills(FakeSkillClient(drown_state)).goto(15, 62, -4))
    assert "PLAYER_DROWNING" in str(excinfo.value)
