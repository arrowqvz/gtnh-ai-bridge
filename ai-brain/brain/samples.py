"""Deterministic GTNH state fixtures shared by tests and ``self_check``.

The snapshot mimics what ``InventoryScanner`` / ``WorldScanner`` /
``PlayerStateScanner`` emit for a mid-game GTNH player standing next to a
crafting table, with a worn GT tool, an item stuck on the mouse cursor and an
open crafting container.
"""

from __future__ import annotations

from typing import Any

from .schemas import (
    BridgeEvent,
    BridgeResponse,
    EventName,
    PauseReason,
    StateSnapshot,
)

# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------


def make_item(
    item: str,
    meta: int,
    count: int,
    display_name: str,
    *,
    slot: int | None = None,
    damage: int | None = None,
    max_damage: int | None = None,
    tool_material: str | None = None,
    has_nbt: bool | None = None,
    is_food: bool = False,
    food_heal: int | None = None,
) -> dict[str, Any]:
    """Build one schema compliant ``ItemInfo`` document."""

    payload: dict[str, Any] = {
        "item": item,
        "meta": meta,
        "count": count,
        "displayName": display_name,
        "damage": damage,
        "maxDamage": max_damage,
        "toolMaterial": tool_material,
        "hasNbt": (tool_material is not None) if has_nbt is None else has_nbt,
        "isFood": is_food,
        "foodHeal": food_heal,
    }
    if slot is not None:
        payload["slot"] = slot
    return payload


def make_block(
    block: str,
    meta: int,
    display_name: str,
    pos: tuple[int, int, int],
    dist: float,
    *,
    tier: int | None = None,
    tier_name: str | None = None,
    is_wood: bool = False,
    solid: bool | None = None,
) -> dict[str, Any]:
    """Build one schema compliant ``BlockInfo`` document (1.1.0 fields included)."""

    payload: dict[str, Any] = {
        "block": block,
        "meta": meta,
        "displayName": display_name,
        "pos": list(pos),
        "dist": dist,
        "isWood": is_wood,
    }
    if tier is not None:
        payload["tier"] = tier
    if tier_name is not None:
        payload["tierName"] = tier_name
    if solid is not None:
        payload["solid"] = solid
    return payload


