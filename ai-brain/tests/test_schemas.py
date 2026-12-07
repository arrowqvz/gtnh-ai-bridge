"""Protocol model tests: the Pydantic models must mirror ``protocol/schema.json``."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from brain.samples import (
    error_response,
    hello_event,
    make_item,
    manual_override_event,
    ping_response,
    safety_pause_event,
    sample_not_in_world_dict,
    sample_state,
    sample_state_dict,
    state_response,
)
from brain.schemas import (
    ACTION_PARAM_MODELS,
    ActionName,
    BridgeEvent,
    BridgeRequest,
    BridgeRequestRejected,
    BridgeResponse,
    CloseGuiParams,
    Command,
    ErrorCode,
    EventName,
    HitType,
    ItemInfo,
    LookAtParams,
    MoveStepParams,
    OpenGuiInfo,
    PauseReason,
    ProtocolError,
    SelectHotbarParams,
    SendChatParams,
    StateSnapshot,
    StopAllParams,
    WindowClickBatchParams,
    WindowClickParams,
    build_action_request,
    parse_action_params,
    parse_server_message,
    parse_state_snapshot,
)

EXAMPLE_PARAMS = {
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
    ActionName.STOP_ALL: {"reason": "test"},
}


# ---------------------------------------------------------------------------
# Schema parity
# ---------------------------------------------------------------------------


def test_enums_match_protocol_schema(protocol_schema):
    definitions = protocol_schema["definitions"]
    messages = protocol_schema["messages"]

    assert {member.value for member in PauseReason} == set(definitions["PauseReason"]["enum"])
    assert {member.value for member in ActionName} == set(
        messages["clientToServer"]["properties"]["action"]["enum"]
    )
    assert {member.value for member in EventName} == set(
        messages["serverToClientEvent"]["properties"]["event"]["enum"]
    )
    assert {member.value for member in Command} == set(messages["clientToServer"]["properties"]["cmd"]["enum"])
    assert {member.value for member in ErrorCode} == set(
        messages["serverToClientResponse"]["properties"]["error"]["properties"]["code"]["enum"]
    )
    assert {member.value for member in HitType} == set(
        definitions["CrosshairInfo"]["properties"]["hitType"]["enum"]
    )
    assert len(ActionName) == 18


@pytest.mark.parametrize(
    "model, schema_definition",
    [
        (StateSnapshot, "StateSnapshot"),
        (ItemInfo, "ItemInfo"),
    ],
)
def test_model_required_fields_match_schema(model, schema_definition, protocol_schema):
    schema_required = set(protocol_schema["definitions"][schema_definition]["required"])
    model_required = {
        (field.alias or name) for name, field in model.model_fields.items() if field.is_required()
    }
    assert model_required == schema_required


def test_message_required_fields_match_schema(protocol_schema):
    messages = protocol_schema["messages"]
    for model, required in (
        (BridgeRequest, messages["clientToServer"]["required"]),
        (BridgeResponse, messages["serverToClientResponse"]["required"]),
        (BridgeEvent, messages["serverToClientEvent"]["required"]),
    ):
        model_required = {
            (field.alias or name) for name, field in model.model_fields.items() if field.is_required()
        }
        # 'type' is a const discriminator: the schema requires it, the model defaults it.
        assert model_required == set(required) - {"type"}


# ---------------------------------------------------------------------------
# Items / state
# ---------------------------------------------------------------------------


def test_gt_tool_stats_durability():
    item = ItemInfo.model_validate(
        make_item(
            "gregtech:gt.metatool.01",
            0,
            1,
            "Bronze Wrench",
            slot=1,
            damage=38,
            max_damage=100,
            tool_material="Bronze",
        )
    )
    assert item.is_gt_tool is True
    assert item.is_damageable is True
    assert item.durability_max == 100
    assert item.durability_remaining == 62
    assert item.durability_percent == 62.0
    assert item.registry_id == "gregtech:gt.metatool.01:0"
    assert item.model_dump(by_alias=True)["maxDamage"] == 100
    assert item.model_dump(by_alias=True)["toolMaterial"] == "Bronze"


def test_vanilla_durability_and_missing_stats():
    vanilla = ItemInfo.model_validate(
        make_item("minecraft:stone_pickaxe", 0, 1, "Stone Pickaxe", damage=60, max_damage=132)
    )
    assert vanilla.is_gt_tool is False
    assert vanilla.durability_remaining == 72
    assert round(vanilla.durability_percent, 2) == pytest.approx(54.55, abs=0.01)

    bare = ItemInfo.model_validate(make_item("minecraft:stick", 0, 8, "Stick"))
    assert bare.damage is None and bare.max_damage is None
    assert bare.durability_remaining is None
    assert bare.durability_percent is None
    assert bare.is_damageable is False


def test_state_snapshot_roundtrip(state):
    payload = sample_state_dict()
    dumped = state.model_dump(mode="json", by_alias=True, exclude_none=True)
    for key in ("inWorld", "tick", "paused", "pauseReason"):
        assert key in dumped
    assert dumped["player"]["heldSlot"] == payload["player"]["heldSlot"]
    assert dumped["inventory"]["cursorItem"]["item"] == "minecraft:planks"
    assert len(dumped["nearbyBlocks"]) == len(payload["nearbyBlocks"])
    assert state.held_item is not None and state.held_item.slot == payload["player"]["heldSlot"]
    assert state.gui_open is True
    assert len(state.open_gui.occupied_slots) == 3
    assert state.open_gui.empty_slot_count == 7
    assert state.cursor_item is not None
    assert state.find_block([11, 64, -4]) is not None


def test_state_without_world_has_optional_sections():
    snapshot = StateSnapshot.model_validate(sample_not_in_world_dict())
    assert snapshot.in_world is False
    assert snapshot.player is None
    assert snapshot.inventory is None
    assert snapshot.cursor_item is None
    assert snapshot.held_item is None
    assert snapshot.gui_open is False


def test_open_gui_null_container_items_validate():
    payload = sample_state_dict()
    payload["openGui"]["containerSlots"] = [
        {"slotNumber": 0, "item": None},
        {"slotNumber": 1, "item": make_item("minecraft:torch", 0, 3, "Torch", slot=1)},
    ]
    snapshot = StateSnapshot.model_validate(payload)
    assert snapshot.open_gui.container_slots[0].item is None
    assert len(snapshot.open_gui.occupied_slots) == 1


def test_parse_state_snapshot_accepts_json_text():
    snapshot = parse_state_snapshot(json.dumps(sample_state_dict()))
    assert snapshot.tick == 1234
    with pytest.raises(ProtocolError):
        parse_state_snapshot({"tick": 1})


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


def test_parse_server_message_distinguishes_events_and_responses():
    event = parse_server_message(json.dumps(hello_event()))
    assert isinstance(event, BridgeEvent)
    assert event.event is EventName.BRIDGE_HELLO
    assert event.is_hello
    # BRIDGE_HELLO only reports the safe default, it is not an emergency takeover.
    assert event.is_emergency_takeover is False

    safety = parse_server_message(json.dumps(safety_pause_event()))
    assert isinstance(safety, BridgeEvent)
    assert safety.is_safety_pause and safety.pause_reason is PauseReason.PLAYER_DIED
    assert safety.is_emergency_takeover

    manual = parse_server_message(json.dumps(manual_override_event(True)))
    assert manual.is_manual_override
    assert manual.pause_reason is PauseReason.USER_HOTKEY_F8

    response = parse_server_message(json.dumps(ping_response("req-7")))
    assert isinstance(response, BridgeResponse)
    assert response.req_id == "req-7"
    assert response.ok is True


@pytest.mark.parametrize(
    "raw",
    [
        "not json at all",
        '{"type": "what"}',
        '{"type": "response", "reqId": "x"}',
        '{"type": "event", "paused": true}',
        "[]",
    ],
)
def test_parse_server_message_rejects_malformed_frames(raw):
    with pytest.raises(ProtocolError):
        parse_server_message(raw)


def test_bridge_request_documents():
    ping = BridgeRequest(req_id="r1", cmd=Command.PING)
    assert ping.model_dump(mode="json", by_alias=True, exclude_none=True) == {
        "type": "request",
        "reqId": "r1",
        "cmd": "ping",
    }

    with pytest.raises(ValidationError):
        BridgeRequest(req_id="r2", cmd=Command.ACTION)

    with pytest.raises(ValidationError):
        BridgeRequest(req_id="r3", cmd=Command.PING, action=ActionName.LOOK_AT)

    with pytest.raises(ValidationError):
        BridgeRequest(type="event", req_id="r4", cmd=Command.PING)


def test_bridge_response_rejection_and_state_parsing():
    rejected = BridgeResponse.model_validate(error_response("r1", "AI_PAUSED", "paused"))
    assert rejected.ok is False
    assert rejected.error_code is ErrorCode.AI_PAUSED
    assert "AI_PAUSED" in rejected.error_text
    with pytest.raises(BridgeRequestRejected) as excinfo:
        rejected.require_ok()
    assert excinfo.value.code is ErrorCode.AI_PAUSED

    ok_state = BridgeResponse.model_validate(state_response("r2"))
    snapshot = ok_state.state()
    assert snapshot is not None
    assert snapshot.tick == 1234 and snapshot.in_world is True


# ---------------------------------------------------------------------------
# Atomic action parameter models
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", list(ActionName))
def test_every_action_has_a_params_model(action):
    assert action in ACTION_PARAM_MODELS
    parsed = parse_action_params(action, EXAMPLE_PARAMS[action])
    assert parsed.action is action
    request = build_action_request(f"req-{action.value}", action, EXAMPLE_PARAMS[action])
    wire = request.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert wire["cmd"] == "action"
    assert wire["action"] == action.value
    assert isinstance(wire["params"], dict)


@pytest.mark.parametrize(
    "action, params",
    [
        (ActionName.SELECT_HOTBAR, {"slot": 9}),
        (ActionName.SELECT_HOTBAR, {"slot": -1}),
        (ActionName.LOOK_AT, {}),
        (ActionName.MOVE_STEP, {}),
        (ActionName.INTERACT_BLOCK, {"side": 6}),
        (ActionName.WINDOW_CLICK_BATCH, {"clicks": []}),
        (ActionName.WINDOW_CLICK, {"slot": -1}),
        (ActionName.USE_ITEM, {"ticks": 0}),
    ],
)
def test_invalid_action_params_are_rejected(action, params):
    with pytest.raises((ValidationError, ValueError)):
        build_action_request("bad", action, params)


def test_action_param_specifics():
    look = LookAtParams(yaw=90.0, pitch=0.0)
    assert look.to_params() == {"yaw": 90.0, "pitch": 0.0}

    move = MoveStepParams(direction="forward", ticks=5, sprint=True)
    assert move.to_params() == {"direction": "forward", "ticks": 5, "sprint": True}

    batch = WindowClickBatchParams(clicks=[{"slot": 1, "button": 0}], delay_ticks=2)
    assert batch.to_params()["clicks"] == [{"slot": 1}]
    assert batch.to_params()["delayTicks"] == 2

    stop = StopAllParams()
    assert stop.to_params() == {}

    close = CloseGuiParams()
    assert close.to_params() == {}

    selected = SelectHotbarParams(slot=8)
    assert selected.to_params() == {"slot": 8}

    # camelCase input is accepted as well (wire params).
    mine = parse_action_params(ActionName.MINE_BLOCK, {"pos": [1, 64, 2], "maxTicks": 5})
    assert mine.to_params()["maxTicks"] == 5


def test_action_request_uses_fresh_req_ids_uniqueness():
    first = build_action_request("a", ActionName.STOP_ALL)
    second = build_action_request("b", ActionName.STOP_ALL)
    assert first.req_id != second.req_id
    assert first.cmd is Command.ACTION


def test_window_click_hotbar_buttons_and_v131_item_gui_fields():
    swap = WindowClickParams(slot=12, button=8, mode=2)
    assert swap.to_params() == {"slot": 12, "button": 8, "mode": 2}
    with pytest.raises(ValidationError):
        WindowClickParams(slot=12, button=9, mode=2)

    tic_tool = ItemInfo.model_validate(
        {
            "item": "TConstruct:pickaxe",
            "meta": 0,
            "count": 1,
            "displayName": "Flint Pickaxe",
            "tinkersHarvestLevel": 1,
            "tinkersToolLevel": 2,
            "tinkersToolXp": 42,
            "tinkersBroken": True,
            "tinkersModifiers": 3,
        }
    )
    assert tic_tool.tinkers_harvest_level == 1
    assert tic_tool.tinkers_tool_level == 2
    assert tic_tool.tinkers_tool_xp == 42
    assert tic_tool.tinkers_broken is True
    assert tic_tool.tinkers_modifiers == 3

    lunchbag = ItemInfo.model_validate(
        {
            "item": "SpiceOfLife:lunchbag",
            "meta": 0,
            "count": 1,
            "displayName": "Lunch Bag",
            "isFood": True,
            "isFoodContainer": True,
            "lunchbagContents": [{"item": "minecraft:bread", "meta": 0, "count": 2, "displayName": "Bread"}],
        }
    )
    assert lunchbag.is_food_container is True
    assert len(lunchbag.lunchbag_contents) == 1

    gui = OpenGuiInfo.model_validate(
        {
            "isOpen": True,
            "windowId": 4,
            "guiClass": "tconstruct.tools.gui.ToolStationGui",
            "guiMeta": {"stationKind": "tinkers_tool_station", "isTinkersGui": True},
            "containerSlots": [
                {
                    "slotNumber": 0,
                    "isPlayerInventory": False,
                    "isPhantom": True,
                    "slotGroup": "filter",
                    "item": None,
                }
            ],
        }
    )
    assert gui.gui_meta == {"stationKind": "tinkers_tool_station", "isTinkersGui": True}
    assert gui.container_slots[0].is_phantom is True
    assert gui.container_slots[0].slot_group == "filter"

    chat = SendChatParams(message="  /home  ")
    assert chat.to_params() == {"message": "/home"}
    with pytest.raises(ValidationError):
        SendChatParams(message="hello\n/op")
    with pytest.raises(ValidationError):
        SendChatParams(message="a" * 101)
    assert Command.GET_RECIPES.value == "get_recipes"
