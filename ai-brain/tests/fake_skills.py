"""Deterministic in-process fake of the bridge used by the compound skill tests.

Unlike :mod:`tests.mock_bridge` (a wire-level fake), this fake implements a
small but consistent *world model*: a flat grass floor, player inventory slots,
a crafting container (2x2 inventory / 3x3 table), cursor handling, mining and
food consumption.  That makes ``goto``/``chop_tree``/``craft``/``eat`` fully
testable without a Minecraft client, while still returning real
:class:`brain.schemas.StateSnapshot` objects.
"""

from __future__ import annotations

import asyncio
import copy
import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from brain.samples import make_block, make_item
from brain.schemas import (
    ActionName,
    BridgeResponse,
    PauseReason,
    StateSnapshot,
    parse_state_snapshot,
)

INVENTORY_LAYOUT = ("inventory", 0, (1, 2, 3, 4), 36)
TABLE_LAYOUT = ("table", 0, tuple(range(1, 10)), 37)


@dataclass
class RecordedAction:
    action: str
    params: dict[str, Any]
    preempt: bool = False

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"RecordedAction({self.action}, {self.params}, preempt={self.preempt})"


def default_inventory() -> dict[int, dict[str, Any]]:
    """Player inventory: tools, food, and the ingredients of the test recipes."""

    items = [
        make_item("minecraft:torch", 0, 12, "Torch", slot=0),
        make_item(
            "gregtech:gt.metatool.01",
            8,
            1,
            "Bronze Pickaxe",
            slot=2,
            damage=1200,
            max_damage=2400,
            tool_material="Bronze",
            has_nbt=True,
        ),
        make_item(
            "minecraft:iron_axe",
            0,
            1,
            "Iron Axe",
            slot=10,
            damage=20,
            max_damage=250,
        ),
        make_item("minecraft:apple", 0, 3, "Apple", slot=11, is_food=True, food_heal=4),
        make_item("minecraft:bread", 0, 2, "Bread", slot=12, is_food=True, food_heal=5),
        make_item("minecraft:rotten_flesh", 0, 2, "Rotten Flesh", slot=13, is_food=True, food_heal=1),
        make_item("minecraft:log", 0, 8, "Oak Wood", slot=14),
        make_item("minecraft:planks", 0, 16, "Oak Wood Planks", slot=15),
        make_item("minecraft:stick", 0, 8, "Stick", slot=16),
        make_item("minecraft:gravel", 0, 8, "Gravel", slot=17),
        make_item("minecraft:cobblestone", 0, 16, "Cobblestone", slot=18),
        make_item("minecraft:wool", 0, 4, "White Wool", slot=19),
        make_item(
            "gregtech:gt.metatool.01",
            1,
            1,
            "Iron Hammer",
            slot=20,
            damage=0,
            max_damage=100000,
            tool_material="Iron",
            has_nbt=True,
        ),
        make_item("minecraft:iron_ingot", 0, 4, "Iron Ingot", slot=21),
    ]
    return {int(item["slot"]): item for item in items}


def ground_blocks(
    *,
    cx: int = 10,
    cz: int = -4,
    feet: int = 62,
    radius: int = 7,
    bottom: int | None = None,
) -> list[dict[str, Any]]:
    """A flat grass floor one block below *feet* (solid=True)."""

    floor_y = feet - 1 if bottom is None else bottom
    blocks: list[dict[str, Any]] = []
    for dx in range(-radius, radius + 1):
        for dz in range(-radius, radius + 1):
            x = cx + dx
            z = cz + dz
            dist = math.hypot(dx, dz)
            blocks.append(
                make_block(
                    "minecraft:grass",
                    0,
                    "Grass Block",
                    (x, floor_y, z),
                    round(dist, 2),
                    tier=2,
                    tier_name="TERRAIN",
                    solid=True,
                )
            )
    return blocks


def wood_blocks(trunk: tuple[int, int, int] = (14, 62, -4), height: int = 3) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    x, y, z = trunk
    for index in range(height):
        blocks.append(
            make_block(
                "minecraft:log",
                0,
                "Oak Wood",
                (x, y + index, z),
                4.0 + index * 0.2,
                tier=1,
                tier_name="OTHER",
                is_wood=True,
                solid=True,
            )
        )
    return blocks


def skill_state_dict(
    *,
    pos: tuple[float, float, float] = (10.5, 64.0, -3.5),
    food: int = 14,
    health: float = 20.0,
    world_time: int = 6000,
    dimension: int = 0,
    inventory: Mapping[int, dict[str, Any]] | None = None,
    blocks: list[dict[str, Any]] | None = None,
    drops: list[dict[str, Any]] | None = None,
    hostiles: list[dict[str, Any]] | None = None,
    held_slot: int = 0,
    paused: bool = False,
    pause_reason: PauseReason = PauseReason.NONE,
) -> dict[str, Any]:
    payload_blocks = list(blocks) if blocks is not None else ground_blocks()
    if blocks is None:
        payload_blocks.append(
            make_block(
                "minecraft:crafting_table",
                0,
                "Crafting Table",
                (12, 62, -4),
                2.7,
                tier=0,
                tier_name="INTERACTIVE",
                solid=True,
            )
        )
    slots = [copy.deepcopy(item) for item in (inventory or default_inventory()).values()]
    return {
        "inWorld": True,
        "tick": 100,
        "paused": paused,
        "pauseReason": pause_reason.value,
        "activeAction": None,
        "player": {
            "pos": list(pos),
            "motion": [0.0, 0.0, 0.0],
            "yaw": 90.0,
            "pitch": 0.0,
            "health": health,
            "maxHealth": 20.0,
            "food": food,
            "saturation": 5.0,
            "heldSlot": held_slot,
            "onGround": True,
            "isDead": False,
            "dimension": dimension,
            "hurtTime": 0,
            "worldTime": world_time,
        },
        "crosshair": {"hitType": "MISS"},
        "nearbyBlocks": payload_blocks,
        "nearbyDrops": list(drops or []),
        "nearbyHostiles": list(hostiles or []),
        "inventory": {"cursorItem": None, "slots": slots},
        "openGui": {
            "isOpen": False,
            "windowId": None,
            "guiClass": None,
            "containerSlots": [],
        },
    }


