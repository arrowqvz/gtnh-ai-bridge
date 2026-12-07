"""Protocol v1.1.0 sync tests for the ``brain`` package.

Covers the new enums, models, action, bridge-client helpers, compressor
sections, planner catalog and monitor expectations added by the 1.1.0 spec.
"""

from __future__ import annotations

import pytest

from brain.bridge_client import BridgeClient
from brain.compressor import BlockKind, StateCompressor, classify_block
from brain.monitor import Monitor
from brain.planner import ACTION_PARAM_EXAMPLES, SYSTEM_PROMPT, Planner
from brain.samples import (
    make_block,
    make_drop,
    make_hostile,
    make_item,
    sample_state,
    sample_state_dict,
)
from brain.schemas import (
    ACTION_PARAM_MODELS,
    ActionName,
    BlockInfo,
    Command,
    DropInfo,
    ErrorCode,
    HostileInfo,
    ItemInfo,
    OpenInventoryParams,
    PlayerInfo,
    QuestInfo,
    QuestProgress,
    StateSnapshot,
    build_action_request,
    parse_action_params,
    parse_state_snapshot,
)
from tests.helpers import run_async
from tests.mock_bridge import MockBridgeServer, MockHealthServer


# ---------------------------------------------------------------------------
# Enums & models
# ---------------------------------------------------------------------------


def test_v110_enum_members():
    assert ErrorCode.OUT_OF_REACH.value == "OUT_OF_REACH"
    assert Command.GET_QUESTS.value == "get_quests"
    assert ActionName.OPEN_INVENTORY.value == "open_inventory"
    assert ActionName.SCREENSHOT.value == "screenshot"
    assert ActionName.QUEST_ACTION.value == "quest_action"
    assert ActionName.SEND_CHAT.value == "send_chat"
    assert ActionName.SET_FLIGHT.value == "set_flight"
    assert ActionName.OC_INPUT.value == "oc_input"
    assert Command.GET_RECIPES.value == "get_recipes"
    assert Command.GET_INTRO.value == "get_intro"
    assert Command.GET_CHAT.value == "get_chat"
    assert len(ActionName) == 18


def test_item_food_fields_and_defaults():
    item = ItemInfo.model_validate(make_item("minecraft:apple", 0, 2, "Apple"))
    assert item.is_food is False and item.food_heal is None

    food = ItemInfo.model_validate(
        make_item("minecraft:apple", 0, 2, "Apple", is_food=True, food_heal=4)
    )
    assert food.is_food is True
    assert food.food_heal == 4
    assert food.is_edible is True
    dumped = food.model_dump(by_alias=True)
    assert dumped["isFood"] is True and dumped["foodHeal"] == 4


def test_block_v110_fields():
    raw = make_block(
        "minecraft:log",
        0,
        "Oak Wood",
        (1, 62, 2),
        1.5,
        tier=1,
        tier_name="OTHER",
        is_wood=True,
        solid=True,
    )
    block = BlockInfo.model_validate(raw)
    assert block.tier == 1 and block.tier_name == "OTHER"
    assert block.is_wood is True and block.solid is True
    assert block.tier_label == "OTHER"
    assert block.is_safe_ground is True

    bare = BlockInfo.model_validate(make_block("minecraft:stone", 0, "Stone", (0, 0, 0), 1.0))
    assert bare.tier is None and bare.tier_name is None
    assert bare.is_wood is False and bare.solid is None


def test_player_v110_fields_and_helpers():
    payload = sample_state_dict()["player"]
    player = PlayerInfo.model_validate(payload)
    assert player.hurt_time == 0
    assert player.world_time == 6000
    assert player.day_phase == "DAY"
    assert player.feet_y == 62
    assert player.is_hurt is False

    player.world_time = 13000
    assert player.day_phase == "PITCH-BLACK NIGHT DANGER"
    player.hurt_time = 10
    assert player.is_hurt is True


def test_drop_and_hostile_models():
    drop = DropInfo.model_validate(
        make_drop(12, (1.0, 63.0, 2.0), 1.4, make_item("minecraft:stick", 0, 2, "Stick"))
    )
    assert drop.entity_id == 12
    assert drop.item is not None and drop.item.item == "minecraft:stick"
    assert "Stick" in drop.label()

    empty_drop = DropInfo.model_validate({"entityId": 1, "pos": [0.0, 0.0, 0.0]})
    assert empty_drop.dist is None and empty_drop.item is None

    hostile = HostileInfo.model_validate(
        make_hostile(7, "Zombie", (3.0, 64.0, 3.0), dist=4.2, health=18.0)
    )
    assert hostile.health == 18.0
    assert "Zombie" in hostile.label()
    assert HostileInfo.model_validate(
        {"entityId": 2, "name": "Spider", "pos": [0.0, 0.0, 0.0]}
    ).health == 0.0