def make_drop(
    entity_id: int,
    pos: tuple[float, float, float],
    dist: float | None,
    item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one schema compliant ``DropInfo`` document (1.1.0)."""

    return {"entityId": entity_id, "pos": list(pos), "dist": dist, "item": item}


def make_hostile(
    entity_id: int,
    name: str,
    pos: tuple[float, float, float],
    *,
    dist: float | None = None,
    health: float = 20.0,
) -> dict[str, Any]:
    """Build one schema compliant ``HostileInfo`` document (1.1.0)."""

    return {
        "entityId": entity_id,
        "name": name,
        "pos": list(pos),
        "dist": dist,
        "health": health,
    }


def _terrain_blocks() -> list[dict[str, Any]]:
    """38 boring terrain blocks that the compressor is expected to merge."""

    blocks: list[dict[str, Any]] = []
    x = 0
    for block, meta, name, count in (
        ("minecraft:stone", 0, "Stone", 20),
        ("minecraft:dirt", 0, "Dirt", 12),
        ("minecraft:cobblestone", 0, "Cobblestone", 4),
        ("minecraft:gravel", 0, "Gravel", 2),
    ):
        for _ in range(count):
            blocks.append(make_block(block, meta, name, (x, 63, 5), 1.0 + x * 0.1))
            x += 1
    return blocks


def _interactive_blocks() -> list[dict[str, Any]]:
    """Crafting table, chest and a GT machine the planner should notice first."""

    return [
        make_block("minecraft:crafting_table", 0, "Crafting Table", (11, 64, -4), 1.2),
        make_block("minecraft:chest", 0, "Chest", (8, 64, -6), 3.6),
        make_block("gregtech:gt.blockmachines", 31011, "Basic Macerator", (6, 64, -2), 4.8),
    ]


def _other_blocks() -> list[dict[str, Any]]:
    """A decorative block that is neither terrain nor interactive."""

    return [make_block("chisel:marble", 0, "Marble", (13, 65, -1), 2.7)]


def _inventory_slots() -> list[dict[str, Any]]:
    return [
        make_item("minecraft:torch", 0, 12, "Torch", slot=0),
        make_item(
            "gregtech:gt.metatool.01",
            0,
            1,
            "Bronze Wrench",
            slot=1,
            damage=38,
            max_damage=100,
            tool_material="Bronze",
            has_nbt=True,
        ),
        make_item("minecraft:crafting_table", 0, 1, "Crafting Table", slot=2),
        make_item(
            "gregtech:gt.metatool.01",
            8,
            1,
            "Bronze Pickaxe",
            slot=3,
            damage=1200,
            max_damage=2400,
            tool_material="Bronze",
            has_nbt=True,
        ),
        make_item("minecraft:planks", 0, 32, "Oak Wood Planks", slot=5),
        make_item("minecraft:stick", 0, 8, "Stick", slot=6),
        make_item("minecraft:stone_pickaxe", 0, 1, "Stone Pickaxe", slot=9, damage=60, max_damage=132),
        make_item("minecraft:cobblestone", 0, 64, "Cobblestone", slot=10),
    ]


def _container_slots() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    contents: dict[int, dict[str, Any] | None] = {
        0: None,
        1: make_item("minecraft:planks", 0, 2, "Oak Wood Planks"),
        2: make_item("minecraft:planks", 0, 2, "Oak Wood Planks"),
        3: make_item("minecraft:stick", 0, 4, "Stick"),
        4: None,
        5: None,
        6: None,
        7: None,
        8: None,
        9: None,
    }
    for slot_number in range(10):
        entries.append({"slotNumber": slot_number, "item": contents.get(slot_number)})
    return entries


# ---------------------------------------------------------------------------
# Public fixtures
# ---------------------------------------------------------------------------


def sample_state_dict() -> dict[str, Any]:
    """A complete, schema valid ``StateSnapshot`` (paused in the safe default)."""

    return {
        "inWorld": True,
        "tick": 1234,
        "paused": False,
        "pauseReason": "NONE",
        "activeAction": None,
        "player": {
            "pos": [10.5, 64.0, -3.5],
            "motion": [0.0, 0.0, 0.0],
            "yaw": 90.0,
            "pitch": 15.0,
            "health": 17.0,
            "maxHealth": 20.0,
            "food": 18,
            "saturation": 2.5,
            "heldSlot": 3,
            "onGround": True,
            "isDead": False,
            "dimension": 0,
            "hurtTime": 0,
            "worldTime": 6000,
        },
        "crosshair": {
            "hitType": "BLOCK",
            "pos": [11, 64, -4],
            "side": 2,
            "block": "minecraft:crafting_table",
            "meta": 0,
            "displayName": "Crafting Table",
        },
        "nearbyBlocks": _interactive_blocks() + _terrain_blocks() + _other_blocks(),
        "nearbyDrops": [
            make_drop(
                501,
                (10.5, 63.9, -2.5),
                1.1,
                make_item("minecraft:stick", 0, 2, "Stick"),
            )
        ],
        "nearbyHostiles": [],
        "inventory": {
            "cursorItem": make_item("minecraft:planks", 0, 2, "Oak Wood Planks"),
            "slots": _inventory_slots(),
        },
        "openGui": {
            "isOpen": True,
            "windowId": 0,
            "guiClass": "net.minecraft.client.gui.inventory.GuiCrafting",
            "containerSlots": _container_slots(),
        },
    }


def sample_state() -> StateSnapshot:
    """Validated version of :func:`sample_state_dict`."""

    return StateSnapshot.model_validate(sample_state_dict())


def sample_not_in_world_dict() -> dict[str, Any]:
    """The minimal snapshot the bridge produces while no world is loaded."""

    return {
        "inWorld": False,
        "tick": 0,
        "paused": True,
        "pauseReason": "INITIAL_SAFE_DEFAULT",
        "activeAction": None,
        "openGui": {"isOpen": False, "windowId": None, "guiClass": None, "containerSlots": []},
    }


def sample_paused_state_dict(reason: PauseReason = PauseReason.USER_HOTKEY_F8) -> dict[str, Any]:
    """The sample state while a manual F8 emergency takeover is active."""

    payload = sample_state_dict()
    payload["paused"] = True
    payload["pauseReason"] = reason.value
    return payload


def hello_event(paused: bool = True, reason: PauseReason = PauseReason.INITIAL_SAFE_DEFAULT) -> dict[str, Any]:
    """The ``BRIDGE_HELLO`` event pushed right after the WebSocket handshake."""

    return {
        "type": "event",
        "event": EventName.BRIDGE_HELLO.value,
        "paused": paused,
        "pauseReason": reason.value,
        "detail": "loopback bridge session established",
        "tick": 1234,
    }


def safety_pause_event(
    reason: PauseReason = PauseReason.PLAYER_DIED,
    detail: str = "Player died",
    tick: int = 1240,
) -> dict[str, Any]:
    """A ``SAFETY_AUTO_PAUSED`` event frame."""

    return {
        "type": "event",
        "event": EventName.SAFETY_AUTO_PAUSED.value,
        "paused": True,
        "pauseReason": reason.value,
        "detail": detail,
        "tick": tick,
    }


def manual_override_event(
    paused: bool,
    reason: PauseReason | None = None,
    detail: str = "Manual F8 emergency takeover",
    tick: int = 1250,
) -> dict[str, Any]:
    """A ``MANUAL_OVERRIDE_CHANGED`` event frame (F8 toggle or API pause)."""

    if reason is None:
        reason = PauseReason.USER_HOTKEY_F8 if paused else PauseReason.NONE
    return {
        "type": "event",
        "event": EventName.MANUAL_OVERRIDE_CHANGED.value,
        "paused": paused,
        "pauseReason": reason.value,
        "detail": detail,
        "tick": tick,
    }


def hello_event_model(**kwargs: Any) -> BridgeEvent:
    return BridgeEvent.model_validate(hello_event(**kwargs))


def ping_response(
    req_id: str,
    *,
    paused: bool = False,
    reason: PauseReason = PauseReason.NONE,
    tick: int = 1234,
    in_world: bool = True,
) -> dict[str, Any]:
    """Response document shape produced by ``handlePing``."""

    return {
        "type": "response",
        "reqId": req_id,
        "ok": True,
        "paused": paused,
        "pauseReason": reason.value if isinstance(reason, PauseReason) else str(reason),
        "data": {
            "tick": tick,
            "inWorld": in_world,
            "paused": paused,
            "pauseReason": reason.value if isinstance(reason, PauseReason) else str(reason),
            "activeAction": None,
            "pendingRequests": 0,
        },
    }


def state_response(
    req_id: str,
    *,
    paused: bool = False,
    reason: PauseReason = PauseReason.NONE,
    tick: int = 1234,
) -> dict[str, Any]:
    """Response document shape produced by ``handleGetState``."""

    data = sample_state_dict()
    data["tick"] = tick
    data["paused"] = paused
    data["pauseReason"] = reason.value if isinstance(reason, PauseReason) else str(reason)
    return {
        "type": "response",
        "reqId": req_id,
        "ok": True,
        "paused": paused,
        "pauseReason": reason.value if isinstance(reason, PauseReason) else str(reason),
        "data": data,
    }


def error_response(
    req_id: str,
    code: str,
    message: str,
    *,
    paused: bool = True,
    reason: PauseReason = PauseReason.INITIAL_SAFE_DEFAULT,
) -> dict[str, Any]:
    """Response document shape produced by ``BridgeJson.errorResponse``."""

    return {
        "type": "response",
        "reqId": req_id,
        "ok": False,
        "paused": paused,
        "pauseReason": reason.value if isinstance(reason, PauseReason) else str(reason),
        "error": {"code": code, "message": message},
    }


def action_ok_response(req_id: str, *, paused: bool = False) -> dict[str, Any]:
    """Response document shape for a successful (already completed) action."""

    return {
        "type": "response",
        "reqId": req_id,
        "ok": True,
        "paused": paused,
        "pauseReason": PauseReason.NONE.value if not paused else PauseReason.API_PAUSED.value,
        "data": {"completed": True},
    }


def set_paused_response(req_id: str, paused: bool, reason: PauseReason) -> dict[str, Any]:
    """Response document shape for ``set_paused``."""

    return {
        "type": "response",
        "reqId": req_id,
        "ok": True,
        "paused": paused,
        "pauseReason": reason.value,
        "data": {"paused": paused, "pauseReason": reason.value, "inWorld": True},
    }


def response_model(
    req_id: str,
    *,
    ok: bool = True,
    paused: bool = False,
    reason: PauseReason = PauseReason.NONE,
) -> BridgeResponse:
    return BridgeResponse.model_validate(ping_response(req_id, paused=paused, reason=reason))


__all__ = [
    "action_ok_response",
    "error_response",
    "hello_event",
    "hello_event_model",
    "make_block",
    "make_drop",
    "make_hostile",
    "make_item",
    "manual_override_event",
    "ping_response",
    "response_model",
    "safety_pause_event",
    "sample_not_in_world_dict",
    "sample_paused_state_dict",
    "sample_state",
    "sample_state_dict",
    "set_paused_response",
    "state_response",
]