def _strip_slot(item: dict[str, Any]) -> dict[str, Any]:
    payload = dict(item)
    payload.pop("slot", None)
    return payload


class FakeSkillClient:
    """A stateful, scriptable stand-in for :class:`brain.bridge_client.BridgeClient`."""

    def __init__(
        self,
        state: Mapping[str, Any] | None = None,
        *,
        speed: float = 0.75,
        latency: float = 0.0,
        stuck: bool = False,
        craft_resolver: Callable[[dict[int, dict[str, Any]]], dict[str, Any] | None] | None = None,
        craft_output: dict[str, Any] | None = None,
        food_gain: Mapping[tuple[str, int], int] | None = None,
        interact_gui: str = "table",
        chest_items: Mapping[int, dict[str, Any]] | None = None,
        chest_capacity: int = 27,
        filter_by_player_radius: bool = False,
        auto_pickup_mined_logs: int = 0,
    ) -> None:
        payload = copy.deepcopy(dict(state)) if state is not None else skill_state_dict()
        self.state = payload
        self.speed = float(speed)
        self.latency = float(latency)
        self.stuck = stuck
        self.interact_gui = interact_gui
        self.craft_resolver = craft_resolver
        self.craft_output = craft_output
        self.food_gain = dict(food_gain or {})
        self.chest_items: dict[int, dict[str, Any]] = {
            int(k): copy.deepcopy(dict(v)) for k, v in (chest_items or {}).items()
        }
        self.chest_capacity = int(chest_capacity)
        self.filter_by_player_radius = bool(filter_by_player_radius)
        self.auto_pickup_mined_logs = int(auto_pickup_mined_logs)

        self.player_items: dict[int, dict[str, Any]] = {}
        inventory = self.state.get("inventory") or {}
        for item in inventory.get("slots") or []:
            slot = item.get("slot")
            if slot is not None:
                self.player_items[int(slot)] = dict(item)
        cursor = inventory.get("cursorItem")
        self.cursor: dict[str, Any] | None = dict(cursor) if cursor else None

        self.gui_kind: str | None = None
        if self.state.get("openGui", {}).get("isOpen") and self.state["openGui"].get("guiMeta") is None:
            gui_class = str(self.state["openGui"].get("guiClass") or "").lower()
            self.gui_kind = "table" if "crafting" in gui_class else "inventory"
        self.grid: dict[int, dict[str, Any]] = {}
        self.output: dict[str, Any] | None = None

        self.actions: list[RecordedAction] = []
        self.get_state_calls: list[tuple[int | None, int | None]] = []
        self.paused_calls: list[bool] = []
        self.used_items: list[tuple[str, int]] = []
        self.mined: list[tuple[int, int, int]] = []
        self.sent_chats: list[str] = []
        self.recipe_catalog: dict[str, dict[str, Any]] = {}
        self.chat_messages: list[dict[str, Any]] = []
        self.wakewords: list[str] = ["@ai", "gtnhai"]
        self.oc_inputs: list[dict[str, Any]] = []
        self.custom_open_gui: dict[str, Any] | None = (
            copy.deepcopy(self.state["openGui"])
            if self.state.get("openGui", {}).get("isOpen")
            and self.state["openGui"].get("guiMeta") is not None
            else None
        )
        self.fail_next: list[tuple[str, str, str]] = []
        self.out_of_reach_first: set[str] = set()
        self._hurt_after: int | None = None
        self._health_drop_after: int | None = None
        self._shot_seq: int = 0
        self.pending_triggers: list[dict[str, Any]] = [
            {"id": 1, "command": "task", "text": "collect gravel"}
        ]

    # -- configuration helpers ------------------------------------------

    def hurt_after(self, reads: int) -> None:
        self._hurt_after = reads

    def drop_health_after(self, reads: int) -> None:
        self._health_drop_after = reads

    def fail_action(self, action: str, code: str = "EXECUTION_ERROR", message: str = "fake failure") -> None:
        self.fail_next.append((action, code, message))

    def action_names(self) -> list[str]:
        return [record.action for record in self.actions]

    def find(self, action: str) -> list[RecordedAction]:
        return [record for record in self.actions if record.action == action]

    def player_pos(self) -> list[float]:
        return list(self.state["player"]["pos"])

    def set_paused_state(self, paused: bool, reason: PauseReason = PauseReason.API_PAUSED) -> None:
        self.state["paused"] = bool(paused)
        self.state["pauseReason"] = (reason if paused else PauseReason.NONE).value

    # -- bridge API ------------------------------------------------------

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def get_state(
        self,
        *,
        radius: int | None = None,
        y_radius: int | None = None,
        max_blocks: int | None = None,
        only_wood: bool | None = None,
        block_filter: str | None = None,
        ore_quota: int | None = None,
        timeout: float | None = None,
    ) -> StateSnapshot:
        self.get_state_calls.append((radius, max_blocks))
        if self.latency:
            await asyncio.sleep(self.latency)
        self._apply_deferred_damage()
        self._sync_state()
        snapshot_dict = copy.deepcopy(self.state)
        player = snapshot_dict.get("player")
        blocks = snapshot_dict.get("nearbyBlocks") or []
        if player is not None and (self.filter_by_player_radius or only_wood or block_filter):
            px, py, pz = player["pos"]
            feet = math.floor(py - 1.62)
            eff_radius = 8 if radius is None else int(radius)
            eff_y_radius = eff_radius if y_radius is None else int(y_radius)
            tokens = [t.strip().lower() for t in (block_filter or "").split(",") if t.strip()]
            filtered = []
            for entry in blocks:
                bx, by, bz = entry["pos"]
                if self.filter_by_player_radius and (
                    abs(bx - math.floor(px)) > eff_radius
                    or abs(by - feet) > eff_y_radius
                    or abs(bz - math.floor(pz)) > eff_radius
                ):
                    continue
                if only_wood and not (
                    entry.get("isWood")
                    or "log" in str(entry.get("block", "")).lower()
                    or "rubwood" in str(entry.get("block", "")).lower()
                ):
                    continue
                if tokens:
                    hay = f"{entry.get('block', '')} {entry.get('displayName', '')}".lower()
                    if not any(tok in hay for tok in tokens):
                        continue
                dist = math.sqrt((bx + 0.5 - px) ** 2 + (by + 0.5 - py) ** 2 + (bz + 0.5 - pz) ** 2)
                updated = dict(entry)
                updated["dist"] = round(dist, 2)
                filtered.append(updated)
            snapshot_dict["nearbyBlocks"] = filtered
        return parse_state_snapshot(snapshot_dict)

    async def get_triggers(self, *, ack: bool = False, timeout: float | None = None) -> dict[str, Any]:
        items = list(self.pending_triggers)
        if ack:
            self.pending_triggers.clear()
        return {"count": len(self.pending_triggers), "triggers": items}

    async def ack_triggers(self, *, up_to_id: int | None = None, timeout: float | None = None) -> dict[str, Any]:
        if up_to_id is None:
            self.pending_triggers.clear()
        else:
            self.pending_triggers = [t for t in self.pending_triggers if int(t.get("id", 0)) > up_to_id]
        return {"count": len(self.pending_triggers), "triggers": list(self.pending_triggers)}

    async def get_recipes(
        self,
        query: str,
        *,
        meta: int | None = None,
        mode: str = "crafting",
        handler: str | None = None,
        max_recipes: int = 8,
        max_items: int = 5,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        key = str(query).strip().lower()
        if key in self.recipe_catalog:
            return copy.deepcopy(self.recipe_catalog[key])
        return {
            "available": True,
            "source": "nei",
            "query": query,
            "mode": mode,
            "matchedItems": [{"item": "minecraft:chest", "meta": 0, "count": 1, "displayName": "Chest"}],
            "recipeCount": 1,
            "recipes": [
                {
                    "handlerName": "Shaped Crafting",
                    "handlerId": "codechicken.nei.recipe.ShapedRecipeHandler",
                    "recipeIndex": 0,
                    "isCraftingTable": True,
                    "outputs": [{"item": "minecraft:chest", "meta": 0, "count": 1, "displayName": "Chest"}],
                    "ingredients": [
                        {
                            "item": "minecraft:planks",
                            "meta": 0,
                            "count": 1,
                            "displayName": "Oak Wood Planks",
                            "gridSlot": 1,
                            "alternatives": [
                                {"item": "minecraft:planks", "meta": 0, "displayName": "Oak Wood Planks"},
                                {"item": "minecraft:planks", "meta": 1, "displayName": "Spruce Wood Planks"},
                            ],
                        }
                    ],
                    "others": [],
                    "gridSpec": "1=minecraft:planks:0,2=minecraft:planks:0,3=minecraft:planks:0,4=minecraft:planks:0,6=minecraft:planks:0,7=minecraft:planks:0,8=minecraft:planks:0,9=minecraft:planks:0",
                }
            ],
        }

    async def get_intro(self, *, timeout: float | None = None) -> dict[str, Any]:
        return {
            "mod": "gtnhaibridge",
            "version": "1.4.0",
            "architecture": "100% pure client-side Forge 1.7.10 mod",
            "summary": "Local loopback bridge",
            "wakewords": list(self.wakewords),
            "prohibitions": ["Check NEI before craft", "Check Staff of Traveling RF before use"],
            "tips": ["Use explore_interact for unknown blocks", "Use goto --fly with flight gear"],
        }

    async def get_chat(
        self,
        *,
        since_id: int | None = None,
        limit: int = 30,
        wakewords_only: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        min_id = int(since_id or 0)
        matched = [
            copy.deepcopy(m)
            for m in self.chat_messages
            if int(m.get("id", 0)) > min_id and (not wakewords_only or bool(m.get("matchedWakewords")))
        ][-max(1, int(limit)) :]
        latest = max((int(m.get("id", 0)) for m in self.chat_messages), default=0)
        return {
            "count": len(matched),
            "bufferedCount": len(self.chat_messages),
            "latestId": latest,
            "wakewords": list(self.wakewords),
            "messages": matched,
        }

    async def get_wakewords(self, *, timeout: float | None = None) -> dict[str, Any]:
        return {"count": len(self.wakewords), "wakewords": list(self.wakewords)}

    async def manage_wakewords(
        self,
        op: str,
        word: str | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        changed = False
        if op == "add" and word:
            if word.lower() not in [w.lower() for w in self.wakewords]:
                self.wakewords.append(word)
                changed = True
        elif op in ("remove", "del", "rm") and word:
            before = len(self.wakewords)
            self.wakewords = [w for w in self.wakewords if w.lower() != word.lower()]
            changed = len(self.wakewords) != before
        return {"op": op, "changed": changed, "count": len(self.wakewords), "wakewords": list(self.wakewords)}

    async def set_paused(self, paused: bool, *, timeout: float | None = None) -> dict[str, Any]:
        self.paused_calls.append(bool(paused))
        self.set_paused_state(
            bool(paused), PauseReason.API_PAUSED if paused else PauseReason.NONE
        )
        return {
            "paused": bool(paused),
            "pauseReason": self.state["pauseReason"],
            "inWorld": self.state["inWorld"],
        }

    async def send_action(
        self,
        action: ActionName | str,
        params: Mapping[str, Any] | None = None,
        *,
        preempt: bool = False,
        timeout: float | None = None,
    ) -> BridgeResponse:
        name = action.value if isinstance(action, ActionName) else str(action)
        raw = dict(params or {})
        preempt_flag = bool(raw.pop("preempt", preempt))
        self.actions.append(RecordedAction(name, raw, preempt_flag))
        if self.latency:
            await asyncio.sleep(self.latency)

        if self.fail_next:
            wanted, code, message = self.fail_next[0]
            if wanted in (name, "*"):
                self.fail_next.pop(0)
                return self._error(code, message)

        if name == "stop_all":
            self.state["activeAction"] = None
            return self._ok({"stopped": True})

        if name == "look_at":
            if "yaw" in raw:
                self.state["player"]["yaw"] = float(raw["yaw"])
            if "pitch" in raw:
                self.state["player"]["pitch"] = float(raw["pitch"])
            return self._ok({"completed": True})

        if name == "move_step":
            self._move(raw)
            return self._ok({"completed": True})

        if name == "select_hotbar":
            self.state["player"]["heldSlot"] = int(raw.get("slot", 0))
            return self._ok({"heldSlot": self.state["player"]["heldSlot"]})

        if name == "open_inventory":
            self._open_gui("inventory")
            return self._ok({"opened": "inventory"})

        if name == "close_gui":
            self._close_gui()
            return self._ok({"closed": True})

        if name == "mine_block":
            return self._mine(raw)

        if name == "interact_block":
            key = _pos_key(raw.get("pos"))
            wanted = self.interact_gui
            opened_station = False
            for block in self.state.get("nearbyBlocks", []):
                if _pos_key(block.get("pos")) != key:
                    continue
                block_id = str(block.get("block", "")).lower()
                if block_id.endswith("crafting_table"):
                    wanted = "table"
                    opened_station = True
                    break
                if "chest" in block_id and "ender_chest" not in block_id:
                    wanted = "chest"
                    opened_station = True
                    break
            held_slot = int(self.state["player"].get("heldSlot", 0))
            held = self.player_items.get(held_slot)
            if (
                not opened_station
                and raw.get("side") == 1
                and held is not None
                and str(held.get("item", "")).lower() in ("minecraft:dirt", "minecraft:cobblestone", "minecraft:planks", "minecraft:netherrack")
                and isinstance(raw.get("pos"), list)
            ):
                bx, by, bz = int(raw["pos"][0]), int(raw["pos"][1]) + 1, int(raw["pos"][2])
                self.state["nearbyBlocks"].append(
                    make_block(held["item"], int(held.get("meta", 0)), held["displayName"], (bx, by, bz), 1.0, tier=2, tier_name="TERRAIN", solid=True)
                )
                self.state["player"]["pos"][1] = float(by) + 1.0 + 1.62
                return self._ok({"interacted": True, "placed": [bx, by, bz]})
            self._open_gui(wanted)
            return self._ok({"interacted": True})

        if name == "screenshot":
            self._shot_seq += 1
            out_path = str(raw.get("outputPath") or "ai-brain/runtime/latest_view.png")
            try:
                from pathlib import Path

                p = Path(out_path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(b"\x89PNG\r\n\x1a\nFAKEPNG")
            except OSError:
                pass
            return self._ok(
                {
                    "path": out_path,
                    "width": 1280,
                    "height": 720,
                    "originalWidth": 1920,
                    "originalHeight": 1080,
                    "scaled": True,
                    "bytes": 16384,
                    "frameSeq": self._shot_seq,
                    "sha256": "0" * 64,
                    "identicalToPrevious": self._shot_seq > 1,
                    "inWorld": bool(self.state.get("inWorld", True)),
                    "guiOpen": self.gui_kind is not None,
                    "guiClass": self.state.get("openGui", {}).get("guiClass"),
                }
            )

        if name == "gui_click":
            return self._ok({"mode": "mouse", "x": raw.get("x", 0), "y": raw.get("y", 0)})

        if name == "attack_entity":
            return self._ok({"entityId": raw.get("entityId") or 7, "entityName": "Zombie", "distance": 2.4})

        if name == "quest_action":
            return self._ok({"op": raw.get("op"), "questId": raw.get("questId"), "dispatched": True})

        if name == "send_chat":
            msg = str(raw.get("message", ""))
            self.sent_chats.append(msg)
            return self._ok(
                {
                    "sent": True,
                    "message": msg,
                    "isCommand": msg.startswith("/"),
                    "clientHandled": False,
                }
            )

        if name == "set_flight":
            player = self.state["player"]
            wanted = bool(raw.get("flying"))
            if wanted and not bool(player.get("allowFlying", False)):
                return self._error("EXECUTION_ERROR", "player cannot fly")
            was = bool(player.get("isFlying", False))
            player["isFlying"] = wanted
            player["onGround"] = not wanted
            if wanted:
                player["pos"][1] = float(player["pos"][1]) + 0.6
            return self._ok(
                {
                    "allowFlying": bool(player.get("allowFlying", False)),
                    "wasFlying": was,
                    "isFlying": wanted,
                    "onGround": player["onGround"],
                }
            )

        if name == "oc_input":
            self.oc_inputs.append(dict(raw))
            oc_meta = None
            if self.custom_open_gui and isinstance(self.custom_open_gui.get("guiMeta"), dict):
                gm = self.custom_open_gui["guiMeta"]
                if isinstance(gm.get("oc"), dict):
                    oc_meta = gm["oc"]
                    text = str(raw.get("text") or "")
                    if raw.get("ctrlC"):
                        oc_meta.setdefault("lines", []).append("^C")
                    elif text:
                        oc_meta.setdefault("lines", []).append(f"# {text}")
                        oc_meta["lines"].append("ok")
                    oc_meta["lineCount"] = len(oc_meta.get("lines") or [])
                    oc_meta["text"] = "\n".join(oc_meta.get("lines") or [])
                elif isinstance(gm.get("ae2"), dict) and raw.get("text"):
                    gm["ae2"]["searchText"] = str(raw.get("text"))
            res = {"sent": True, "usedOcBuffer": oc_meta is not None}
            if oc_meta is not None:
                res["oc"] = copy.deepcopy(oc_meta)
            return self._ok(res)

        if name == "window_click":
            return self._window_click(raw)

        if name == "window_click_batch":
            for click in raw.get("clicks", []):
                response = self._window_click(dict(click))
                if not response.ok:
                    return response
            return self._ok({"clicked": True})

        if name == "use_item":
            return self._use_item(raw)

        return self._ok({"completed": True})

    # -- damage injection ------------------------------------------------

    def _apply_deferred_damage(self) -> None:
        if self._hurt_after is not None:
            self._hurt_after -= 1
            if self._hurt_after <= 0:
                self._hurt_after = None
                player = self.state["player"]
                player["hurtTime"] = 1
                player["health"] = max(1.0, float(player["health"]) - 2.0)
        if self._health_drop_after is not None:
            self._health_drop_after -= 1
            if self._health_drop_after <= 0:
                self._health_drop_after = None
                player = self.state["player"]
                player["health"] = max(1.0, float(player["health"]) - 3.0)

    # -- movement --------------------------------------------------------

    def _move(self, params: Mapping[str, Any]) -> None:
        direction = str(params.get("direction", "forward"))
        if self.stuck:
            return
        player = self.state["player"]
        flying = bool(player.get("isFlying", False))
        if direction == "sneak" and not flying:
            return
        yaw = math.radians(float(player.get("yaw", 0.0)))
        forward = (-math.sin(yaw), math.cos(yaw))
        position = player["pos"]
        if flying and direction == "jump":
            position[1] = float(position[1]) + self.speed * 1.4
            return
        if flying and direction == "sneak":
            position[1] = float(position[1]) - self.speed * 1.4
            return
        if direction == "back":
            dx, dz = -forward[0], -forward[1]
        elif direction == "left":
            dx, dz = forward[1], -forward[0]
        elif direction == "right":
            dx, dz = -forward[1], forward[0]
        else:  # forward / sprint / jump
            dx, dz = forward
        speed = self.speed * (1.5 if direction == "sprint" or params.get("sprint") else 1.0)
        position[0] = float(position[0]) + dx * speed
        position[2] = float(position[2]) + dz * speed
        if flying:
            if params.get("jump"):
                position[1] = float(position[1]) + self.speed * 1.2
            elif params.get("sneak"):
                position[1] = float(position[1]) - self.speed * 1.2

    # -- GUI -------------------------------------------------------------

    @staticmethod
    def _layout(kind: str) -> tuple[str, int, tuple[int, ...], int]:
        return INVENTORY_LAYOUT if kind == "inventory" else TABLE_LAYOUT

    @property
    def layout(self) -> tuple[str, int, tuple[int, ...], int] | None:
        return None if self.gui_kind is None else self._layout(self.gui_kind)

    def _open_gui(self, kind: str) -> None:
        if self.gui_kind != kind:
            self.grid = {}
            self.output = None
        self.gui_kind = kind

    def _close_gui(self) -> None:
        if self.cursor is not None:
            slot = self._first_empty_player_slot()
            if slot is not None:
                self.player_items[slot] = dict(self.cursor)
                self.cursor = None
        for grid_slot, item in list(self.grid.items()):
            slot = self._first_empty_player_slot()
            if slot is not None:
                self.player_items[slot] = dict(item)
            self.grid.pop(grid_slot, None)
        self.grid = {}
        self.output = None
        self.gui_kind = None

    def _first_empty_player_slot(self) -> int | None:
        for slot in range(36):
            if slot not in self.player_items:
                return slot
        return None

    def _container_to_player(self, layout: tuple[str, int, tuple[int, ...], int], number: int) -> int | None:
        kind, output, grid, hotbar_start = layout
        if number in grid or number == output:
            return None
        for player_slot in range(36):
            if player_slot < 9:
                container = hotbar_start + player_slot
            elif kind == "inventory":
                container = player_slot
            else:
                container = player_slot + 1
            if container == number:
                return player_slot
        return None

    def _container_get(self, layout: tuple[str, int, tuple[int, ...], int], number: int) -> dict[str, Any] | None:
        kind, output, grid, _hotbar = layout
        if number == output:
            return self.output
        if number in grid:
            return self.grid.get(number)
        player_slot = self._container_to_player(layout, number)
        if player_slot is None:
            return None
        return self.player_items.get(player_slot)

    def _container_set(
        self,
        layout: tuple[str, int, tuple[int, ...], int],
        number: int,
        item: dict[str, Any] | None,
    ) -> None:
        kind, output, grid, _hotbar = layout
        if number == output:
            self.output = item
            return
        if number in grid:
            if item is None:
                self.grid.pop(number, None)
            else:
                self.grid[number] = item
            self._refresh_output()
            return
        player_slot = self._container_to_player(layout, number)
        if player_slot is None:
            return
        if item is None:
            self.player_items.pop(player_slot, None)
        else:
            payload = _strip_slot(item)
            payload["slot"] = player_slot
            self.player_items[player_slot] = payload

    def _refresh_output(self) -> None:
        grid = {slot: dict(item) for slot, item in self.grid.items() if item}
        if not grid:
            self.output = None
            return
        result: dict[str, Any] | None
        if self.craft_resolver is not None:
            result = self.craft_resolver(grid)
        else:
            result = dict(self.craft_output) if self.craft_output else None
        self.output = _strip_slot(result) if result else None

    def _consume_grid(self, layout: tuple[str, int, tuple[int, ...], int]) -> None:
        """Consume one of each grid ingredient, but keep reusable GT tools."""

        for grid_slot in list(self.grid):
            item = self.grid.get(grid_slot)
            if item is None:
                continue
            if item.get("item") == "gregtech:gt.metatool.01":
                continue  # GT5 tools are not consumed by the recipe
            count = int(item.get("count", 1)) - 1
            if count > 0:
                item["count"] = count
            else:
                self.grid.pop(grid_slot, None)
        self._refresh_output()

    def _window_click(self, params: Mapping[str, Any]) -> BridgeResponse:
        if self.gui_kind == "chest":
            return self._chest_window_click(params)
        layout = self.layout
        if layout is None:
            return self._error("EXECUTION_ERROR", "no GUI is open")
        slot = int(params.get("slot", 0))
        button = int(params.get("button", 0))
        mode = int(params.get("mode", 0))

        if mode == 2:
            return self._swap_with_hotbar(layout, slot, button)

        kind, _output, grid, _hotbar = layout
        target = self._container_get(layout, slot)

        if mode == 1:
            if target is None:
                return self._ok({"clicked": True})
            if slot == layout[1]:
                self._consume_grid(layout)
            empty = self._first_empty_player_slot()
            if empty is None:
                return self._error("EXECUTION_ERROR", "no free inventory slot")
            payload = _strip_slot(target)
            payload["slot"] = empty
            self.player_items[empty] = payload
            self._container_set(layout, slot, None)
            return self._ok({"clicked": True})

        if mode != 0:
            return self._ok({"clicked": True})

        if button == 0:
            if self.cursor is None:
                if target is not None:
                    self.cursor = dict(target)
                    self._container_set(layout, slot, None)
            elif target is None:
                self._container_set(layout, slot, dict(self.cursor))
                self.cursor = None
            elif _same_stack(self.cursor, target):
                target_count = int(target.get("count", 1))
                cursor_count = int(self.cursor.get("count", 1))
                merged = target_count + cursor_count
                max_stack = 64
                target["count"] = min(merged, max_stack)
                remainder = merged - int(target["count"])
                if remainder > 0:
                    self.cursor["count"] = remainder
                else:
                    self.cursor = None
                self._container_set(layout, slot, target)
            else:
                self._container_set(layout, slot, dict(self.cursor))
                self.cursor = dict(target)
            return self._ok({"clicked": True})

        # button == 1: right click
        if self.cursor is None:
            if target is not None:
                count = int(target.get("count", 1))
                take = max(1, math.ceil(count / 2))
                taken = _strip_slot(target)
                taken["count"] = take
                self.cursor = taken
                if count - take > 0:
                    target["count"] = count - take
                    self._container_set(layout, slot, target)
                else:
                    self._container_set(layout, slot, None)
        elif target is None:
            placed = _strip_slot(self.cursor)
            placed["count"] = 1
            self._container_set(layout, slot, placed)
            if int(self.cursor.get("count", 1)) > 1:
                self.cursor["count"] = int(self.cursor["count"]) - 1
            else:
                self.cursor = None
        elif _same_stack(self.cursor, target):
            target["count"] = int(target.get("count", 1)) + 1
            self._container_set(layout, slot, target)
            if int(self.cursor.get("count", 1)) > 1:
                self.cursor["count"] = int(self.cursor["count"]) - 1
            else:
                self.cursor = None
        return self._ok({"clicked": True})

    def _swap_with_hotbar(
        self,
        layout: tuple[str, int, tuple[int, ...], int],
        slot: int,
        hotbar_slot: int,
    ) -> BridgeResponse:
        kind, output, grid, hotbar_start = layout
        if slot in grid or slot == output:
            return self._error("EXECUTION_ERROR", "cannot swap a crafting slot into the hotbar")
        source_player = self._container_to_player(layout, slot)
        if source_player is None:
            return self._error("EXECUTION_ERROR", f"slot {slot} is not a player slot")
        destination = hotbar_slot
        source_item = self.player_items.get(source_player)
        destination_item = self.player_items.get(destination)
        if destination_item is not None:
            payload = _strip_slot(destination_item)
            payload["slot"] = source_player
            self.player_items[source_player] = payload
        else:
            self.player_items.pop(source_player, None)
        if source_item is not None:
            payload = _strip_slot(source_item)
            payload["slot"] = destination
            self.player_items[destination] = payload
        else:
            self.player_items.pop(destination, None)
        return self._ok({"swapped": True, "hotbar": destination})

    # -- actions ---------------------------------------------------------

    def _chest_slot_get(self, slot: int) -> dict[str, Any] | None:
        cap = self.chest_capacity
        if 0 <= slot < cap:
            return self.chest_items.get(slot)
        rel = slot - cap
        player_slot = (rel - 27) if rel >= 27 else (rel + 9)
        return self.player_items.get(player_slot)

    def _chest_slot_set(self, slot: int, item: dict[str, Any] | None) -> None:
        cap = self.chest_capacity
        if 0 <= slot < cap:
            if item is None:
                self.chest_items.pop(slot, None)
            else:
                self.chest_items[slot] = _strip_slot(item)
            return
        rel = slot - cap
        player_slot = (rel - 27) if rel >= 27 else (rel + 9)
        if item is None:
            self.player_items.pop(player_slot, None)
        else:
            payload = _strip_slot(item)
            payload["slot"] = player_slot
            self.player_items[player_slot] = payload

    def _chest_window_click(self, params: Mapping[str, Any]) -> BridgeResponse:
        slot = int(params.get("slot", 0))
        button = int(params.get("button", 0))
        mode = int(params.get("mode", 0))
        if mode == 0:
            target = self._chest_slot_get(slot)
            if button == 0:
                if self.cursor is None:
                    if target is not None:
                        self.cursor = dict(target)
                        self._chest_slot_set(slot, None)
                elif target is None:
                    self._chest_slot_set(slot, dict(self.cursor))
                    self.cursor = None
                else:
                    self._chest_slot_set(slot, dict(self.cursor))
                    self.cursor = dict(target)
            elif button == 1 and self.cursor is not None:
                if target is None:
                    placed = _strip_slot(self.cursor)
                    placed["count"] = 1
                    self._chest_slot_set(slot, placed)
                elif _same_stack(self.cursor, target):
                    target["count"] = int(target.get("count", 1)) + 1
                    self._chest_slot_set(slot, target)
                else:
                    return self._ok({"clicked": True})
                if int(self.cursor.get("count", 1)) > 1:
                    self.cursor["count"] = int(self.cursor["count"]) - 1
                else:
                    self.cursor = None
            return self._ok({"clicked": True})
        if mode != 1:
            return self._ok({"clicked": True})
        cap = self.chest_capacity
        if 0 <= slot < cap:
            # Withdraw from chest -> player inventory
            source = self.chest_items.get(slot)
            if source is None:
                return self._ok({"clicked": True})
            remaining = int(source.get("count", 1))
            for p_slot in range(36):
                existing = self.player_items.get(p_slot)
                if existing is not None and _same_stack(existing, source) and int(existing.get("count", 1)) < 64:
                    space = 64 - int(existing["count"])
                    take = min(space, remaining)
                    existing["count"] = int(existing["count"]) + take
                    remaining -= take
                    if remaining == 0:
                        break
            while remaining > 0:
                empty = self._first_empty_player_slot()
                if empty is None:
                    break
                take = min(64, remaining)
                moved_item = _strip_slot(source)
                moved_item["slot"] = empty
                moved_item["count"] = take
                self.player_items[empty] = moved_item
                remaining -= take
            if remaining <= 0:
                self.chest_items.pop(slot, None)
            else:
                source["count"] = remaining
            return self._ok({"clicked": True})

        # Deposit from player slot -> chest
        rel = slot - cap
        player_slot = (rel - 27) if rel >= 27 else (rel + 9)
        source = self.player_items.get(player_slot)
        if source is None:
            return self._ok({"clicked": True})
        remaining = int(source.get("count", 1))
        for c_slot in range(cap):
            existing = self.chest_items.get(c_slot)
            if existing is not None and _same_stack(existing, source) and int(existing.get("count", 1)) < 64:
                space = 64 - int(existing["count"])
                take = min(space, remaining)
                existing["count"] = int(existing["count"]) + take
                remaining -= take
                if remaining == 0:
                    break
        for c_slot in range(cap):
            if remaining <= 0:
                break
            if c_slot not in self.chest_items:
                take = min(64, remaining)
                moved_item = _strip_slot(source)
                moved_item["count"] = take
                self.chest_items[c_slot] = moved_item
                remaining -= take
        if remaining <= 0:
            self.player_items.pop(player_slot, None)
        else:
            source["count"] = remaining
        return self._ok({"clicked": True})

    def _mine(self, params: Mapping[str, Any]) -> BridgeResponse:
        pos = params.get("pos")
        key = _pos_key(pos)
        if key in self.out_of_reach_first:
            self.out_of_reach_first.discard(key)
            return self._error("OUT_OF_REACH", "target block is out of reach")
        if pos is None:
            return self._ok({"mined": True})
        target = [int(pos[0]), int(pos[1]), int(pos[2])]
        blocks = self.state.get("nearbyBlocks", [])
        mined_block = next((b for b in blocks if _pos_key(b.get("pos")) == _pos_key(target)), None)
        remaining = [block for block in blocks if _pos_key(block.get("pos")) != _pos_key(target)]
        if len(remaining) == len(blocks):
            return self._error("EXECUTION_ERROR", "no such block")
        self.state["nearbyBlocks"] = remaining
        self.mined.append((target[0], target[1], target[2]))
        if (
            self.auto_pickup_mined_logs > 0
            and mined_block is not None
            and (mined_block.get("isWood") or "log" in str(mined_block.get("block", "")).lower())
        ):
            self._grant_player_item(
                make_item("minecraft:log", int(mined_block.get("meta", 0)), self.auto_pickup_mined_logs, "Oak Wood")
            )
        return self._ok({"mined": True})

    def _grant_player_item(self, item: Mapping[str, Any]) -> None:
        remaining = int(item.get("count", 1))
        for p_slot in sorted(self.player_items):
            existing = self.player_items[p_slot]
            if _same_stack(existing, item) and int(existing.get("count", 1)) < 64:
                take = min(64 - int(existing["count"]), remaining)
                existing["count"] = int(existing["count"]) + take
                remaining -= take
                if remaining <= 0:
                    return
        while remaining > 0:
            empty = self._first_empty_player_slot()
            if empty is None:
                return
            take = min(64, remaining)
            created = _strip_slot(dict(item))
            created["slot"] = empty
            created["count"] = take
            self.player_items[empty] = created
            remaining -= take

    def _use_item(self, params: Mapping[str, Any]) -> BridgeResponse:
        held = int(self.state["player"].get("heldSlot", 0))
        item = self.player_items.get(held)
        if item is None:
            return self._error("EXECUTION_ERROR", "the held slot is empty")
        item_key = (str(item.get("item")), int(item.get("meta", 0)))
        self.used_items.append(item_key)
        gain = self.food_gain.get(item_key, int(item.get("foodHeal") or (4 if item.get("isFood") else 0)))
        if gain:
            player = self.state["player"]
            player["food"] = min(20, int(player["food"]) + int(gain))
        if item.get("isFoodContainer"):
            contents = list(item.get("lunchbagContents") or [])
            if contents:
                first_entry = dict(contents[0])
                c_count = int(first_entry.get("count", 1)) - 1
                if c_count > 0:
                    first_entry["count"] = c_count
                    contents[0] = first_entry
                else:
                    contents.pop(0)
                item["lunchbagContents"] = contents
                item["isFood"] = bool(contents)
            return self._ok({"used": True})
        if item.get("isTravelStaff") or "travelstaff" in str(item.get("item", "")).lower():
            player = self.state["player"]
            yaw = math.radians(float(player.get("yaw", 0.0)))
            dist = 8.0 if params.get("sneak") else 12.0
            player["pos"][0] = float(player["pos"][0]) - math.sin(yaw) * dist
            player["pos"][2] = float(player["pos"][2]) + math.cos(yaw) * dist
            if item.get("energyStored") is not None:
                item["energyStored"] = max(0, int(item["energyStored"]) - 1500)
            return self._ok({"used": True, "sneak": bool(params.get("sneak", False))})
        count = int(item.get("count", 1))
        if count > 1:
            item["count"] = count - 1
        else:
            self.player_items.pop(held, None)
        return self._ok({"used": True})

    # -- state projection ------------------------------------------------

    def _sync_state(self) -> None:
        inventory = self.state.get("inventory")
        if inventory is not None:
            slots = []
            for player_slot in sorted(self.player_items):
                item = dict(self.player_items[player_slot])
                item["slot"] = player_slot
                slots.append(item)
            inventory["slots"] = slots
            inventory["cursorItem"] = (
                _strip_slot(self.cursor) if self.cursor is not None else None
            )
        if self.gui_kind is None:
            if self.custom_open_gui is not None:
                self.state["openGui"] = copy.deepcopy(self.custom_open_gui)
                return
            self.state["openGui"] = {
                "isOpen": False,
                "windowId": None,
                "guiClass": None,
                "containerSlots": [],
            }
            return
        if self.gui_kind == "chest":
            entries = []
            for c_slot in range(self.chest_capacity):
                c_item = self.chest_items.get(c_slot)
                entries.append(
                    {
                        "slotNumber": c_slot,
                        "slotIndex": c_slot,
                        "isPlayerInventory": False,
                        "item": dict(c_item) if c_item is not None else None,
                    }
                )
            for idx in range(27):
                p_slot = 9 + idx
                c_num = self.chest_capacity + idx
                p_item = self.player_items.get(p_slot)
                entries.append(
                    {
                        "slotNumber": c_num,
                        "slotIndex": p_slot,
                        "isPlayerInventory": True,
                        "item": dict(p_item) if p_item is not None else None,
                    }
                )
            for hotbar in range(9):
                c_num = self.chest_capacity + 27 + hotbar
                p_item = self.player_items.get(hotbar)
                entries.append(
                    {
                        "slotNumber": c_num,
                        "slotIndex": hotbar,
                        "isPlayerInventory": True,
                        "item": dict(p_item) if p_item is not None else None,
                    }
                )
            self.state["openGui"] = {
                "isOpen": True,
                "windowId": 2,
                "guiClass": "net.minecraft.client.gui.inventory.GuiChest",
                "screenClass": "net.minecraft.client.gui.inventory.GuiChest",
                "containerSlots": entries,
            }
            return
        layout = self._layout(self.gui_kind)
        entries: list[dict[str, Any]] = []
        output, grid = layout[1], layout[2]
        entries.append({"slotNumber": output, "item": self.output})
        for grid_slot in grid:
            entries.append({"slotNumber": grid_slot, "item": self.grid.get(grid_slot)})
        for player_slot in sorted(self.player_items):
            container = (
                layout[3] + player_slot
                if player_slot < 9
                else (player_slot if self.gui_kind == "inventory" else player_slot + 1)
            )
            entries.append({"slotNumber": container, "item": dict(self.player_items[player_slot])})
        self.state["openGui"] = {
            "isOpen": True,
            "windowId": 0,
            "guiClass": (
                "net.minecraft.client.gui.inventory.GuiCrafting"
                if self.gui_kind == "table"
                else "net.minecraft.client.gui.inventory.GuiInventory"
            ),
            "containerSlots": entries,
        }

    # -- responses -------------------------------------------------------

    def _ok(self, data: Mapping[str, Any] | None = None) -> BridgeResponse:
        return BridgeResponse.model_validate(
            {
                "type": "response",
                "reqId": "fake",
                "ok": True,
                "paused": bool(self.state["paused"]),
                "pauseReason": self.state["pauseReason"],
                "data": dict(data or {}),
            }
        )

    def _error(self, code: str, message: str) -> BridgeResponse:
        return BridgeResponse.model_validate(
            {
                "type": "response",
                "reqId": "fake",
                "ok": False,
                "paused": bool(self.state["paused"]),
                "pauseReason": self.state["pauseReason"],
                "error": {"code": code, "message": message},
            }
        )


def _same_stack(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    return (
        first.get("item") == second.get("item")
        and int(first.get("meta", 0)) == int(second.get("meta", 0))
        and first.get("damage") == second.get("damage")
    )


def _pos_key(pos: Any) -> str | None:
    if not isinstance(pos, (list, tuple)) or len(pos) != 3:
        return None
    return f"{int(pos[0])},{int(pos[1])},{int(pos[2])}"


__all__ = [
    "FakeSkillClient",
    "RecordedAction",
    "default_inventory",
    "ground_blocks",
    "skill_state_dict",
    "wood_blocks",
]
