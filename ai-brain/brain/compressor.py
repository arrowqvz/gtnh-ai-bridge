"""Token efficient state compression for the DeepSeek planner.

``StateSnapshot`` documents coming from a GTNH client are large and noisy: a
five block radius already contains dozens of stone/dirt blocks.  The compressor

* merges and collapses ordinary terrain (stone/dirt/gravel/...) into one line,
* keeps interactive blocks (crafting tables, chests, GT machines, ...) first,
* highlights the item currently carried on the mouse cursor,
* highlights the held item including GT5 ``GT.ToolStats`` remaining durability,
* dumps the occupied slots of the currently open container.

The result is a compact Markdown block that is safe to embed in a prompt.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Sequence

from .schemas import (
    BlockInfo,
    DropInfo,
    HostileInfo,
    ItemInfo,
    OpenGuiInfo,
    StateSnapshot,
)

# ---------------------------------------------------------------------------
# Block classification
# ---------------------------------------------------------------------------

#: Substrings that mark a block as worth interacting with.
INTERACTIVE_KEYWORDS: tuple[str, ...] = (
    "crafting_table",
    "workbench",
    "chest",
    "furnace",
    "barrel",
    "crate",
    "tank",
    "machine",
    "multiblock",
    "hatch",
    "bus",
    "pipe",
    "wire",
    "generator",
    "macerator",
    "compressor",
    "extractor",
    "centrifuge",
    "assembler",
    "mixer",
    "press",
    "hatch",
    "anvil",
    "cauldron",
    "enchant",
    "brewing",
    "beacon",
    "hopper",
    "dispenser",
    "dropper",
    "piston",
    "sign",
    "lever",
    "button",
    "door",
    "bed",
    "terminal",
    "drawer",
    "gregtech",
    "gt.block",
    "appliedenergistics",
    "ae2",
    "railcraft",
    "ic2:blockmachine",
    "thermalexpansion",
    "enderio",
)

#: Registry ids that are pure terrain and should be merged away.
TERRAIN_IDS: frozenset[str] = frozenset(
    {
        "minecraft:stone",
        "minecraft:cobblestone",
        "minecraft:dirt",
        "minecraft:grass",
        "minecraft:sand",
        "minecraft:sandstone",
        "minecraft:gravel",
        "minecraft:water",
        "minecraft:flowing_water",
        "minecraft:lava",
        "minecraft:flowing_lava",
        "minecraft:bedrock",
        "minecraft:netherrack",
        "minecraft:end_stone",
        "minecraft:clay",
        "minecraft:hardened_clay",
        "minecraft:snow",
        "minecraft:snow_layer",
        "minecraft:ice",
        "minecraft:packed_ice",
        "minecraft:tallgrass",
        "minecraft:deadbush",
        "minecraft:mossy_cobblestone",
        "minecraft:stonebrick",
        "minecraft:log",
        "minecraft:log2",
        "minecraft:leaves",
        "minecraft:leaves2",
    }
)

_TERRAIN_WORD_RE = re.compile(
    r"(?:^|[^a-z])(stone|dirt|grass|gravel|sand|netherrack|bedrock|cobble|clay|snow|ice|leaves|tallgrass|bush|mossy)(?:$|[^a-z])"
)


class BlockKind(str, Enum):
    """How interesting a nearby block is for the planner."""

    INTERACTIVE = "interactive"
    TERRAIN = "terrain"
    OTHER = "other"


def classify_block(block_info: BlockInfo | str, display_name: str = "") -> BlockKind:
    """Classify a nearby block as interactive, terrain or other."""

    if isinstance(block_info, BlockInfo):
        raw_id, label = block_info.block, block_info.display_name
        # 1.1.0: a real log/wood block is never collapsed into merged terrain.
        if block_info.is_wood:
            return BlockKind.OTHER
    else:
        raw_id, label = str(block_info), display_name
    haystack = f"{raw_id} {label}".lower()
    for keyword in INTERACTIVE_KEYWORDS:
        if keyword in haystack:
            return BlockKind.INTERACTIVE
    if raw_id.lower() in TERRAIN_IDS:
        return BlockKind.TERRAIN
    if _TERRAIN_WORD_RE.search(haystack):
        return BlockKind.TERRAIN
    return BlockKind.OTHER


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompressorOptions:
    """Limits that keep the prompt small."""

    max_interactive_blocks: int = 16
    max_other_blocks: int = 6
    max_terrain_kinds: int = 8
    max_inventory_groups: int = 20
    max_container_slots: int = 20
    max_drops: int = 8
    max_hostiles: int = 8
    include_empty_container_slots: bool = False
    include_durability: bool = True


# ---------------------------------------------------------------------------
# Item helpers
# ---------------------------------------------------------------------------


def item_label(item: ItemInfo, *, count: int | None = None) -> str:
    """``Bronze Wrench [gregtech:gt.metatool.01:0 x1]``."""

    total = item.count if count is None else count
    return f"{item.display_name or item.item} [{item.registry_id} x{total}]"


def durability_text(item: ItemInfo, *, prefix: str = "") -> str | None:
    """Describe remaining durability, including GT5 ``GT.ToolStats`` data."""

    percent = item.durability_percent
    if percent is None:
        return None
    kind = "GT tool" if item.is_gt_tool else "durability"
    bits = [f"{kind} {percent:.1f}%"]
    remaining = item.durability_remaining
    maximum = item.durability_max
    if remaining is not None and maximum is not None:
        bits.append(f"({remaining}/{maximum} left)")
    if item.damage is not None:
        bits.append(f"damage={item.damage}")
    if item.tool_material:
        bits.append(f"material={item.tool_material}")
    return prefix + " ".join(bits)


def describe_item(item: ItemInfo) -> str:
    """One line summary used by the planner prompts and by ``/state``."""

    text = item_label(item)
    durability = durability_text(item)
    if durability:
        text = f"{text} -- {durability}"
    return text


def estimate_tokens(text: str) -> int:
    """Rough token estimate (~4 characters per token, plus a floor)."""

    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def _fmt_number(value: float | int | None, digits: int = 1) -> str:
    if value is None:
        return "?"
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return f"{value:.{digits}f}"


def _fmt_pos(values: Sequence[float | int] | None) -> str:
    if not values:
        return "?"
    return "(" + ", ".join(_fmt_number(value) for value in values) + ")"


# ---------------------------------------------------------------------------
# Compressor
# ---------------------------------------------------------------------------


class StateCompressor:
    """Turn a :class:`StateSnapshot` into a compact prompt fragment."""

    def __init__(self, options: CompressorOptions | None = None) -> None:
        self.options = options or CompressorOptions()

    # -- public API ------------------------------------------------------

    def compress(self, snapshot: StateSnapshot, goal: str | None = None) -> str:
        """Render the compact Markdown/JSON hybrid summary."""

        summary = self.summarize(snapshot, goal=goal)
        lines: list[str] = []
        status = "PAUSED" if snapshot.paused else "ACTIVE"
        lines.append(
            f"# GTNH bridge state | tick={snapshot.tick} | {status}({snapshot.pause_reason.value})"
            f" | inWorld={snapshot.in_world} | activeAction={snapshot.active_action or 'none'}"
        )
        if goal:
            lines.append(f"goal: {' '.join(str(goal).split())}")
        token_line_index = len(lines)
        lines.append("")
        lines.extend(self._render_player(snapshot))
        lines.extend(self._render_crosshair(snapshot))
        lines.extend(self._render_held(snapshot))
        lines.extend(self._render_cursor(snapshot))
        lines.extend(self._render_container(snapshot))
        lines.extend(self._render_nearby(summary))
        lines.extend(self._render_drops(snapshot))
        lines.extend(self._render_hostiles(snapshot))
        lines.extend(self._render_inventory(snapshot, summary))
        rendered = "\n".join(lines)
        lines[token_line_index] = (
            f"tokens≈{estimate_tokens(rendered)} (raw JSON≈{summary['raw_token_estimate']})"
        )
        return "\n".join(lines)

    def summarize(self, snapshot: StateSnapshot, goal: str | None = None) -> dict[str, Any]:
        """Structured view of the compressed state (used by tests/self-check)."""

        interactive: list[dict[str, Any]] = []
        other: list[dict[str, Any]] = []
        terrain: dict[tuple[str, int], dict[str, Any]] = {}

        for block in snapshot.nearby_blocks:
            kind = classify_block(block)
            entry = {
                "label": f"{block.display_name or block.block} [{block.block}:{block.meta}]",
                "block": block.block,
                "meta": block.meta,
                "display_name": block.display_name,
                "pos": list(block.pos),
                "dist": block.dist,
                "kind": kind.value,
            }
            if kind is BlockKind.INTERACTIVE:
                interactive.append(entry)
            elif kind is BlockKind.TERRAIN:
                key = (block.block, block.meta)
                merged = terrain.get(key)
                if merged is None:
                    terrain[key] = {
                        "block": block.block,
                        "meta": block.meta,
                        "display_name": block.display_name,
                        "count": 1,
                        "nearest_dist": block.dist,
                    }
                else:
                    merged["count"] += 1
                    if block.dist is not None and (
                        merged["nearest_dist"] is None or block.dist < merged["nearest_dist"]
                    ):
                        merged["nearest_dist"] = block.dist
            else:
                other.append(entry)

        interactive.sort(key=lambda entry: entry["dist"] if entry["dist"] is not None else float("inf"))
        other.sort(key=lambda entry: entry["dist"] if entry["dist"] is not None else float("inf"))
        terrain_rows = sorted(terrain.values(), key=lambda row: (-row["count"], row["block"]))

        inventory_groups = self._group_inventory(snapshot)
        container = self._container_summary(snapshot.open_gui)
        held = snapshot.held_item

        drops = sorted(
            snapshot.nearby_drops,
            key=lambda drop: drop.dist if drop.dist is not None else float("inf"),
        )
        hostiles = sorted(
            snapshot.nearby_hostiles,
            key=lambda hostile: hostile.dist if hostile.dist is not None else float("inf"),
        )

        summary: dict[str, Any] = {
            "tick": snapshot.tick,
            "paused": snapshot.paused,
            "pause_reason": snapshot.pause_reason.value,
            "in_world": snapshot.in_world,
            "active_action": snapshot.active_action,
            "goal": goal,
            "player": snapshot.player.model_dump(by_alias=True, exclude_none=True) if snapshot.player else None,
            "crosshair": snapshot.crosshair.model_dump(by_alias=True, exclude_none=True)
            if snapshot.crosshair
            else None,
            "held_item": self._item_summary(held) if held else None,
            "cursor_item": self._item_summary(snapshot.cursor_item) if snapshot.cursor_item else None,
            "open_gui": container,
            "nearby": {
                "total": len(snapshot.nearby_blocks),
                "interactive": interactive[: self.options.max_interactive_blocks],
                "terrain": terrain_rows[: self.options.max_terrain_kinds],
                "terrain_total": sum(row["count"] for row in terrain_rows),
                "terrain_kinds": len(terrain_rows),
                "other": other[: self.options.max_other_blocks],
                "other_total": len(other),
            },
            "drops": {
                "total": len(snapshot.nearby_drops),
                "items": [self._drop_summary(drop) for drop in drops[: self.options.max_drops]],
            },
            "hostiles": {
                "total": len(snapshot.nearby_hostiles),
                "items": [self._hostile_summary(hostile) for hostile in hostiles[: self.options.max_hostiles]],
                "min_dist": hostiles[0].dist if hostiles else None,
            },
            "inventory": {
                "held_slot": snapshot.player.held_slot if snapshot.player else None,
                "slot_count": len(snapshot.inventory.slots) if snapshot.inventory else 0,
                "groups": inventory_groups[: self.options.max_inventory_groups],
                "group_count": len(inventory_groups),
            },
        }
        rendered = json.dumps(summary, default=str)
        summary["summary_token_estimate"] = estimate_tokens(rendered)
        snapshot_json = json.dumps(
            snapshot.model_dump(mode="json", by_alias=True, exclude_none=True)
        )
        summary["raw_token_estimate"] = estimate_tokens(snapshot_json)
        return summary

    # -- grouping --------------------------------------------------------

    def _group_inventory(self, snapshot: StateSnapshot) -> list[dict[str, Any]]:
        inventory = snapshot.inventory
        if inventory is None:
            return []
        groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for item in inventory.slots:
            key = (item.item, item.meta, item.damage, item.max_damage, item.tool_material)
            group = groups.get(key)
            if group is None:
                groups[key] = {
                    "label": item.display_name or item.item,
                    "registry_id": item.registry_id,
                    "count": item.count,
                    "slots": [item.slot] if item.slot is not None else [],
                    "item": item,
                }
            else:
                group["count"] += item.count
                if item.slot is not None:
                    group["slots"].append(item.slot)
        grouped = list(groups.values())
        grouped.sort(key=lambda group: min(group["slots"]) if group["slots"] else 10**6)
        return grouped

    def _container_summary(self, open_gui: OpenGuiInfo | None) -> dict[str, Any]:
        if open_gui is None or not open_gui.is_open:
            return {"is_open": False, "window_id": None, "gui_class": None, "slots": [], "empty_slot_count": 0}
        occupied = [
            {"slot_number": slot.slot_number, "item": self._item_summary(slot.item)}
            for slot in open_gui.container_slots
            if slot.item is not None
        ]
        return {
            "is_open": True,
            "window_id": open_gui.window_id,
            "gui_class": open_gui.gui_class,
            "slots": occupied[: self.options.max_container_slots],
            "occupied_slot_count": len(occupied),
            "slot_count": len(open_gui.container_slots),
            "empty_slot_count": open_gui.empty_slot_count,
        }

    @staticmethod
    def _item_summary(item: ItemInfo) -> dict[str, Any]:
        return {
            "label": item_label(item),
            "registry_id": item.registry_id,
            "count": item.count,
            "slot": item.slot,
            "damage": item.damage,
            "max_damage": item.max_damage,
            "tool_material": item.tool_material,
            "durability_percent": item.durability_percent,
            "is_food": item.is_food,
            "food_heal": item.food_heal,
        }

    @staticmethod
    def _drop_summary(drop: DropInfo) -> dict[str, Any]:
        return {
            "entity_id": drop.entity_id,
            "pos": list(drop.pos),
            "dist": drop.dist,
            "item": StateCompressor._item_summary(drop.item) if drop.item is not None else None,
            "label": drop.label(),
        }

    @staticmethod
    def _hostile_summary(hostile: HostileInfo) -> dict[str, Any]:
        return {
            "entity_id": hostile.entity_id,
            "name": hostile.name,
            "pos": list(hostile.pos),
            "dist": hostile.dist,
            "health": hostile.health,
            "label": hostile.label(),
        }

    # -- rendering -------------------------------------------------------

    def _render_player(self, snapshot: StateSnapshot) -> list[str]:
        lines = ["", "## Player"]
        player = snapshot.player
        if player is None:
            lines.append("- no player loaded")
            return lines
        lines.append(
            f"pos={_fmt_pos(player.pos)} yaw={_fmt_number(player.yaw)} pitch={_fmt_number(player.pitch)}"
            f" dim={player.dimension} ground={player.on_ground}"
        )
        lines.append(
            f"hp={_fmt_number(player.health)}/{_fmt_number(player.max_health)}"
            f" food={player.food}"
            f" saturation={_fmt_number(player.saturation)}"
            f" held_slot={player.held_slot}"
        )
        if player.world_time is not None:
            lines.append(f"worldTime={player.world_time} phase={player.day_phase}")
        if player.hurt_time > 0:
            lines.append(f"- WARNING: player is hurt (hurtTime={player.hurt_time})")
        if player.food <= 6:
            lines.append(f"- WARNING: player is starving (food={player.food})")
        if player.is_dead:
            lines.append("- WARNING: player is dead")
        return lines

    def _render_crosshair(self, snapshot: StateSnapshot) -> list[str]:
        lines = ["", "## Crosshair"]
        crosshair = snapshot.crosshair
        if crosshair is None:
            lines.append("- unknown (no crosshair scan)")
            return lines
        if crosshair.hit_type.value == "BLOCK":
            name = crosshair.display_name or crosshair.block or "?"
            lines.append(
                f"BLOCK {crosshair.block}:{crosshair.meta if crosshair.meta is not None else 0}"
                f' "{name}" at {_fmt_pos(crosshair.pos)}'
                f" side={crosshair.side if crosshair.side is not None else '?'}"
            )
        elif crosshair.hit_type.value == "ENTITY":
            lines.append(
                f"ENTITY {crosshair.entity_name or '?'} (id={crosshair.entity_id if crosshair.entity_id is not None else '?'})"
            )
        else:
            lines.append("- MISS (looking at air)")
        return lines

    def _render_held(self, snapshot: StateSnapshot) -> list[str]:
        lines = ["", "## Held item"]
        held = snapshot.held_item
        if held is None:
            lines.append("- empty hand")
            return lines
        slot = snapshot.player.held_slot if snapshot.player else "?"
        text = describe_item(held)
        lines.append(f"- hotbar {slot}: {text}")
        return lines

    def _render_cursor(self, snapshot: StateSnapshot) -> list[str]:
        lines = ["", "## Cursor item (carried on the mouse)"]
        cursor = snapshot.cursor_item
        if cursor is None:
            lines.append("- empty (nothing on the cursor)")
            return lines
        lines.append(f"- CURSOR: {describe_item(cursor)}")
        lines.append("- put it down (click a slot / close the GUI) before acting on world blocks")
        return lines

    def _render_container(self, snapshot: StateSnapshot) -> list[str]:
        lines = ["", "## Open container"]
        gui = snapshot.open_gui
        if gui is None or not gui.is_open:
            lines.append("- none")
            return lines
        prefix = f"window={gui.window_id} class={gui.gui_class or '?'}"
        lines.append(
            f"{prefix} slots={len(gui.container_slots)} occupied={len(gui.occupied_slots)}"
            f" empty={gui.empty_slot_count}"
        )
        shown = 0
        for slot in gui.container_slots:
            if slot.item is not None:
                text = describe_item(slot.item)
                lines.append(f"  [{slot.slot_number}] {text}")
                shown += 1
                if shown >= self.options.max_container_slots:
                    remaining = len(gui.occupied_slots) - shown
                    if remaining > 0:
                        lines.append(f"  ... ({remaining} more occupied slots)")
                    break
            elif self.options.include_empty_container_slots:
                lines.append(f"  [{slot.slot_number}] empty")
        return lines

    def _render_nearby(self, summary: dict[str, Any]) -> list[str]:
        nearby = summary["nearby"]
        lines = ["", "## Nearby blocks"]
        lines.append(
            f"total={nearby['total']} interactive={len(nearby['interactive'])}"
            f" terrain_merged={nearby['terrain_total']} other={nearby['other_total']}"
        )
        if nearby["interactive"]:
            for entry in nearby["interactive"]:
                distance = entry["dist"]
                dist_text = f" d={distance:.1f}" if distance is not None else ""
                lines.append(f"- {entry['label']} @{_fmt_pos(entry['pos'])}{dist_text}")
        else:
            lines.append("- interactive: none")
        if nearby["terrain"]:
            terrain_bits = []
            for row in nearby["terrain"]:
                short = row["block"].split(":")[-1]
                terrain_bits.append(f"{short} x{row['count']}")
            leftover_kinds = nearby["terrain_kinds"] - len(nearby["terrain"])
            if leftover_kinds > 0:
                terrain_bits.append(f"+{leftover_kinds} more kinds")
            lines.append("- terrain merged: " + ", ".join(terrain_bits))
        if nearby["other"]:
            for entry in nearby["other"]:
                distance = entry["dist"]
                dist_text = f" d={distance:.1f}" if distance is not None else ""
                lines.append(f"- other: {entry['label']} @{_fmt_pos(entry['pos'])}{dist_text}")
        return lines

    def _render_drops(self, snapshot: StateSnapshot) -> list[str]:
        lines = ["", "## Nearby drops (EntityItem)"]
        if not snapshot.nearby_drops:
            lines.append("- none")
            return lines
        shown = 0
        for drop in sorted(
            snapshot.nearby_drops,
            key=lambda entry: entry.dist if entry.dist is not None else float("inf"),
        ):
            distance = f" d={drop.dist:.1f}" if drop.dist is not None else ""
            lines.append(f"- {drop.label()} @{_fmt_pos(drop.pos)}{distance} (id={drop.entity_id})")
            shown += 1
            if shown >= self.options.max_drops:
                remaining = len(snapshot.nearby_drops) - shown
                if remaining > 0:
                    lines.append(f"- ... ({remaining} more drops)")
                break
        return lines

    def _render_hostiles(self, snapshot: StateSnapshot) -> list[str]:
        lines = ["", "## Hostiles (safety)"]
        if not snapshot.nearby_hostiles:
            lines.append("- none")
            return lines
        lines.append(f"DANGER: {len(snapshot.nearby_hostiles)} hostile mob(s) within 16 blocks")
        shown = 0
        for hostile in sorted(
            snapshot.nearby_hostiles,
            key=lambda entry: entry.dist if entry.dist is not None else float("inf"),
        ):
            lines.append(f"- {hostile.label()}")
            shown += 1
            if shown >= self.options.max_hostiles:
                remaining = len(snapshot.nearby_hostiles) - shown
                if remaining > 0:
                    lines.append(f"- ... ({remaining} more hostiles)")
                break
        return lines

    def _render_inventory(self, snapshot: StateSnapshot, summary: dict[str, Any]) -> list[str]:
        inventory = summary["inventory"]
        lines = ["", f"## Inventory ({inventory['slot_count']} items, {inventory['group_count']} stacks)"]
        groups: Iterable[dict[str, Any]] = inventory["groups"]
        held_slot = inventory["held_slot"]
        rendered = 0
        for group in groups:
            item: ItemInfo = group["item"]
            stack_text = item_label(item, count=group["count"])
            slot_text = ""
            if group["slots"]:
                slots = ", ".join(str(slot) for slot in group["slots"][:6])
                if len(group["slots"]) > 6:
                    slots += ", ..."
                slot_text = f" (slots {slots})"
            held_marker = " *held*" if held_slot is not None and held_slot in group["slots"] else ""
            suffix = ""
            if self.options.include_durability:
                durability = durability_text(item)
                if durability:
                    suffix = f" -- {durability}"
            if item.is_food:
                heal = f" +{item.food_heal}" if item.food_heal is not None else ""
                suffix += f" [food{heal}]"
            lines.append(f"- {stack_text}{slot_text}{held_marker}{suffix}")
            rendered += 1
        if inventory["group_count"] > rendered:
            lines.append(f"- ... ({inventory['group_count'] - rendered} more stacks)")
        if not groups:
            lines.append("- empty inventory")
        return lines


__all__ = [
    "BlockKind",
    "CompressorOptions",
    "INTERACTIVE_KEYWORDS",
    "StateCompressor",
    "TERRAIN_IDS",
    "classify_block",
    "describe_item",
    "durability_text",
    "estimate_tokens",
    "item_label",
]