def test_state_snapshot_parses_drops_and_hostiles():
    payload = sample_state_dict()
    payload["nearbyDrops"] = [make_drop(4, (1.0, 63.0, 1.0), 0.8, make_item("minecraft:apple", 0, 1, "Apple"))]
    payload["nearbyHostiles"] = [make_hostile(5, "Creeper", (2.0, 63.0, 2.0), dist=2.5)]
    snapshot = parse_state_snapshot(payload)
    assert len(snapshot.nearby_drops) == 1
    assert len(snapshot.nearby_hostiles) == 1
    assert snapshot.has_hostiles is True
    assert snapshot.feet_y == 62
    dumped = snapshot.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert dumped["nearbyDrops"][0]["entityId"] == 4
    assert dumped["nearbyHostiles"][0]["name"] == "Creeper"


def test_quest_models():
    quest = QuestInfo.model_validate(
        {"id": "abc", "isComplete": False, "isUnlocked": True, "canClaim": None}
    )
    assert quest.is_unlocked is True and quest.can_claim is None
    progress = QuestProgress.model_validate(
        {"available": True, "quests": [quest.model_dump(by_alias=True)], "questCount": 1}
    )
    assert progress.available is True and len(progress.quests) == 1
    assert QuestProgress.model_validate({"available": False, "quests": []}).quests == []


def test_open_inventory_action_roundtrip():
    assert ActionName.OPEN_INVENTORY in ACTION_PARAM_MODELS
    assert ACTION_PARAM_MODELS[ActionName.OPEN_INVENTORY] is OpenInventoryParams
    parsed = parse_action_params(ActionName.OPEN_INVENTORY, {})
    assert isinstance(parsed, OpenInventoryParams)
    request = build_action_request("req-open", ActionName.OPEN_INVENTORY)
    wire = request.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert wire["action"] == "open_inventory"
    assert wire["params"] == {}


# ---------------------------------------------------------------------------
# Compressor / planner / monitor sync
# ---------------------------------------------------------------------------


def test_compressor_renders_v110_sections():
    payload = sample_state_dict()
    payload["nearbyBlocks"] = [
        make_block(
            "minecraft:log",
            0,
            "Oak Wood",
            (11, 62, -4),
            1.4,
            tier=1,
            tier_name="OTHER",
            is_wood=True,
            solid=True,
        )
    ]
    payload["nearbyDrops"] = [
        make_drop(9, (10.5, 63.0, -3.5), 0.7, make_item("minecraft:log", 0, 2, "Oak Wood"))
    ]
    payload["nearbyHostiles"] = [make_hostile(3, "Zombie", (12.0, 63.0, 0.0), dist=4.0)]
    payload["player"]["hurtTime"] = 5
    payload["inventory"]["cursorItem"] = None
    payload["inventory"]["slots"] = [
        make_item("minecraft:apple", 0, 2, "Apple", slot=0, is_food=True, food_heal=4)
    ]
    payload["openGui"] = {"isOpen": False, "windowId": None, "guiClass": None, "containerSlots": []}
    snapshot = StateSnapshot.model_validate(payload)

    text = StateCompressor().compress(snapshot)
    summary = StateCompressor().summarize(snapshot)

    assert "## Nearby drops (EntityItem)" in text
    assert "Oak Wood" in text
    assert "## Hostiles (safety)" in text
    assert "DANGER: 1 hostile" in text
    assert "WARNING: player is hurt (hurtTime=5)" in text
    assert "worldTime=6000 phase=DAY" in text
    assert "[food +4]" in text
    assert summary["drops"]["total"] == 1
    assert summary["hostiles"]["total"] == 1
    assert summary["nearby"]["terrain_total"] == 0
    assert summary["nearby"]["other_total"] == 1
    # Wood is never merged into the terrain line.
    assert classify_block(snapshot.nearby_blocks[0]) is BlockKind.OTHER


def test_planner_catalog_and_prompt_include_open_inventory():
    catalog = Planner.action_catalog()
    assert set(catalog) == {action.value for action in ActionName}
    assert catalog["open_inventory"]["model"] == "OpenInventoryParams"
    assert all(action in ACTION_PARAM_EXAMPLES for action in ActionName)
    assert "open_inventory" in SYSTEM_PROMPT


def test_monitor_understands_open_inventory_and_out_of_reach():
    closed_gui = {"isOpen": False, "windowId": None, "guiClass": None, "containerSlots": []}
    before_payload = sample_state_dict()
    before_payload["openGui"] = dict(closed_gui)
    before_payload["inventory"]["cursorItem"] = None
    before = StateSnapshot.model_validate(before_payload)

    opened_payload = sample_state_dict()
    opened_payload["inventory"]["cursorItem"] = None
    opened_payload["openGui"] = {
        "isOpen": True,
        "windowId": 0,
        "guiClass": "net.minecraft.client.gui.inventory.GuiInventory",
        "containerSlots": [],
    }
    after = StateSnapshot.model_validate(opened_payload)
    result = Monitor().verify(before, after, ActionName.OPEN_INVENTORY, {})
    assert result.ok is True
    assert "gui_opened" in result.changed

    unchanged = Monitor().verify(before, before, ActionName.OPEN_INVENTORY, {})
    assert unchanged.ok is False
    assert unchanged.correction is not None

    from brain.samples import error_response
    from brain.schemas import BridgeResponse

    response = BridgeResponse.model_validate(
        error_response("r", "OUT_OF_REACH", "too far", paused=False)
    )
    out_of_reach = Monitor().verify(before, before, ActionName.MINE_BLOCK, {}, response=response)
    assert out_of_reach.ok is False
    assert "OUT_OF_REACH" in out_of_reach.reason
    assert out_of_reach.correction is not None and "reach" in out_of_reach.correction.lower()


# ---------------------------------------------------------------------------
# Bridge client v1.1.0 helpers
# ---------------------------------------------------------------------------


def _make_client(server: MockBridgeServer, **kwargs) -> BridgeClient:
    kwargs.setdefault("connect_timeout", 3.0)
    kwargs.setdefault("request_timeout", 3.0)
    kwargs.setdefault("hello_timeout", 3.0)
    return BridgeClient(ws_url=server.ws_url, http_url=server.http_url, **kwargs)


def test_get_state_sends_radius_and_max_blocks():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = _make_client(server)
        try:
            await client.connect()
            await client.get_state(radius=5, max_blocks=50)
            frame = server.received[-1]
            assert frame["cmd"] == "get_state"
            assert frame["params"] == {"radius": 5, "maxBlocks": 50}

            await client.get_state()
            assert "params" not in server.received[-1]

            await client.get_state(radius=3)
            assert server.received[-1]["params"] == {"radius": 3}
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_send_action_preempt_flag():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = _make_client(server)
        try:
            await client.connect()
            response = await client.send_action(ActionName.SELECT_HOTBAR, {"slot": 1}, preempt=True)
            assert response.ok is True
            frame = server.received[-1]
            assert frame["action"] == "select_hotbar"
            assert frame["params"] == {"slot": 1, "preempt": True}

            await client.send_action(ActionName.SELECT_HOTBAR, {"slot": 1})
            assert server.received[-1]["params"] == {"slot": 1}
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_get_quests_over_the_websocket():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = _make_client(server)
        try:
            await client.connect()
            data = await client.get_quests()
            assert data["available"] is True
            assert data["questCount"] == 2
            assert [quest["id"] for quest in data["quests"]] == ["first_quest", "second_quest"]
            assert server.received[-1]["cmd"] == "get_quests"
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_quests_http_helper():
    server = MockHealthServer().start()
    try:
        direct = BridgeClient.quests_http(server.base_url, timeout=2.0)
        assert direct["available"] is True
        endpoint = BridgeClient.quests_http(server.quests_url, timeout=2.0)
        assert endpoint["quests"][0]["id"] == "first_quest"

        async def scenario():
            client = BridgeClient(ws_url="ws://127.0.0.1:1/ws", http_url=server.base_url)
            assert client.quests_url == server.quests_url
            return client.get_quests_http(timeout=2.0)

        payload = run_async(scenario())
        assert payload["questCount"] == 1
    finally:
        server.stop()
