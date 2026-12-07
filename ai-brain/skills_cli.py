#!/usr/bin/env python3
"""Compound skill CLI for the GTNH 1.7.10 AI takeover bridge (protocol 1.1.0).

Everything in this tool runs **locally**: it only speaks to
``127.0.0.1:17710`` (WebSocket command channel) and never calls an external
LLM API.  The compound skills are deterministic state machines built on top of
the eleven atomic bridge actions:

``status`` · ``goto`` · ``chop_tree`` · ``craft`` · ``eat``
``resume`` / ``pause`` · ``mine`` · ``interact`` · ``place``

Safety rules are enforced on every loop iteration:

* a fresh ``hurtTime`` or any health loss aborts immediately
  (``[EMERGENCY_ABORT: PLAYER_HURT]``, exit code ``2``) after ``stop_all``,
* lava/fire or a missing floor under the next step triggers a ±45°/±90° detour
  and finally a safe ``HAZARD_DROP_OR_LAVA`` abort (exit code ``3``),
* a blocked path is escaped with sidesteps and finally a ``STUCK_TIMEOUT``
  abort (exit code ``4``).

The module re-executes itself through ``ai-brain/.venv`` when the required
third party packages are not importable, so plain ``python skills_cli.py``
works from any directory and any interpreter.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Auto-venv bootstrap -- MUST run before importing third party packages
# ---------------------------------------------------------------------------

import asyncio
import datetime as _dt
import importlib.util
import json
import math
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Mapping, Sequence

#: Third party packages that must be importable before continuing.
REQUIRED_MODULES: tuple[str, ...] = ("pydantic", "websockets", "dotenv", "rich")
#: Packages the tool can run without (only used for optional pretty output).
OPTIONAL_MODULES: tuple[str, ...] = ()

SCRIPT_PATH = Path(__file__).resolve()
AI_BRAIN_DIR = SCRIPT_PATH.parent
WORKSPACE_ROOT = AI_BRAIN_DIR.parent


def venv_python_path(base_dir: Path | None = None) -> Path | None:
    """Return ``<workspace>/ai-brain/.venv/Scripts/python.exe`` when it exists."""

    root = Path(base_dir) if base_dir is not None else AI_BRAIN_DIR
    candidates = (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def missing_modules(modules: Iterable[str] = REQUIRED_MODULES) -> list[str]:
    """Return the subset of *modules* that cannot be imported right now."""

    missing: list[str] = []
    for name in modules:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError, AttributeError):  # pragma: no cover - broken install
            found = False
        if not found:
            missing.append(name)
    return missing


def ensure_runtime(
    argv: Sequence[str] | None = None,
    *,
    script_path: Path | None = None,
    executable: str | None = None,
    call: Callable[[Sequence[str]], int] | None = None,
    venv_python: Path | None = None,
) -> int | None:
    """Re-exec through the workspace virtualenv when dependencies are missing.

    Returns ``None`` when the current interpreter can continue, otherwise the
    exit code that should be used (the caller raises ``SystemExit``).
    """

    missing = missing_modules()
    if not missing:
        return None

    script = Path(script_path) if script_path is not None else SCRIPT_PATH
    python = Path(executable) if executable is not None else Path(sys.executable)
    if venv_python is None:
        venv_python = venv_python_path(AI_BRAIN_DIR if script_path is None else script.parent)

    if venv_python is not None and Path(venv_python).resolve() != python.resolve():
        runner = call or (lambda command: subprocess.call(list(command)))
        command = [str(venv_python), str(script), *(list(sys.argv[1:] if argv is None else argv))]
        return int(runner(command))

    if venv_python is not None and Path(venv_python).resolve() == python.resolve():
        print(
            "skills_cli: the workspace virtualenv exists but these packages are missing: "
            + ", ".join(missing)
            + ". Recreate it with `python -m venv .venv` + `pip install -e .`.",
            file=sys.stderr,
        )
        return 1

    print(
        "skills_cli: missing Python packages: "
        + ", ".join(missing)
        + f" (no virtualenv found at {AI_BRAIN_DIR / '.venv'}). "
        + "Install them with `pip install -e ai-brain`.",
        file=sys.stderr,
    )
    return 1


_bootstrap_code = ensure_runtime()
if _bootstrap_code is not None:
    raise SystemExit(_bootstrap_code)


# ---------------------------------------------------------------------------
# Third party / project imports (only reachable once the venv is active)
# ---------------------------------------------------------------------------

from brain.bridge_client import (  # noqa: E402
    BridgeClient,
    BridgeConnectionError,
    BridgeError,
    BridgeProtocolError,
    BridgeRequestRejected,
    BridgeTimeout,
)
from brain.config import ConfigError, Settings, load_settings  # noqa: E402
from brain.schemas import (  # noqa: E402
    ActionName,
    BlockInfo,
    BridgeResponse,
    DropInfo,
    ErrorCode,
    HostileInfo,
    InventoryInfo,
    ItemInfo,
    OpenGuiInfo,
    PlayerInfo,
    StateSnapshot,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: 1.7.10 client ``player.pos[1]`` is the eye position (feet + 1.62).
EYE_HEIGHT = 1.62

#: Default PNG destination written by ``python skills_cli.py screenshot`` (1.2.0).
DEFAULT_SCREENSHOT_PATH = AI_BRAIN_DIR / "runtime" / "latest_view.png"
#: Directory holding unique timestamped screenshots so multimodal callers never reuse cached views (1.3.0).
DEFAULT_SCREENSHOT_DIR = AI_BRAIN_DIR / "runtime" / "shots"
#: Persistent custom macro skills registry (1.3.0).
DEFAULT_MACROS_PATH = AI_BRAIN_DIR / "custom_skills.json"
#: Local rolling memory file (ignored by git).
DEFAULT_MEMORY_PATH = WORKSPACE_ROOT / "AGENT_MEMORY.md"
#: Persistent cooldown cache for Spice of Life diminishing-return foods (1.3.1).
DEFAULT_FOOD_COOLDOWN_PATH = AI_BRAIN_DIR / "runtime" / "food_cooldown.json"

#: Registry ids / substrings that identify raw wood logs (excluding crafted wood).
LOG_KEYWORDS: tuple[str, ...] = ("_log", ":log", "log2", "log_", "rubwood")
CRAFTED_WOOD_EXCLUSIONS: tuple[str, ...] = (
    "door",
    "plank",
    "slab",
    "stair",
    "fence",
    "gate",
    "chest",
    "table",
    "workbench",
    "sign",
    "trapdoor",
    "pressure_plate",
    "button",
    "ladder",
    "bookshelf",
    "bed",
    "boat",
    "barrel",
    "crate",
    "drawer",
    "stick",
    "sapling",
    "leaves",
    "leaf",
)

#: Blocks that kill a walking player.
HAZARD_BLOCKS: tuple[str, ...] = ("lava", "fire")

#: Blocks worth reporting in ``status``.
BASE_BLOCK_KEYWORDS: tuple[str, ...] = (
    "crafting_table",
    "workbench",
    "chest",
    "furnace",
    "bed",
    "gregtech:",
    "gt.block",
    "machine",
    "barrel",
    "drawer",
    "anvil",
    "toolstation",
    "tconstruct:",
    "partbuilder",
    "stenciltable",
)

#: Exact short registry names (after ``:``) of non-colliding plants/decorations treated as passable.
PASSABLE_PLANT_EXACT: frozenset[str] = frozenset(
    {
        "tallgrass",
        "double_plant",
        "yellow_flower",
        "red_flower",
        "deadbush",
        "sapling",
        "reeds",
        "sugar_cane",
        "wheat",
        "carrots",
        "potatoes",
        "nether_wart",
        "cocoa",
        "vine",
        "waterlily",
        "torch",
        "redstone_torch",
        "unlit_redstone_torch",
        "carpet",
        "rail",
        "golden_rail",
        "detector_rail",
        "activator_rail",
        "snow_layer",
        "redstone_wire",
        "lever",
        "wooden_button",
        "stone_button",
        "standing_sign",
        "wall_sign",
        "brown_mushroom",
        "red_mushroom",
    }
)

#: Substring tokens in modded plant ids that are non-colliding when no solid full-block token is present.
PASSABLE_PLANT_SUBSTRINGS: tuple[str, ...] = (
    "tallgrass",
    "shortgrass",
    "double_plant",
    "flower",
    "fern",
    "sapling",
    "deadbush",
    "shrub",
    "sugar_cane",
    "reeds",
    "weed",
)

#: Full-block exclusions so passable-plant heuristics never misclassify grass blocks or leaves.
SOLID_BLOCK_EXCLUSIONS: tuple[str, ...] = (
    "grass_block",
    "leaves",
    "leaf",
    "hay",
    "log",
    "wood",
    "plank",
    "chest",
    "barrel",
    "table",
    "stone",
    "dirt",
    "sand",
    "gravel",
    "clay",
    "ore",
    "brick",
    "slab",
    "stair",
    "fence",
    "wall",
    "door",
)

#: Low-value drops skipped at water edges by ``_collect_drops`` unless ``allow_water=True``.
LOW_VALUE_DROPS: tuple[str, ...] = (
    "sapling",
    "leaves",
    "leaf",
    "stick",
    "seeds",
    "tallgrass",
    "flower",
)

#: Station kind -> ``(blockFilter, matchTokens)`` for multiplayer-resilient discovery.
STATION_FILTERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "crafting_table": ("crafting_table,workbench", ("crafting_table", "workbench")),
    "furnace": ("furnace", ("furnace",)),
    "chest": ("chest,ironchest,barrel,drawer,crate", ("chest", "ironchest", "barrel", "drawer", "crate")),
    "tinkers": (
        "toolstation,tconstruct,partbuilder,stenciltable,toolforge,craftingstation",
        (
            "toolstation",
            "toolforge",
            "partbuilder",
            "part_builder",
            "stenciltable",
            "stencil_table",
            "patternchest",
            "craftingstation",
            "tconstruct:",
        ),
    ),
}

#: Food items that are never safe to eat (they poison / are useless).
UNSAFE_FOODS: tuple[str, ...] = (
    "rotten_flesh",
    "rotten flesh",
    "spider_eye",
    "spider eye",
    "poisonous_potato",
    "poisonous potato",
    "pufferfish",
    "raw_chicken",
    "raw chicken",
)

#: Known vanilla / GTNH food item ids (fallback when ``isFood`` is absent).
KNOWN_FOODS: frozenset[str] = frozenset(
    {
        "minecraft:apple",
        "minecraft:bread",
        "minecraft:porkchop",
        "minecraft:cooked_porkchop",
        "minecraft:beef",
        "minecraft:cooked_beef",
        "minecraft:chicken",
        "minecraft:cooked_chicken",
        "minecraft:fish",
        "minecraft:cooked_fish",
        "minecraft:potato",
        "minecraft:baked_potato",
        "minecraft:carrot",
        "minecraft:golden_carrot",
        "minecraft:golden_apple",
        "minecraft:melon",
        "minecraft:cookie",
        "minecraft:mushroom_stew",
        "minecraft:pumpkin_pie",
        "minecraft:beetroot",
        "minecraft:beetroot_soup",
    }
)

#: Display name substrings for food (GTNH adds many modded foods).
KNOWN_FOOD_WORDS: tuple[str, ...] = (
    "apple",
    "bread",
    "porkchop",
    "beef",
    "steak",
    "chicken",
    "fish",
    "potato",
    "carrot",
    "melon",
    "cookie",
    "stew",
    "pie",
    "sandwich",
    "cheese",
)

#: GT5 meta-tool aliases accepted by the ingredient matcher.
GT_TOOL_ALIASES: dict[str, tuple[str, ...]] = {
    "hammer": ("hammer",),
    "file": ("file",),
    "wrench": ("wrench",),
    "saw": ("saw",),
    "screwdriver": ("screwdriver", "screw driver"),
    "mortar": ("mortar",),
    "wirecutter": ("wire cutter", "wirecutter", "wire_cutter"),
}

GT_METATOOL_ID = "gregtech:gt.metatool.01"

#: Blocks mined away to unblock the line of sight to a log.
LEAF_KEYWORDS: tuple[str, ...] = ("leaves", "leaf")

#: Foliage that can be cleared if blocking movement when stuck (never dirt/grass/stone).
CLEARABLE_FOLIAGE_KEYWORDS: tuple[str, ...] = (
    "leaves",
    "leaf",
    "vine",
    "tallgrass",
    "double_plant",
    "web",
    "deadbush",
)

#: Terrain blocks strictly protected from accidental excavation during chop_tree.
PROTECTED_TERRAIN_KEYWORDS: tuple[str, ...] = (
    "dirt",
    "grass",
    "stone",
    "cobblestone",
    "gravel",
    "sand",
    "clay",
    "bedrock",
)

#: Safe temporary scaffold items usable for reaching overhead canopy logs.
SAFE_SCAFFOLD_IDS: tuple[str, ...] = (
    "minecraft:dirt",
    "minecraft:cobblestone",
    "minecraft:netherrack",
    "minecraft:planks",
)

#: Surface resource keywords surfaced in status & scan.
SURFACE_RESOURCE_KEYWORDS: tuple[str, ...] = (
    "gravel",
    "clay",
    "water",
    "garden",
    "reeds",
    "sugar_cane",
)

#: Items collected after a tree is felled.
DROP_KEYWORDS: tuple[str, ...] = ("log", "wood", "sapling", "stick", "apple")

#: Exit codes used by the CLI.
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_EMERGENCY = 2
EXIT_HAZARD = 3
EXIT_STUCK = 4
EXIT_PAUSED = 5
EXIT_CRAFT = 6


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SkillError(RuntimeError):
    """A compound skill failed in a recoverable, well understood way."""

    exit_code = EXIT_ERROR


class EmergencyAbort(SkillError):
    """The player took damage (or died) while a skill was running."""

    exit_code = EXIT_EMERGENCY

    def __init__(self, detail: str = "PLAYER_HURT") -> None:
        super().__init__(f"[EMERGENCY_ABORT: {detail}]")
        self.detail = detail


class HazardAbort(SkillError):
    """A cliff / lava / fire makes the next step unsafe."""

    exit_code = EXIT_HAZARD

    def __init__(self, detail: str = "HAZARD_DROP_OR_LAVA") -> None:
        super().__init__(f"[HAZARD_ABORT: {detail}]")
        self.detail = detail


class StuckTimeout(SkillError):
    """The player could not make progress towards the target."""

    exit_code = EXIT_STUCK

    def __init__(self, detail: str = "STUCK_TIMEOUT") -> None:
        super().__init__(f"[ABORT: {detail}]")
        self.detail = detail


class BridgePaused(SkillError):
    """The bridge is paused and the skill refuses to run."""

    exit_code = EXIT_PAUSED

    def __init__(self, reason: str = "NONE") -> None:
        super().__init__(f"[ABORT: BRIDGE_PAUSED ({reason})] use `resume` or --auto-resume")
        self.reason = reason


class CraftError(SkillError):
    """Crafting could not be completed (missing station, no output, ...)."""

    exit_code = EXIT_CRAFT


# ---------------------------------------------------------------------------
# Geometry / block / item helpers
# ---------------------------------------------------------------------------


def feet_y(player: PlayerInfo) -> int:
    """Feet block Y from the eye position reported by the 1.7.10 client."""

    return int(math.floor(player.pos[1] - EYE_HEIGHT))


def distance3(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def horizontal_distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.hypot(a[0] - b[0], a[2] - b[2])


def yaw_pitch_towards(pos: Sequence[float], target: Sequence[float]) -> tuple[float, float]:
    """Return ``(yaw, pitch)`` in degrees that look from *pos* to *target*."""

    dx = float(target[0]) - float(pos[0])
    dy = float(target[1]) - float(pos[1])
    dz = float(target[2]) - float(pos[2])
    yaw = math.degrees(math.atan2(-dx, dz))
    horizontal = math.hypot(dx, dz)
    pitch = math.degrees(math.atan2(-dy, horizontal)) if horizontal > 1e-6 else 0.0
    pitch = max(-85.0, min(85.0, pitch))
    return yaw, pitch


def yaw_for_vector(dx: float, dz: float) -> float:
    return math.degrees(math.atan2(-dx, dz))


def is_log_block(block: BlockInfo) -> bool:
    """``True`` for a tree wood/log block, excluding doors/planks/signs/chests."""

    id_lower = block.block.lower()
    if any(excl in id_lower for excl in CRAFTED_WOOD_EXCLUSIONS):
        return False
    if block.is_wood:
        return True
    disp_lower = (block.display_name or "").lower().strip()
    if any(excl in disp_lower for excl in CRAFTED_WOOD_EXCLUSIONS):
        return False
    if any(keyword in id_lower for keyword in LOG_KEYWORDS):
        return True
    return (
        disp_lower.endswith("wood")
        or disp_lower.endswith("log")
        or disp_lower.endswith("logs")
        or disp_lower in ("wood", "log")
    )


def is_hazard_block(block: BlockInfo | None) -> bool:
    if block is None:
        return False
    haystack = f"{block.block} {block.display_name}".lower()
    return any(keyword in haystack for keyword in HAZARD_BLOCKS)


def is_leaf_block(block: BlockInfo | None) -> bool:
    if block is None:
        return False
    haystack = f"{block.block} {block.display_name}".lower()
    return any(keyword in haystack for keyword in LEAF_KEYWORDS)


def is_base_block(block: BlockInfo) -> bool:
    haystack = f"{block.block} {block.display_name}".lower()
    return any(keyword in haystack for keyword in BASE_BLOCK_KEYWORDS)


def is_food_container_item(item: ItemInfo) -> bool:
    """``True`` for Spice of Life lunch bags / lunch boxes."""

    id_low = item.item.lower()
    return item.is_food_container or "lunchbag" in id_low or "lunchbox" in id_low


def is_food_item(item: ItemInfo) -> bool:
    """``True`` when the stack is edible (``isFood``, non-empty lunchbag, or known food)."""

    if is_food_container_item(item):
        if item.lunchbag_contents:
            return True
        return bool(item.is_food)
    if item.is_food:
        return True
    identifier = item.item.lower()
    if identifier in KNOWN_FOODS:
        return True
    display = (item.display_name or "").lower()
    return any(word in display for word in KNOWN_FOOD_WORDS)


def is_safe_food(item: ItemInfo) -> bool:
    """Edible *and* not one of the poisonous/unsafe GTNH foods."""

    if not is_food_item(item):
        return False
    if is_food_container_item(item) and item.lunchbag_contents:
        return any(
            not any(
                keyword in f"{entry.get('item', '')} {entry.get('displayName', '')}".lower()
                for keyword in UNSAFE_FOODS
            )
            for entry in item.lunchbag_contents
        )
    haystack = f"{item.item} {item.display_name}".lower()
    return not any(keyword in haystack for keyword in UNSAFE_FOODS)


def is_low_value_drop(item: ItemInfo | None) -> bool:
    """``True`` for saplings/seeds/sticks/foliage that shouldn't risk water hazards."""

    if item is None:
        return False
    haystack = f"{item.item} {item.display_name}".lower()
    return any(keyword in haystack for keyword in LOW_VALUE_DROPS)


def is_passable_block(block: BlockInfo | None) -> bool:
    """``True`` for air, non-solid blocks, and non-colliding plants/decorations."""

    if block is None:
        return True
    if block.solid is False:
        return True
    id_low = block.block.lower()
    short = id_low.split(":", 1)[-1]
    if short in PASSABLE_PLANT_EXACT:
        return True
    if short == "grass":
        return False
    disp_low = (block.display_name or "").lower()
    if any(excl in short for excl in SOLID_BLOCK_EXCLUSIONS):
        return False
    if "flower" in disp_low and "pot" in disp_low:
        return False
    return any(tok in short for tok in PASSABLE_PLANT_SUBSTRINGS)


def is_blocking_block(block: BlockInfo | None) -> bool:
    """``True`` when *block* physically impedes walking through its cell."""

    return block is not None and not is_passable_block(block)


def is_pickup_item(item: ItemInfo | None) -> bool:
    if item is None:
        return False
    haystack = f"{item.item} {item.display_name}".lower()
    return any(keyword in haystack for keyword in DROP_KEYWORDS)


def item_has_durability(item: ItemInfo) -> bool:
    if item.tinkers_broken:
        return False
    return item.durability_remaining is None or item.durability_remaining > 0


def is_axe(item: ItemInfo) -> bool:
    if item.tinkers_broken:
        return False
    if "axe" in [cls.lower() for cls in item.tool_classes]:
        return True
    haystack = f"{item.item} {item.display_name}".lower()
    if "pickaxe" in haystack:
        return False
    return any(tok in haystack for tok in ("axe", "hatchet", "lumberaxe", "mattock"))


def is_pickaxe(item: ItemInfo) -> bool:
    if item.tinkers_broken:
        return False
    if "pickaxe" in [cls.lower() for cls in item.tool_classes]:
        return True
    haystack = f"{item.item} {item.display_name}".lower()
    if "pickaxe" in haystack or "mattock" in haystack:
        return True
    return "tconstruct" in haystack and "hammer" in haystack


def is_shovel(item: ItemInfo) -> bool:
    if item.tinkers_broken:
        return False
    if "shovel" in [cls.lower() for cls in item.tool_classes]:
        return True
    haystack = f"{item.item} {item.display_name}".lower()
    return any(tok in haystack for tok in ("shovel", "spade", "excavator", "mattock"))


def is_sword(item: ItemInfo) -> bool:
    if item.tinkers_broken:
        return False
    haystack = f"{item.item} {item.display_name}".lower()
    return any(
        tok in haystack
        for tok in ("sword", "blade", "dagger", "rapier", "cutlass", "cleaver", "frypan")
    )


def is_surface_resource_block(block: BlockInfo) -> bool:
    haystack = f"{block.block} {block.display_name}".lower()
    return any(keyword in haystack for keyword in SURFACE_RESOURCE_KEYWORDS)


def is_foliage_block(block: BlockInfo | None) -> bool:
    if block is None:
        return False
    haystack = f"{block.block} {block.display_name}".lower()
    return any(keyword in haystack for keyword in CLEARABLE_FOLIAGE_KEYWORDS)


def is_protected_terrain(block: BlockInfo | None) -> bool:
    if block is None:
        return False
    id_low = block.block.lower()
    name_part = id_low.split(":", 1)[-1]
    return any(name_part == kw or name_part.endswith("_" + kw) for kw in PROTECTED_TERRAIN_KEYWORDS)


def required_tool_for_block(block: BlockInfo | None) -> str | None:
    """Return ``'axe' | 'pickaxe' | 'shovel' | None`` from Forge metadata + block name."""

    if block is None:
        return None
    if block.harvest_tool:
        tool = block.harvest_tool.strip().lower()
        if tool in ("axe", "pickaxe", "shovel"):
            return tool
    if is_log_block(block):
        return "axe"
    haystack = f"{block.block} {block.display_name}".lower()
    if any(k in haystack for k in ("plank", "chest", "crafting_table", "workbench", "door", "fence", "ladder", "sign")):
        return "axe"
    if any(k in haystack for k in ("gravel", "dirt", "grass", "sand", "clay", "snow", "soul_sand", "mycelium")):
        return "shovel"
    if any(k in haystack for k in ("stone", "cobble", "ore", "furnace", "brick", "obsidian", "iron", "steel", "bronze", "machine", "gregtech:")):
        return "pickaxe"
    return None


def _tool_rank(item: ItemInfo, tool_kind: str, held_slot: int | None) -> tuple[int, int, int, int, int]:
    harvest = item.harvest_levels.get(tool_kind, -1)
    if harvest < 0 and item.tinkers_harvest_level is not None:
        harvest = item.tinkers_harvest_level
    if harvest < 0:
        name = f"{item.item} {item.display_name}".lower()
        if any(m in name for m in ("diamond", "steel", "cobalt", "manyullyn", "titanium")):
            harvest = 3
        elif any(m in name for m in ("iron", "bronze", "invar")):
            harvest = 2
        elif any(m in name for m in ("stone", "flint")):
            harvest = 1
        elif any(m in name for m in ("wood", "gold")):
            harvest = 0
    low_durability_penalty = 0 if (item.durability_remaining is None or item.durability_remaining > 2) else -1
    tic_level = item.tinkers_tool_level or 0
    in_hotbar = 1 if (item.slot is not None and item.slot < 9) else 0
    is_held = 1 if (held_slot is not None and item.slot == held_slot) else 0
    return (low_durability_penalty, harvest, tic_level, in_hotbar, is_held)


def choose_best_tool(state: StateSnapshot, tool_kind: str) -> ItemInfo | None:
    """Select the highest-tier unbroken tool matching *tool_kind* from inventory."""

    if state.inventory is None:
        return None
    matchers = {
        "axe": is_axe,
        "pickaxe": is_pickaxe,
        "shovel": is_shovel,
        "sword": is_sword,
    }
    matcher = matchers.get(tool_kind.lower())
    if matcher is None:
        return None
    candidates = [
        item for item in state.inventory.slots if matcher(item) and item_has_durability(item)
    ]
    if not candidates:
        return None
    held_slot = state.player.held_slot if state.player else None
    candidates.sort(
        key=lambda item: (
            _tool_rank(item, tool_kind.lower(), held_slot),
            -(item.slot if item.slot is not None else 999),
        ),
        reverse=True,
    )
    return candidates[0]


def is_gt_tool_alias(query: str) -> bool:
    return query.strip().lower().replace(" ", "") in GT_TOOL_ALIASES


def item_matches(item: ItemInfo, query: str) -> bool:
    """Match an item against a recipe query (see the spec for the grammar)."""

    raw = (query or "").strip()
    if not raw:
        return False
    lowered = raw.lower()

    # GT5 meta-tool aliases (Hammer, File, Wrench, Saw, Screwdriver, ...).
    alias_key = lowered.replace(" ", "").replace("_", "")
    if alias_key in GT_TOOL_ALIASES:
        if item.item.lower() != GT_METATOOL_ID:
            return False
        if item.durability_remaining is not None and item.durability_remaining <= 0:
            return False
        haystack = f"{item.display_name} {item.item}".lower()
        return any(word in haystack for word in GT_TOOL_ALIASES[alias_key])

    # Explicit registry id: modid:name or modid:name:meta.
    if ":" in raw:
        parts = raw.split(":")
        if len(parts) >= 2:
            wanted = f"{parts[0]}:{parts[1]}".lower()
            if item.item.lower() != wanted:
                return False
            if len(parts) >= 3 and parts[2] not in ("", "*"):
                try:
                    return int(parts[2]) == item.meta
                except ValueError:
                    return False
            return True

    # Semantic groups used by the built-in recipes.
    if lowered in ("log", "logs", "wood"):
        return is_log_block_placeholder(item)
    if lowered in ("planks", "plank"):
        return "plank" in item.item.lower() or "plank" in (item.display_name or "").lower()
    if lowered in ("wool", "any_wool"):
        return "wool" in item.item.lower() or "wool" in (item.display_name or "").lower()
    if lowered in ("coal", "charcoal", "coal_or_charcoal"):
        haystack = f"{item.item} {item.display_name}".lower()
        return "coal" in haystack
    if lowered in ("cobblestone", "cobble"):
        return item.item.lower() == "minecraft:cobblestone" or "cobble" in (item.display_name or "").lower()
    if lowered in ("stick", "sticks"):
        return item.item.lower() == "minecraft:stick" or "stick" in (item.display_name or "").lower()
    if lowered in ("gravel",):
        return item.item.lower() == "minecraft:gravel" or "gravel" in (item.display_name or "").lower()

    # Display name substring / registry substring fallback.
    return lowered in item.item.lower() or lowered in (item.display_name or "").lower()


def is_log_block_placeholder(item: ItemInfo) -> bool:
    """Item variant of :func:`is_log_block` (used by the ``planks`` recipe)."""

    identifier = item.item.lower()
    if any(keyword in identifier for keyword in ("_log", ":log", "log2", "_wood")):
        return True
    display = (item.display_name or "").lower().strip()
    # "Oak Wood" is a log, "Oak Wood Planks" is not.
    return display.endswith("wood") or display.endswith("log") or display.endswith("logs")


# ---------------------------------------------------------------------------
# Recipes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Recipe:
    """One crafting recipe (grid slot -> ingredient query)."""

    name: str
    grid: Mapping[int, str]
    station: str = "inventory"  # "inventory" (2x2) or "table" (3x3)
    fallbacks: tuple[Mapping[int, str], ...] = ()
    explicit_station: bool = False

    def grid_variants(self) -> list[tuple[Mapping[int, str], bool]]:
        variants = [(self.grid, False)]
        variants.extend((fallback, True) for fallback in self.fallbacks)
        return variants


def _ring(ingredient: str) -> dict[int, str]:
    return {slot: ingredient for slot in range(1, 10) if slot != 5}


RECIPES: dict[str, Recipe] = {
    "planks": Recipe("planks", {1: "log"}, station="inventory"),
    "sticks": Recipe("sticks", {2: "planks", 3: "planks"}, station="inventory"),
    "crafting_table": Recipe(
        "crafting_table", {1: "planks", 2: "planks", 3: "planks", 4: "planks"}, station="inventory"
    ),
    "flint": Recipe(
        "flint",
        {1: "gravel", 2: "gravel", 3: "gravel"},
        station="inventory",
        fallbacks=({1: "gravel", 5: "gravel", 9: "gravel"}, {4: "gravel", 5: "gravel", 6: "gravel"}),
    ),
    "torch": Recipe("torch", {1: "coal", 3: "stick"}, station="inventory"),
    "chest": Recipe("chest", _ring("planks"), station="table"),
    "furnace": Recipe("furnace", _ring("cobblestone"), station="table"),
    "wooden_pickaxe": Recipe(
        "wooden_pickaxe",
        {1: "planks", 2: "planks", 3: "planks", 5: "stick", 8: "stick"},
        station="table",
    ),
    "wooden_axe": Recipe(
        "wooden_axe", {1: "planks", 2: "planks", 4: "planks", 5: "stick", 8: "stick"}, station="table"
    ),
    "wooden_shovel": Recipe(
        "wooden_shovel", {2: "planks", 5: "stick", 8: "stick"}, station="table"
    ),
    "wooden_sword": Recipe("wooden_sword", {1: "planks", 4: "planks", 7: "stick"}, station="table"),
    "stone_pickaxe": Recipe(
        "stone_pickaxe",
        {1: "cobblestone", 2: "cobblestone", 3: "cobblestone", 5: "stick", 8: "stick"},
        station="table",
    ),
    "bed": Recipe(
        "bed",
        {4: "planks", 5: "planks", 6: "planks", 7: "wool", 8: "wool", 9: "wool"},
        station="table",
    ),
    "slab": Recipe("slab", {7: "planks", 8: "planks", 9: "planks"}, station="table"),
    "door": Recipe(
        "door",
        {1: "planks", 2: "planks", 4: "planks", 5: "planks", 7: "planks", 8: "planks"},
        station="table",
    ),
    "ladder": Recipe(
        "ladder",
        {1: "stick", 3: "stick", 4: "stick", 5: "stick", 6: "stick", 7: "stick", 9: "stick"},
        station="table",
    ),
    "fence": Recipe(
        "fence",
        {4: "planks", 5: "stick", 6: "planks", 7: "planks", 8: "stick", 9: "planks"},
        station="table",
    ),
    "trapdoor": Recipe(
        "trapdoor",
        {4: "planks", 5: "planks", 6: "planks", 7: "planks", 8: "planks", 9: "planks"},
        station="table",
    ),
    "clay_block": Recipe(
        "clay_block",
        {1: "clay_ball", 2: "clay_ball", 3: "clay_ball", 4: "clay_ball"},
        station="inventory",
    ),
    "brick_block": Recipe(
        "brick_block",
        {1: "minecraft:brick", 2: "minecraft:brick", 3: "minecraft:brick", 4: "minecraft:brick"},
        station="inventory",
    ),
    "flint_pickaxe": Recipe(
        "flint_pickaxe",
        {1: "flint", 2: "flint", 3: "flint", 5: "stick", 8: "stick"},
        station="table",
    ),
    "flint_axe": Recipe(
        "flint_axe",
        {1: "flint", 2: "flint", 4: "flint", 5: "stick", 8: "stick"},
        station="table",
    ),
    "flint_shovel": Recipe(
        "flint_shovel",
        {2: "flint", 5: "stick", 8: "stick"},
        station="table",
    ),
    "flint_sword": Recipe(
        "flint_sword",
        {2: "flint", 5: "flint", 8: "stick"},
        station="table",
    ),
    "iron_plate": Recipe(
        "iron_plate",
        {1: "Hammer", 4: "iron_ingot", 7: "iron_ingot"},
        station="table",
    ),
    "iron_rod": Recipe(
        "iron_rod",
        {1: "File", 4: "iron_ingot"},
        station="table",
    ),
}

RECIPE_ALIASES = {
    "plank": "planks",
    "stick": "sticks",
    "workbench": "crafting_table",
    "table": "crafting_table",
    "wood_pickaxe": "wooden_pickaxe",
    "wood_axe": "wooden_axe",
    "wood_shovel": "wooden_shovel",
    "wood_sword": "wooden_sword",
    "stone_pick": "stone_pickaxe",
    "pickaxe": "wooden_pickaxe",
    "axe": "wooden_axe",
    "shovel": "wooden_shovel",
    "sword": "wooden_sword",
}


def _normalise_slot(value: Any) -> int:
    try:
        slot = int(value)
    except (TypeError, ValueError) as exc:
        raise CraftError(f"invalid crafting grid slot {value!r}") from exc
    if not 1 <= slot <= 9:
        raise CraftError(f"crafting grid slot must be 1..9, got {slot}")
    return slot


def parse_recipe_spec(spec: str, *, station_override: str = "auto") -> Recipe:
    """Parse a named recipe or an explicit grid/slot specification."""

    text = (spec or "").strip()
    if not text:
        raise CraftError("empty recipe specification")

    grid: dict[int, str] | None = None
    station = "auto"

    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CraftError(f"recipe JSON is invalid: {exc}") from exc
        if not isinstance(payload, dict):
            raise CraftError("recipe JSON must be an object")
        raw_grid = payload.get("grid")
        if not isinstance(raw_grid, dict) or not raw_grid:
            raise CraftError("recipe JSON needs a non-empty 'grid' object")
        grid = {_normalise_slot(slot): str(query) for slot, query in raw_grid.items()}
        station = str(payload.get("station", "auto")).lower()
    elif "=" in text:
        grid = {}
        for chunk in text.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if "=" not in chunk:
                raise CraftError(f"invalid slot=query pair {chunk!r}")
            slot_text, query = chunk.split("=", 1)
            query = query.strip()
            if not query:
                raise CraftError(f"missing ingredient query in {chunk!r}")
            grid[_normalise_slot(slot_text)] = query
        if not grid:
            raise CraftError("recipe spec contained no slot=query pairs")
    else:
        key = text.lower().replace(" ", "_").replace("-", "_")
        key = RECIPE_ALIASES.get(key, key)
        recipe = RECIPES.get(key)
        if recipe is None:
            known = ", ".join(sorted(RECIPES))
            raise CraftError(f"unknown recipe {spec!r}; built-in recipes: {known}")
        if station_override != "auto":
            _validate_grid(recipe.grid, station_override)
            return Recipe(
                recipe.name,
                recipe.grid,
                station_override,
                recipe.fallbacks,
                explicit_station=True,
            )
        return recipe

    requested = station_override if station_override != "auto" else station
    if requested not in ("auto", "inventory", "table"):
        raise CraftError(f"station must be auto|inventory|table, got {requested!r}")
    explicit = requested != "auto"
    if requested == "auto":
        requested = "inventory" if max(grid) <= 4 else "table"
    _validate_grid(grid, requested)
    return Recipe("custom", grid, requested, explicit_station=explicit)


def _validate_grid(grid: Mapping[int, str], station: str) -> None:
    if station == "inventory":
        bad = sorted(slot for slot in grid if slot > 4)
        if bad:
            raise CraftError(
                f"slots {bad} do not fit the 2x2 inventory grid (1..4); use --station table"
            )
    else:
        if not any(slot <= 9 for slot in grid):  # pragma: no cover - always true
            raise CraftError("3x3 recipe needs at least one grid slot")


def adapt_grid(grid: Mapping[int, str], layout: "GuiLayout") -> dict[int, str]:
    """Map a recipe grid onto the layout actually open (2x2 <-> 3x3)."""

    if layout.kind == "inventory":
        if max(grid) <= 4:
            return dict(grid)
        if set(grid) <= {1, 2, 4, 5}:
            remap = {1: 1, 2: 2, 4: 3, 5: 4}
            return {remap[slot]: query for slot, query in grid.items()}
        raise CraftError(f"recipe grid {sorted(grid)} does not fit the 2x2 inventory grid")

    if max(grid) <= 4:
        remap = {1: 1, 2: 2, 3: 4, 4: 5}
        return {remap[slot]: query for slot, query in grid.items()}
    return dict(grid)


# ---------------------------------------------------------------------------
# GUI layouts
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GuiLayout:
    """Slot numbering of an open container (protocol 1.1.0 numbering)."""

    kind: str  # "inventory" or "table"
    output: int
    grid: tuple[int, ...]
    main_start: int
    hotbar_start: int

    def player_slot_to_container(self, player_slot: int) -> int:
        """Translate a ``StateSnapshot`` inventory slot to a container slot."""

        if player_slot < 9:
            return self.hotbar_start + player_slot
        if self.kind == "inventory":
            return player_slot
        return player_slot + 1

    def hotbar_container_slot(self, hotbar_slot: int) -> int:
        return self.hotbar_start + hotbar_slot


INVENTORY_LAYOUT = GuiLayout("inventory", 0, (1, 2, 3, 4), main_start=9, hotbar_start=36)
TABLE_LAYOUT = GuiLayout("table", 0, tuple(range(1, 10)), main_start=10, hotbar_start=37)


def tinkers_gui_kind(open_gui: OpenGuiInfo | None) -> str | None:
    """Return canonical Tinkers station kind when *open_gui* is a Tinkers Construct screen."""

    if open_gui is None or not open_gui.is_open:
        return None
    if open_gui.gui_meta and open_gui.gui_meta.get("isTinkersGui"):
        kind = open_gui.gui_meta.get("stationKind")
        return str(kind) if kind else "tinkers"
    gui_class = (open_gui.gui_class or "").lower()
    if "partcrafter" in gui_class:
        return "tinkers_part_builder"
    if "toolforge" in gui_class:
        return "tinkers_tool_forge"
    if "toolstation" in gui_class:
        return "tinkers_tool_station"
    if "stenciltable" in gui_class:
        return "tinkers_stencil_table"
    if "patternchest" in gui_class:
        return "tinkers_pattern_chest"
    return None


def is_tinkers_gui(open_gui: OpenGuiInfo | None) -> bool:
    return tinkers_gui_kind(open_gui) is not None


def layout_for_open_gui(open_gui: OpenGuiInfo | None) -> GuiLayout | None:
    if open_gui is None or not open_gui.is_open:
        return None
    if is_tinkers_gui(open_gui):
        return None
    gui_class = (open_gui.gui_class or "").lower()
    if "crafting" in gui_class or "workbench" in gui_class:
        return TABLE_LAYOUT
    if "inventory" in gui_class:
        return INVENTORY_LAYOUT
    return None


# ---------------------------------------------------------------------------
# Status helpers
# ---------------------------------------------------------------------------


def day_phase(world_time: int | None) -> str:
    if world_time is None:
        return "UNKNOWN"
    phase = world_time % 24000
    if phase < 12000:
        return "DAY"
    if phase < 13000:
        return "DUSK WARNING"
    return "PITCH-BLACK NIGHT DANGER"


def _fmt(value: float | int | None, digits: int = 1) -> str:
    if value is None:
        return "?"
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return f"{value:.{digits}f}"


def _fmt_pos(values: Sequence[float | int] | None, digits: int = 1) -> str:
    if not values:
        return "?"
    return "(" + ", ".join(_fmt(value, digits) for value in values) + ")"


def _durability_suffix(item: ItemInfo) -> str:
    percent = item.durability_percent
    if percent is None:
        return ""
    kind = "GT tool" if item.is_gt_tool else "durability"
    return f" -- {kind} {percent:.1f}%"


def group_inventory(inventory: InventoryInfo | None) -> list[dict[str, Any]]:
    """Group identical stacks and keep their player slot numbers."""

    if inventory is None:
        return []
    groups: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in inventory.slots:
        key = (item.item, item.meta, item.damage, item.max_damage)
        group = groups.get(key)
        if group is None:
            groups[key] = {
                "item": item,
                "count": item.count,
                "slots": [item.slot] if item.slot is not None else [],
            }
        else:
            group["count"] += item.count
            if item.slot is not None:
                group["slots"].append(item.slot)
    ordered = list(groups.values())
    ordered.sort(key=lambda group: min(group["slots"]) if group["slots"] else 10**6)
    return ordered


def build_status_data(state: StateSnapshot, radius: int) -> dict[str, Any]:
    """Turn a snapshot into the structured ``status --json`` document."""

    player = state.player
    data: dict[str, Any] = {
        "bridge": {
            "status": "ACTIVE" if not state.paused else "PAUSED",
            "pauseReason": state.pause_reason.value,
            "tick": state.tick,
            "inWorld": state.in_world,
            "activeAction": state.active_action,
            "radius": radius,
        },
        "player": None,
        "safety": {
            "hurt": bool(player and player.hurt_time > 0),
            "hurtTime": player.hurt_time if player else 0,
            "health": player.health if player else None,
            "maxHealth": player.max_health if player else None,
            "hostiles": [
                {
                    "entityId": hostile.entity_id,
                    "name": hostile.name,
                    "pos": list(hostile.pos),
                    "dist": hostile.dist,
                    "health": hostile.health,
                }
                for hostile in state.nearby_hostiles
            ],
            "night": bool(player and player.world_time is not None and (player.world_time % 24000) >= 13000),
        },
        "blocks": {
            "interactive": [],
            "wood": [],
            "surface": [],
        },
        "drops": [],
        "cursor": None,
        "heldItem": None,
        "offhandItem": None,
        "armor": [],
        "triggers": {
            "pending": state.pending_trigger_count,
            "latest": state.latest_trigger,
        },
        "inventory": [],
    }
    if player is not None:
        data["player"] = {
            "pos": list(player.pos),
            "eye_pos": list(player.pos),
            "feet": [player.pos[0], feet_y(player), player.pos[2]],
            "feet_y": feet_y(player),
            "dimension": player.dimension,
            "worldTime": player.world_time,
            "phase": day_phase(player.world_time),
            "health": player.health,
            "maxHealth": player.max_health,
            "food": player.food,
            "saturation": player.saturation,
            "heldSlot": player.held_slot,
            "hurtTime": player.hurt_time,
            "onGround": player.on_ground,
            "isDead": player.is_dead,
            "yaw": player.yaw,
            "pitch": player.pitch,
        }
    for block in state.nearby_blocks:
        if is_log_block(block):
            data["blocks"]["wood"].append(
                {
                    "block": block.block,
                    "meta": block.meta,
                    "displayName": block.display_name,
                    "pos": list(block.pos),
                    "dist": block.dist,
                }
            )
        elif is_base_block(block):
            data["blocks"]["interactive"].append(
                {
                    "block": block.block,
                    "meta": block.meta,
                    "displayName": block.display_name,
                    "pos": list(block.pos),
                    "dist": block.dist,
                }
            )
        elif is_surface_resource_block(block):
            data["blocks"]["surface"].append(
                {
                    "block": block.block,
                    "meta": block.meta,
                    "displayName": block.display_name,
                    "pos": list(block.pos),
                    "dist": block.dist,
                }
            )
    data["blocks"]["wood"].sort(key=lambda entry: entry["dist"] if entry["dist"] is not None else 1e9)
    data["blocks"]["interactive"].sort(
        key=lambda entry: entry["dist"] if entry["dist"] is not None else 1e9
    )
    data["blocks"]["surface"].sort(
        key=lambda entry: entry["dist"] if entry["dist"] is not None else 1e9
    )
    data["drops"] = [
        {
            "entityId": drop.entity_id,
            "pos": list(drop.pos),
            "dist": drop.dist,
            "item": None
            if drop.item is None
            else {
                "item": drop.item.item,
                "meta": drop.item.meta,
                "count": drop.item.count,
                "displayName": drop.item.display_name,
            },
        }
        for drop in sorted(
            state.nearby_drops,
            key=lambda entry: entry.dist if entry.dist is not None else 1e9,
        )
    ]
    cursor = state.cursor_item
    if cursor is not None:
        data["cursor"] = {
            "item": cursor.item,
            "meta": cursor.meta,
            "count": cursor.count,
            "displayName": cursor.display_name,
        }
    held = state.inventory.held_item if state.inventory and state.inventory.held_item is not None else state.held_item
    if held is not None:
        data["heldItem"] = {
            "item": held.item,
            "meta": held.meta,
            "count": held.count,
            "displayName": held.display_name,
            "slot": held.slot,
            "toolClasses": list(held.tool_classes),
            "durabilityPercent": held.durability_percent,
        }
    offhand = state.inventory.offhand_item if state.inventory else None
    if offhand is not None:
        data["offhandItem"] = {
            "item": offhand.item,
            "meta": offhand.meta,
            "count": offhand.count,
            "displayName": offhand.display_name,
        }
    if state.inventory and state.inventory.armor:
        data["armor"] = [
            None
            if piece is None
            else {"item": piece.item, "displayName": piece.display_name, "durabilityPercent": piece.durability_percent}
            for piece in state.inventory.armor
        ]
    for group in group_inventory(state.inventory):
        item: ItemInfo = group["item"]
        inv_entry: dict[str, Any] = {
            "item": item.item,
            "meta": item.meta,
            "count": group["count"],
            "displayName": item.display_name,
            "slots": list(group["slots"]),
            "hotbar": [slot for slot in group["slots"] if slot < 9],
            "durabilityPercent": item.durability_percent,
            "isFood": is_food_item(item),
            "foodHeal": item.food_heal,
        }
        if item.tinkers_harvest_level is not None or item.tinkers_tool_level is not None or item.tinkers_broken:
            inv_entry["tinkersHarvestLevel"] = item.tinkers_harvest_level
            inv_entry["tinkersToolLevel"] = item.tinkers_tool_level
            inv_entry["tinkersBroken"] = item.tinkers_broken
        if is_food_container_item(item):
            inv_entry["isFoodContainer"] = True
            inv_entry["lunchbagContents"] = list(item.lunchbag_contents)
        data["inventory"].append(inv_entry)
    if state.gui_open and state.open_gui is not None:
        data["openGui"] = {
            "guiClass": state.open_gui.gui_class,
            "stationKind": tinkers_gui_kind(state.open_gui)
            or (state.open_gui.gui_meta or {}).get("stationKind"),
            "isTinkersGui": is_tinkers_gui(state.open_gui),
            "guiMeta": state.open_gui.gui_meta,
        }
    return data


def render_status(data: Mapping[str, Any]) -> str:
    """Render the concise human readable status summary."""

    bridge = data["bridge"]
    lines: list[str] = [
        f"GTNH bridge: {bridge['status']} (pauseReason={bridge['pauseReason']})"
        f" tick={bridge['tick']} inWorld={bridge['inWorld']}"
        f" activeAction={bridge['activeAction'] or 'none'}"
    ]
    player = data.get("player")
    if player is None:
        lines.append("Player: no player loaded")
    else:
        lines.append(
            f"Player: pos={_fmt_pos(player['feet'])} eye_pos={_fmt_pos(player['eye_pos'])}"
            f" feet_y={player['feet_y']}"
        )
        lines.append(
            f"Dimension: {player['dimension']} | Phase: {player['phase']}"
            f" | worldTime={_fmt(player['worldTime'])}"
        )
        if player["isDead"]:
            lines.append("ALERT: player is dead")
        if player["hurtTime"] > 0:
            lines.append(f"ALERT: player is hurt (hurtTime={player['hurtTime']})")
    safety = data.get("safety", {})
    if safety.get("health") is not None:
        lines.append(
            f"Health: {_fmt(safety['health'])}/{_fmt(safety['maxHealth'])}"
            f" | Food: {player['food']} | Saturation: {_fmt(player['saturation'])}"
            f" | heldSlot: {player['heldSlot']}"
            if player
            else "Health: ?"
        )
    hostiles = safety.get("hostiles") or []
    if hostiles:
        names = ", ".join(
            f"{hostile['name']} d={_fmt(hostile['dist'])}" for hostile in hostiles[:6]
        )
        lines.append(f"ALERT: {len(hostiles)} hostile mob(s) nearby: {names}")
    if safety.get("night"):
        lines.append("ALERT: PITCH-BLACK NIGHT DANGER (hostile spawn window)")

    interactive = data["blocks"]["interactive"]
    if interactive:
        rendered = ", ".join(
            f"{entry['block']} @{_fmt_pos(entry['pos'])} d={_fmt(entry['dist'])}"
            for entry in interactive[:8]
        )
        lines.append(f"Interactive blocks: {rendered}")
    else:
        lines.append("Interactive blocks: none")
    wood = data["blocks"]["wood"]
    if wood:
        nearest = wood[0]
        lines.append(
            f"Wood logs ({len(wood)}): {nearest['block']} @{_fmt_pos(nearest['pos'])}"
            f" d={_fmt(nearest['dist'])}"
        )
    else:
        lines.append("Wood logs: none")

    surface = data["blocks"].get("surface") or []
    if surface:
        rendered = ", ".join(
            f"{entry['block']} @{_fmt_pos(entry['pos'])} d={_fmt(entry['dist'])}"
            for entry in surface[:6]
        )
        lines.append(f"Surface resources ({len(surface)}): {rendered}")

    triggers = data.get("triggers") or {}
    if triggers.get("pending"):
        latest = triggers.get("latest") or {}
        lines.append(
            f"Pending /ai triggers ({triggers['pending']}): {latest.get('text', '')!r}"
        )

    drops = data.get("drops") or []
    if drops:
        rendered = ", ".join(
            f"{drop['item']['displayName'] if drop['item'] else 'unknown'} x"
            f"{drop['item']['count'] if drop['item'] else '?'} @{_fmt_pos(drop['pos'])}"
            for drop in drops[:8]
        )
        lines.append(f"Ground drops ({len(drops)}): {rendered}")
    else:
        lines.append("Ground drops: none")

    cursor = data.get("cursor")
    if cursor:
        lines.append(
            f"WARNING: cursor item {cursor['displayName']} ({cursor['item']}:{cursor['meta']}"
            f" x{cursor['count']}) -- place it before world actions"
        )
    else:
        lines.append("Cursor: empty")

    held_item = data.get("heldItem")
    offhand_item = data.get("offhandItem")
    if held_item is not None or offhand_item is not None:
        held_text = (
            f"{held_item['displayName']} [{held_item['item']}:{held_item['meta']}]"
            if held_item
            else "empty"
        )
        off_text = (
            f" | Offhand: {offhand_item['displayName']}"
            if offhand_item
            else ""
        )
        lines.append(f"Held: {held_text}{off_text}")

    inventory = data.get("inventory") or []
    total = sum(entry["count"] for entry in inventory)
    lines.append(f"Inventory ({total} items, {len(inventory)} stacks):")
    if not inventory:
        lines.append("  (empty)")
    held_slot = player["heldSlot"] if player else None
    for entry in inventory:
        slots = ", ".join(str(slot) for slot in entry["slots"][:6])
        hotbar = ", ".join(str(slot) for slot in entry["hotbar"])
        markers = []
        if held_slot is not None and held_slot in entry["slots"]:
            markers.append("*held*")
        if entry["isFood"]:
            heal = f" +{entry['foodHeal']}" if entry.get("foodHeal") is not None else ""
            markers.append(f"[food{heal}]")
        if entry.get("isFoodContainer"):
            bag_items = [str(c.get("displayName") or c.get("item")) for c in (entry.get("lunchbagContents") or [])]
            bag_desc = ", ".join(bag_items[:3]) if bag_items else "empty"
            markers.append(f"[lunchbag: {bag_desc}]")
        if entry.get("tinkersHarvestLevel") is not None or entry.get("tinkersBroken"):
            hl = entry.get("tinkersHarvestLevel")
            lv = entry.get("tinkersToolLevel")
            tic_parts = []
            if hl is not None:
                tic_parts.append(f"HL={hl}")
            if lv is not None:
                tic_parts.append(f"Lv.{lv}")
            if entry.get("tinkersBroken"):
                tic_parts.append("BROKEN")
            markers.append(f"[TiC {' '.join(tic_parts)}]")
        durability = entry.get("durabilityPercent")
        if durability is not None:
            markers.append(f"{'GT tool' if entry['item'] == GT_METATOOL_ID else 'durability'} {durability:.1f}%")
        hotbar_text = f" hotbar[{hotbar}]" if hotbar else ""
        marker_text = (" " + " ".join(markers)) if markers else ""
        lines.append(
            f"  {entry['displayName']} [{entry['item']}:{entry['meta']}] x{entry['count']}"
            f" (slots {slots}{hotbar_text}){marker_text}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Skills engine
# ---------------------------------------------------------------------------


class Skills:
    """Deterministic compound skills built on the atomic bridge actions."""

    def __init__(
        self,
        client: Any,
        *,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
        drop_delay: float = 0.4,
        action_timeout: float | None = None,
        food_cooldown_path: Path | None = None,
        food_cooldown_seconds: float = 120.0,
    ) -> None:
        self.client = client
        self._sleep = sleep or asyncio.sleep  # type: ignore[name-defined]
        self.drop_delay = drop_delay
        self.action_timeout = action_timeout
        self.food_cooldown_path = Path(food_cooldown_path) if food_cooldown_path is not None else None
        self.food_cooldown_seconds = max(0.0, float(food_cooldown_seconds))
        self._food_cooldowns: dict[str, float] = {}

    # -- low level -------------------------------------------------------

    async def _state(
        self,
        *,
        radius: int | None = None,
        y_radius: int | None = None,
        max_blocks: int | None = None,
        only_wood: bool = False,
        block_filter: str | None = None,
        ore_quota: int | None = None,
    ) -> StateSnapshot:
        extra: dict[str, Any] = {}
        if y_radius is not None:
            extra["y_radius"] = int(y_radius)
        if only_wood:
            extra["only_wood"] = True
        if block_filter is not None:
            extra["block_filter"] = block_filter
        if ore_quota is not None:
            extra["ore_quota"] = int(ore_quota)
        if extra:
            try:
                return await self.client.get_state(
                    radius=radius, max_blocks=max_blocks, **extra
                )
            except TypeError:
                pass
        return await self.client.get_state(radius=radius, max_blocks=max_blocks)

    async def _act(
        self,
        action: ActionName,
        params: Mapping[str, Any] | None = None,
        *,
        preempt: bool = True,
    ) -> BridgeResponse:
        return await self.client.send_action(
            action, dict(params or {}), preempt=preempt, timeout=self.action_timeout
        )

    async def _stop(self) -> None:
        try:
            await self._act(ActionName.STOP_ALL, {}, preempt=False)
        except Exception:  # noqa: BLE001 - stop_all must never mask the real error
            return

    @staticmethod
    def _require_world(state: StateSnapshot) -> None:
        if not state.in_world:
            raise SkillError("[ABORT: NOT_IN_WORLD] no world is loaded")
        if state.player is None:
            raise SkillError("[ABORT: NOT_IN_WORLD] the client reported no player")

    async def _guard(
        self,
        state: StateSnapshot,
        baseline_health: float | None = None,
        *,
        guard_ctx: dict[str, Any] | None = None,
    ) -> str:
        self._require_world(state)
        player = state.player
        assert player is not None  # ``_require_world`` guarantees this
        if player.is_dead:
            await self._stop()
            raise EmergencyAbort("PLAYER_DEAD")

        effective_baseline = (
            float(guard_ctx.get("last_health", baseline_health))
            if (guard_ctx is not None and baseline_health is not None and int(guard_ctx.get("minor_scrapes", 0)) > 0)
            else baseline_health
        )
        delta = (effective_baseline - player.health) if effective_baseline is not None else 0.0
        if player.air is not None and player.air <= 30 and (
            player.air <= 0 or player.hurt_time > 0 or delta > 0.05
        ):
            await self._stop()
            raise EmergencyAbort("PLAYER_DROWNING")

        damaged = delta > 0.05
        hurt_tick = player.hurt_time > 0
        if not damaged and not hurt_tick:
            if guard_ctx is not None:
                guard_ctx["last_health"] = player.health
                guard_ctx["last_hurt_time"] = 0
            return "ok"

        if guard_ctx is not None and baseline_health is not None:
            minor_count = int(guard_ctx.get("minor_scrapes", 0))
            last_health = float(guard_ctx.get("last_health", baseline_health))
            last_hurt_time = int(guard_ctx.get("last_hurt_time", 0))
            # Decaying hurtTime tick right after a tolerated minor scrape with no extra HP drop.
            if (
                minor_count > 0
                and not damaged
                and hurt_tick
                and player.health >= last_health - 0.05
                and player.hurt_time <= last_hurt_time
            ):
                guard_ctx["last_hurt_time"] = player.hurt_time
                return "minor_decay"

            px = int(math.floor(player.pos[0]))
            py = feet_y(player)
            pz = int(math.floor(player.pos[2]))
            in_lava = is_hazard_block(self._block_at(state, (px, py, pz))) or is_hazard_block(
                self._block_at(state, (px, py - 1, pz))
            )
            hostile_near = any(h.dist is None or h.dist <= 12.0 for h in state.nearby_hostiles)
            air_ok = player.air is None or player.air > 60
            high_hp = player.health >= 14.0 and player.health > (player.max_health * 0.65)
            # Minor non-lethal scrape tolerance: single <= 1.5 HP tick with no nearby hostiles or hazards.
            if (
                minor_count == 0
                and 0.05 < delta <= 1.5
                and not hostile_near
                and not in_lava
                and air_ok
                and high_hp
            ):
                guard_ctx["minor_scrapes"] = minor_count + 1
                guard_ctx["last_health"] = player.health
                guard_ctx["last_hurt_time"] = player.hurt_time
                return "minor_scrape"

        await self._stop()
        raise EmergencyAbort("PLAYER_HURT")

    @staticmethod
    def _require_active(state: StateSnapshot) -> None:
        if state.paused:
            raise BridgePaused(state.pause_reason.value)

    # -- inventory helpers ----------------------------------------------

    @staticmethod
    def _find_item(
        state: StateSnapshot,
        query: str,
        *,
        predicate: Callable[[ItemInfo], bool] | None = None,
    ) -> ItemInfo | None:
        inventory = state.inventory
        if inventory is None:
            return None
        candidates = [
            item
            for item in inventory.slots
            if item_matches(item, query) and (predicate is None or predicate(item))
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item.slot if item.slot is not None else 10**6))
        return candidates[0]

    @staticmethod
    def _free_hotbar_slot(state: StateSnapshot) -> int:
        occupied = {
            item.slot
            for item in (state.inventory.slots if state.inventory else [])
            if item.slot is not None and item.slot < 9
        }
        for slot in range(9):
            if slot not in occupied:
                return slot
        return state.player.held_slot if state.player is not None else 0

    async def _equip_item(self, item: ItemInfo, state: StateSnapshot) -> int:
        """Select *item*, moving it to the hotbar through the inventory GUI."""

        player = state.player
        if player is None:
            raise SkillError("[ABORT: NOT_IN_WORLD] the client reported no player")
        if item.slot is not None and item.slot < 9:
            if item.slot != player.held_slot:
                await self._act(ActionName.SELECT_HOTBAR, {"slot": item.slot})
            return item.slot

        hotbar_slot = self._free_hotbar_slot(state)
        current_layout = layout_for_open_gui(state.open_gui)
        if state.gui_open and (current_layout is None or current_layout.kind != "inventory"):
            await self._act(ActionName.CLOSE_GUI, {})
            state = await self._state()
        if layout_for_open_gui(state.open_gui) is None:
            await self._act(ActionName.OPEN_INVENTORY, {})
            state = await self._state()
        if layout_for_open_gui(state.open_gui) is None:
            raise SkillError("[ABORT: INVENTORY_GUI] could not open the player inventory")

        source_slot = item.slot if item.slot is not None else 9
        container_slot = INVENTORY_LAYOUT.player_slot_to_container(source_slot)
        response = await self._act(
            ActionName.WINDOW_CLICK,
            {"slot": container_slot, "button": hotbar_slot, "mode": 2},
        )
        if not response.ok:
            await self._stop()
            raise SkillError(f"[ABORT: HOTBAR_SWAP] {self._error_text(response)}")
        await self._act(ActionName.CLOSE_GUI, {})
        await self._act(ActionName.SELECT_HOTBAR, {"slot": hotbar_slot})
        return hotbar_slot

    async def _avoid_mining_with_food(self, state: StateSnapshot) -> int | None:
        """If currently holding food or an inappropriate damageable tool, switch to a free hand / safe slot."""

        player = state.player
        if player is None:
            return None
        held = state.held_item
        if held is None:
            return None
        if not is_food_item(held) and not held.is_damageable:
            return None
        occupied = {
            item.slot
            for item in (state.inventory.slots if state.inventory else [])
            if item.slot is not None and item.slot < 9
        }
        for slot in range(9):
            if slot not in occupied:
                await self._act(ActionName.SELECT_HOTBAR, {"slot": slot})
                return slot
        for item in (state.inventory.slots if state.inventory else []):
            if item.slot is not None and item.slot < 9 and not is_food_item(item) and not item.is_damageable:
                await self._act(ActionName.SELECT_HOTBAR, {"slot": item.slot})
                return item.slot
        return None

    async def _ensure_tool_for_block(
        self,
        state: StateSnapshot,
        block: BlockInfo | None,
        *,
        allow_hand_fallback: bool = True,
    ) -> tuple[int | None, str | None]:
        """Auto-select the matching tool for *block*, never mining with food."""

        needed = required_tool_for_block(block)
        if needed is not None:
            tool = choose_best_tool(state, needed)
            if tool is not None:
                if tool.durability_remaining is not None and tool.durability_remaining <= 3:
                    pass  # low durability still usable once if nothing better exists; warning surfaced by caller
                slot = await self._equip_item(tool, state)
                return slot, needed
        if allow_hand_fallback:
            held = state.held_item
            if held is not None and (is_food_item(held) or (needed is not None and held.is_damageable)):
                slot = await self._avoid_mining_with_food(state)
                return slot, None
        return None, None

    async def equip(self, query: str) -> dict[str, Any]:
        """Equip the best tool class (``axe|pickaxe|shovel|sword|hand``) or inventory item."""

        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)

        q = (query or "").strip().lower()
        if q in ("hand", "empty", "none"):
            slot = self._free_hotbar_slot(state)
            await self._act(ActionName.SELECT_HOTBAR, {"slot": slot})
            return {"ok": True, "equipped": "hand", "hotbar": slot}

        if q in ("axe", "pickaxe", "shovel", "sword"):
            tool = choose_best_tool(state, q)
            if tool is None:
                raise SkillError(f"[ABORT: TOOL_NOT_FOUND] no unbroken {q} found in inventory")
            slot = await self._equip_item(tool, state)
            return {
                "ok": True,
                "equipped": tool.display_name,
                "item": tool.item,
                "meta": tool.meta,
                "toolKind": q,
                "hotbar": slot,
                "durabilityPercent": tool.durability_percent,
            }

        item = self._find_item(state, query)
        if item is None:
            raise SkillError(f"[ABORT: ITEM_NOT_FOUND] no inventory item matches {query!r}")
        slot = await self._equip_item(item, state)
        return {
            "ok": True,
            "equipped": item.display_name,
            "item": item.item,
            "meta": item.meta,
            "hotbar": slot,
        }

    async def scan(
        self,
        block_filter: str,
        *,
        radius: int = 24,
        max_blocks: int = 128,
        as_json: bool = False,
    ) -> str | dict[str, Any]:
        """Scan for specific blocks using server-side ``blockFilter`` (bypasses ore flooding)."""

        state = await self._state(
            radius=max(1, min(32, int(radius))),
            max_blocks=max(1, min(1024, int(max_blocks))),
            block_filter=block_filter,
        )
        self._require_world(state)
        blocks = sorted(
            state.nearby_blocks,
            key=lambda b: b.dist if b.dist is not None else 1e9,
        )
        payload = {
            "ok": True,
            "filter": block_filter,
            "radius": radius,
            "count": len(blocks),
            "truncated": state.nearby_blocks_truncated,
            "totalFound": state.nearby_blocks_total_found,
            "blocks": [
                {
                    "block": b.block,
                    "meta": b.meta,
                    "displayName": b.display_name,
                    "pos": list(b.pos),
                    "dist": b.dist,
                    "harvestTool": b.harvest_tool,
                    "harvestLevel": b.harvest_level,
                }
                for b in blocks
            ],
        }
        if as_json:
            return payload
        lines = [
            f"Scan filter={block_filter!r} radius={radius} found={len(blocks)}"
            + (f" (total={state.nearby_blocks_total_found})" if state.nearby_blocks_total_found is not None else "")
        ]
        for b in blocks[:24]:
            tool_txt = f" tool={b.harvest_tool}" if b.harvest_tool else ""
            lines.append(
                f"  - {b.display_name} [{b.block}:{b.meta}] @{_fmt_pos(b.pos)} d={_fmt(b.dist)}{tool_txt}"
            )
        if not blocks:
            lines.append("  (none found)")
        return "\n".join(lines)

    @staticmethod
    def _error_text(response: BridgeResponse) -> str:
        if response.error is not None:
            return f"{response.error.code.value}: {response.error.message}"
        return "bridge rejected the action"

    @staticmethod
    def _gui_item(state: StateSnapshot, slot_number: int) -> ItemInfo | None:
        gui = state.open_gui
        if gui is None or not gui.is_open:
            return None
        for slot in gui.container_slots:
            if slot.slot_number == slot_number:
                return slot.item
        return None

    @staticmethod
    def _first_empty_player_container_slot(state: StateSnapshot, layout: GuiLayout) -> int | None:
        occupied = {
            item.slot
            for item in (state.inventory.slots if state.inventory else [])
            if item.slot is not None
        }
        for player_slot in range(36):
            if player_slot not in occupied:
                return layout.player_slot_to_container(player_slot)
        return None

    # -- status ----------------------------------------------------------

    async def status(self, *, radius: int = 16, as_json: bool = False) -> str | dict[str, Any]:
        """Report the full state; works while the bridge is PAUSED."""

        state = await self._state(radius=radius, max_blocks=max(220, radius * radius * 2))
        data = build_status_data(state, radius)
        return data if as_json else render_status(data)

    # -- pause control & screenshot --------------------------------------

    async def resume(self) -> dict[str, Any]:
        return await self.client.set_paused(False)

    async def pause(self) -> dict[str, Any]:
        return await self.client.set_paused(True)

    async def screenshot(
        self,
        *,
        output_path: Path | str | None = None,
        max_dimension: int = 1280,
        as_json: bool = False,
    ) -> str | dict[str, Any]:
        """Capture a fresh OpenGL framebuffer frame to a unique PNG file (works while PAUSED & unfocused)."""

        explicit_target = output_path is not None
        if explicit_target:
            target = Path(output_path).expanduser().resolve()  # type: ignore[arg-type]
        else:
            stamp = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            target = (DEFAULT_SCREENSHOT_DIR / f"view_{stamp}_{int(time.monotonic_ns() % 10000):04d}.png").resolve()

        target.parent.mkdir(parents=True, exist_ok=True)
        response = await self._act(
            ActionName.SCREENSHOT,
            {"outputPath": str(target), "maxDimension": int(max_dimension)},
            preempt=False,
        )
        if not response.ok:
            raise SkillError(f"[ABORT: SCREENSHOT] {self._error_text(response)}")
        data = dict(response.data or {})
        data.setdefault("path", str(target))

        if not explicit_target:
            latest = DEFAULT_SCREENSHOT_PATH.resolve()
            latest.parent.mkdir(parents=True, exist_ok=True)
            data["latestPath"] = str(latest)
            if target.is_file():
                tmp_latest = latest.with_suffix(".tmp")
                shutil.copyfile(target, tmp_latest)
                tmp_latest.replace(latest)
            if DEFAULT_SCREENSHOT_DIR.is_dir():
                shots = sorted(
                    DEFAULT_SCREENSHOT_DIR.glob("view_*.png"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for stale in shots[20:]:
                    try:
                        stale.unlink()
                    except OSError:
                        pass

        result: dict[str, Any] = {"ok": True, **data}
        if as_json:
            return result
        gui_desc = result.get("guiClass") or ("open" if result.get("guiOpen") else "none")
        warn = (
            " [NOTE: pixel hash identical to previous frame]"
            if result.get("identicalToPrevious")
            else ""
        )
        seq = f" seq={result['frameSeq']}" if "frameSeq" in result else ""
        return (
            f"Screenshot saved: {result['path']}"
            f" ({result.get('width', '?')}x{result.get('height', '?')},"
            f" {result.get('bytes', '?')} bytes,{seq} inWorld={result.get('inWorld')}, gui={gui_desc}){warn}"
        )

    # -- navigation ------------------------------------------------------

    def _block_at(self, state: StateSnapshot, pos: Sequence[int]) -> BlockInfo | None:
        return state.find_block([int(pos[0]), int(pos[1]), int(pos[2])])

    def _cell_safe(self, state: StateSnapshot, x: int, y: int, z: int) -> bool:
        """``False`` when the cell is lava/fire or has a verified cliff drop within 3 blocks."""

        for depth in range(0, 4):
            block = self._block_at(state, (x, y - depth, z))
            if is_hazard_block(block):
                return False

        column = [
            block
            for block in state.nearby_blocks
            if block.pos[0] == x and block.pos[2] == z and y - 3 <= block.pos[1] <= y + 2
        ]
        if column:
            if any(
                not is_passable_block(block) and y - 3 <= block.pos[1] <= y - 1
                for block in column
            ):
                return True
            if self._is_water_cell(state, x, y, z):
                return True
            return False
        # Do not hallucinate cliffs when nearbyBlocks was truncated by ores/terrain.
        if state.nearby_blocks_truncated:
            return True
        neighbor_cols = {
            (block.pos[0], block.pos[2])
            for block in state.nearby_blocks
            if (block.pos[0], block.pos[2]) != (x, z)
            and abs(block.pos[0] - x) <= 1
            and abs(block.pos[2] - z) <= 1
            and y - 3 <= block.pos[1] <= y + 2
        }
        return len(neighbor_cols) < 3

    def _is_water_cell(self, state: StateSnapshot, x: int, feet: int, z: int) -> bool:
        for check_y in (feet, feet - 1):
            block = self._block_at(state, (x, check_y, z))
            if block is not None and "water" in block.block.lower():
                return True
        return False

    def _is_water_pos(self, state: StateSnapshot, x: int, y: int, z: int) -> bool:
        """``True`` when ``(x, y, z)`` is inside or immediately floating on water."""

        for check_y in (y - 1, y, y + 1):
            block = self._block_at(state, (x, check_y, z))
            if block is not None and "water" in block.block.lower():
                return True
        return False

    def _is_water_edge_pos(self, state: StateSnapshot, x: int, y: int, z: int) -> bool:
        """``True`` when ``(x, y, z)`` is in water OR directly adjacent to water at shore level."""

        if self._is_water_pos(state, x, y, z):
            return True
        for ox, oz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            for check_y in (y - 1, y):
                block = self._block_at(state, (x + ox, check_y, z + oz))
                if block is not None and "water" in block.block.lower():
                    return True
        return False

    def _is_deep_water_cell(self, state: StateSnapshot, x: int, feet: int, z: int) -> bool:
        b0 = self._block_at(state, (x, feet, z))
        b1 = self._block_at(state, (x, feet - 1, z))
        return (
            b0 is not None
            and "water" in b0.block.lower()
            and b1 is not None
            and "water" in b1.block.lower()
        )

    def _player_in_water(self, state: StateSnapshot, player: PlayerInfo) -> bool:
        if player.in_water:
            return True
        return self._is_water_cell(
            state,
            int(math.floor(player.pos[0])),
            feet_y(player),
            int(math.floor(player.pos[2])),
        )

    def _effective_swim_feet(self, state: StateSnapshot, player: PlayerInfo) -> int:
        """When submerged in water, return the water surface Y so 1-block shore banks stay climbable."""

        feet = feet_y(player)
        if not self._player_in_water(state, player):
            return feet
        px, pz = int(math.floor(player.pos[0])), int(math.floor(player.pos[2]))
        surface = feet
        for _ in range(3):
            above = self._block_at(state, (px, surface + 1, pz))
            if above is not None and "water" in above.block.lower():
                surface += 1
            else:
                break
        return surface

    def _nearest_dry_shore_cell(
        self,
        state: StateSnapshot,
        player: PlayerInfo,
        max_radius: int = 4,
    ) -> tuple[int, int] | None:
        """Find the nearest climbable dry land cell around a swimming player."""

        px, pz = int(math.floor(player.pos[0])), int(math.floor(player.pos[2]))
        eff_feet = self._effective_swim_feet(state, player)
        best: tuple[float, tuple[int, int]] | None = None
        for r in range(1, max_radius + 1):
            for ox in range(-r, r + 1):
                for oz in range(-r, r + 1):
                    if max(abs(ox), abs(oz)) != r:
                        continue
                    nx, nz = px + ox, pz + oz
                    if self._is_water_cell(state, nx, eff_feet, nz):
                        continue
                    kind = self._cell_step_kind(state, nx, eff_feet, nz)
                    if kind is None:
                        continue
                    dist = math.hypot((nx + 0.5) - player.pos[0], (nz + 0.5) - player.pos[2])
                    if best is None or dist < best[0]:
                        best = (dist, (nx, nz))
            if best is not None:
                return best[1]
        return None

    def _cell_step_kind(self, state: StateSnapshot, x: int, feet: int, z: int) -> str | None:
        """Return ``'walk'``, ``'jump'`` or ``None`` (impassable/unsafe) for cell ``(x, feet, z)``."""

        if not self._cell_safe(state, x, feet, z):
            return None
        ahead = self._block_at(state, (x, feet, z))
        above = self._block_at(state, (x, feet + 1, z))
        above2 = self._block_at(state, (x, feet + 2, z))
        blocking_ahead = is_blocking_block(ahead)
        blocking_above = is_blocking_block(above)
        clear_above = (not blocking_above) and (not is_blocking_block(above2))
        if blocking_ahead:
            return "jump" if clear_above else None
        if blocking_above:
            return None
        return "walk"

    def _transition_3d(
        self,
        state: StateSnapshot,
        cx: int,
        cy: int,
        cz: int,
        nx: int,
        nz: int,
    ) -> list[tuple[int, str]]:
        """Yield valid ``(ny, 'walk'|'jump')`` transitions with ±1 Y stepping."""

        transitions: list[tuple[int, str]] = []
        ahead = self._block_at(state, (nx, cy, nz))
        above = self._block_at(state, (nx, cy + 1, nz))
        above2 = self._block_at(state, (nx, cy + 2, nz))
        cur_headroom = self._block_at(state, (cx, cy + 2, cz))
        blocking_ahead = is_blocking_block(ahead)
        blocking_above = is_blocking_block(above)

        # 1) Level move (ny = cy): walk onto solid floor (or water) if neither feet nor head is blocked.
        if not blocking_ahead and not blocking_above and self._cell_safe(state, nx, cy, nz):
            floor_here = self._block_at(state, (nx, cy - 1, nz))
            below_here = self._block_at(state, (nx, cy - 2, nz))
            if (
                is_blocking_block(floor_here)
                or self._is_water_cell(state, nx, cy, nz)
                or (floor_here is None and below_here is None)
            ):
                transitions.append((cy, "walk"))

        # 2) Step up +1 (ny = cy + 1): solid ledge at cy, clear headroom at cy+1 and cy+2.
        if (
            blocking_ahead
            and not blocking_above
            and not is_blocking_block(above2)
            and not is_blocking_block(cur_headroom)
            and self._cell_safe(state, nx, cy + 1, nz)
        ):
            transitions.append((cy + 1, "jump"))

        # 3) Step down -1 (ny = cy - 1): open air at cy-1 and support at cy-2 (or water).
        if not blocking_ahead and not blocking_above:
            below1 = self._block_at(state, (nx, cy - 1, nz))
            if not is_blocking_block(below1) and self._cell_safe(state, nx, cy - 1, nz):
                floor_down = self._block_at(state, (nx, cy - 2, nz))
                if is_blocking_block(floor_down) or self._is_water_cell(state, nx, cy - 1, nz):
                    transitions.append((cy - 1, "walk"))

        return transitions

    def _plan_astar_step(
        self,
        state: StateSnapshot,
        player: PlayerInfo,
        target: Sequence[float],
    ) -> tuple[str, float] | None:
        """Bounded local 3D ``(x, y, z)`` A* detour around walls, ±1 steps, dense bases and water."""

        import heapq

        px, pz = player.pos[0], player.pos[2]
        start_in_water = self._player_in_water(state, player)
        start_y = self._effective_swim_feet(state, player)
        sx, sy, sz = int(math.floor(px)), start_y, int(math.floor(pz))
        tx = int(math.floor(float(target[0])))
        ty = int(math.floor(float(target[1])))
        tz = int(math.floor(float(target[2])))
        if (sx, sz) == (tx, tz) and abs(sy - ty) <= 1:
            return None

        bound = 8
        y_bound = 4
        directions = (
            (1, 0),
            (-1, 0),
            (0, 1),
            (0, -1),
            (1, 1),
            (1, -1),
            (-1, 1),
            (-1, -1),
        )
        start_node = (sx, sy, sz)
        g_score: dict[tuple[int, int, int], float] = {start_node: 0.0}
        came_from: dict[tuple[int, int, int], tuple[int, int, int]] = {}
        step_kinds: dict[tuple[int, int, int], str] = {}
        counter = 0
        open_heap: list[tuple[float, int, tuple[int, int, int]]] = [
            (math.sqrt((tx - sx) ** 2 + (ty - sy) ** 2 + (tz - sz) ** 2), counter, start_node)
        ]
        best_cell: tuple[int, int, int] | None = None
        start_goal_dist = math.sqrt(
            (float(target[0]) - px) ** 2
            + (float(target[1]) - (sy + 0.5)) ** 2
            + (float(target[2]) - pz) ** 2
        )
        best_goal_dist = start_goal_dist

        while open_heap:
            _f, _ord, current = heapq.heappop(open_heap)
            cx, cy, cz = current
            if (cx, cz) == (tx, tz) and abs(cy - ty) <= 1:
                best_cell = current
                break
            if current != start_node:
                dist_to_goal = math.sqrt(
                    (float(target[0]) - (cx + 0.5)) ** 2
                    + (float(target[1]) - (cy + 0.5)) ** 2
                    + (float(target[2]) - (cz + 0.5)) ** 2
                )
                if dist_to_goal + 0.45 < best_goal_dist:
                    best_goal_dist = dist_to_goal
                    best_cell = current

            base_cost = g_score[current]
            for ox, oz in directions:
                nx, nz = cx + ox, cz + oz
                if abs(nx - sx) > bound or abs(nz - sz) > bound:
                    continue
                for ny, kind in self._transition_3d(state, cx, cy, cz, nx, nz):
                    if abs(ny - sy) > y_bound:
                        continue
                    if ox != 0 and oz != 0:
                        # Strict corner clearance for chest/barrel/workbench clusters & diagonal walls.
                        check_y = max(cy, ny)
                        c1_blocked = is_blocking_block(
                            self._block_at(state, (cx + ox, check_y, cz))
                        ) or is_blocking_block(self._block_at(state, (cx + ox, check_y + 1, cz)))
                        c2_blocked = is_blocking_block(
                            self._block_at(state, (cx, check_y, cz + oz))
                        ) or is_blocking_block(self._block_at(state, (cx, check_y + 1, cz + oz)))
                        if (c1_blocked and c2_blocked) or not self._cell_safe(
                            state, cx + ox, check_y, cz
                        ) and not self._cell_safe(state, cx, check_y, cz + oz):
                            continue
                    move_cost = 1.4142 if (ox != 0 and oz != 0) else 1.0
                    if ny != cy:
                        move_cost += 0.35
                    cell_water = self._is_water_cell(state, nx, ny, nz)
                    if kind == "jump":
                        # Climbing out of water onto a dry bank should be cheap, not penalized.
                        move_cost += 0.5 if (start_in_water and not cell_water) else 1.8
                    if cell_water:
                        if self._is_deep_water_cell(state, nx, ny, nz):
                            move_cost += 40.0 if not start_in_water else 16.0
                        else:
                            move_cost += 24.0 if not start_in_water else 10.0
                    nxt = (nx, ny, nz)
                    tentative = base_cost + move_cost
                    if tentative + 1e-6 < g_score.get(nxt, float("inf")):
                        g_score[nxt] = tentative
                        came_from[nxt] = current
                        step_kinds[nxt] = kind
                        counter += 1
                        heuristic = math.sqrt((tx - nx) ** 2 + (ty - ny) ** 2 + (tz - nz) ** 2)
                        heapq.heappush(open_heap, (tentative + heuristic, counter, nxt))

        if best_cell is None or best_cell not in came_from:
            return None
        path: list[tuple[int, int, int]] = []
        cursor: tuple[int, int, int] | None = best_cell
        while cursor is not None and cursor != start_node:
            path.append(cursor)
            cursor = came_from.get(cursor)
        path.reverse()
        if not path:
            return None
        first_cell = path[0]
        kind = "jump" if step_kinds.get(first_cell) == "jump" else "step"
        steer_cell = (
            path[1]
            if len(path) >= 2 and kind == "step" and step_kinds.get(path[1]) == "walk"
            else first_cell
        )
        yaw = yaw_for_vector((steer_cell[0] + 0.5) - px, (steer_cell[2] + 0.5) - pz)
        return (kind, yaw)

    def _find_local_escape_yaw(
        self,
        state: StateSnapshot,
        player: PlayerInfo,
        target: Sequence[float],
        attempt: int,
    ) -> float | None:
        """Scan 8 compass cells in local snapshot for a non-blocking, safe escape heading."""

        px, pz = player.pos[0], player.pos[2]
        feet = self._effective_swim_feet(state, player)
        cx, cz = int(math.floor(px)), int(math.floor(pz))
        goal_yaw, _ = yaw_pitch_towards(player.pos, target)
        scored: list[tuple[float, float]] = []
        for ox, oz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            nx, nz = cx + ox, cz + oz
            kind = self._cell_step_kind(state, nx, feet, nz)
            if kind is None:
                continue
            cand_yaw = yaw_for_vector((nx + 0.5) - px, (nz + 0.5) - pz)
            ang_diff = abs(((cand_yaw - goal_yaw + 180.0) % 360.0) - 180.0)
            # Prefer non-backtracking side routes when stuck instead of re-walking straight into wall.
            penalty = 120.0 if ang_diff < 25.0 else (20.0 if kind == "jump" else 0.0)
            scored.append((penalty + ang_diff, cand_yaw))
        if not scored:
            return None
        scored.sort(key=lambda pair: pair[0])
        return scored[min(max(0, attempt - 1), len(scored) - 1)][1]

    def _plan_step(
        self,
        state: StateSnapshot,
        player: PlayerInfo,
        target: Sequence[float],
        *,
        force_jump: bool = False,
    ) -> tuple[str, float | None] | None:
        """Choose ``("step"|"jump", yaw_override)`` or ``None`` when unsafe."""

        px, _, pz = player.pos[0], player.pos[1], player.pos[2]
        feet = self._effective_swim_feet(state, player)
        dx = float(target[0]) - px
        dz = float(target[2]) - pz
        horizontal = math.hypot(dx, dz)
        if horizontal < 1e-6:
            return ("jump", None)
        ux, uz = dx / horizontal, dz / horizontal
        next_x = int(math.floor(px + ux))
        next_z = int(math.floor(pz + uz))

        if not self._cell_safe(state, next_x, feet, next_z):
            astar = self._plan_astar_step(state, player, target)
            if astar is not None:
                return astar
            for delta in (45.0, -45.0, 90.0, -90.0):
                angle = math.atan2(uz, ux) + math.radians(delta)
                cand_x = int(math.floor(px + math.cos(angle)))
                cand_z = int(math.floor(pz + math.sin(angle)))
                if self._cell_safe(state, cand_x, feet, cand_z):
                    return ("step", yaw_for_vector(math.cos(angle), math.sin(angle)))
            return None

        ahead = self._block_at(state, (next_x, feet, next_z))
        above = self._block_at(state, (next_x, feet + 1, next_z))
        above2 = self._block_at(state, (next_x, feet + 2, next_z))
        blocking_ahead = is_blocking_block(ahead)
        blocking_above = is_blocking_block(above)
        clear_above = (not blocking_above) and (not is_blocking_block(above2))
        if (blocking_ahead and not clear_above) or (not blocking_ahead and blocking_above):
            astar = self._plan_astar_step(state, player, target)
            if astar is not None:
                return astar
            for delta in (65.0, -65.0, 90.0, -90.0):
                angle = math.atan2(uz, ux) + math.radians(delta)
                cand_x = int(math.floor(px + math.cos(angle)))
                cand_z = int(math.floor(pz + math.sin(angle)))
                if self._cell_safe(state, cand_x, feet, cand_z) and self._cell_step_kind(
                    state, cand_x, feet, cand_z
                ) is not None:
                    return ("step", yaw_for_vector(math.cos(angle), math.sin(angle)))
            return None

        # Use 3D A* when target differs significantly in Y and hills/ledges intervene.
        ty = int(math.floor(float(target[1])))
        if abs(ty - feet) >= 2 and not self._is_water_cell(state, next_x, feet, next_z):
            astar = self._plan_astar_step(state, player, target)
            if astar is not None:
                return astar

        # Detour around ponds/lakes when dry land is available nearby.
        if self._is_water_cell(state, next_x, feet, next_z) and not self._is_water_cell(
            state,
            int(math.floor(float(target[0]))),
            feet,
            int(math.floor(float(target[2]))),
        ):
            astar = self._plan_astar_step(state, player, target)
            if astar is not None:
                return astar

        if blocking_ahead and clear_above:
            return ("jump", None)
        if force_jump:
            return ("jump", None)
        return ("step", None)

    @staticmethod
    def _stuck_diagnostic(state: StateSnapshot, player: PlayerInfo) -> str:
        px = int(math.floor(player.pos[0]))
        py = feet_y(player)
        pz = int(math.floor(player.pos[2]))
        nearby = [
            f"{b.block.split(':', 1)[-1]}@{_fmt_pos(b.pos)}"
            for b in state.nearby_blocks
            if abs(b.pos[0] - px) <= 1 and abs(b.pos[2] - pz) <= 1 and py <= b.pos[1] <= py + 1
        ]
        return ", ".join(nearby[:6]) if nearby else "no adjacent obstacles reported"

    def _blocking_foliage_ahead(
        self, state: StateSnapshot, player: PlayerInfo, target: Sequence[float]
    ) -> BlockInfo | None:
        feet = feet_y(player)
        dx = float(target[0]) - player.pos[0]
        dz = float(target[2]) - player.pos[2]
        horiz = math.hypot(dx, dz) or 1.0
        ux, uz = dx / horiz, dz / horiz
        candidates: list[BlockInfo] = []
        for b in state.nearby_blocks:
            if not is_foliage_block(b):
                continue
            if not (feet <= b.pos[1] <= feet + 1):
                continue
            bx = b.pos[0] + 0.5 - player.pos[0]
            bz = b.pos[2] + 0.5 - player.pos[2]
            dist_h = math.hypot(bx, bz)
            if dist_h <= 2.4 and (bx * ux + bz * uz) >= -0.2:
                candidates.append(b)
        if not candidates:
            return None
        candidates.sort(key=lambda b: b.dist if b.dist is not None else 999.0)
        return candidates[0]

    def _is_narrow_corridor(
        self,
        state: StateSnapshot,
        player: PlayerInfo,
        target: Sequence[float],
    ) -> bool:
        """``True`` when perpendicular sides are flanked by solid rock/walls (mine tunnels/stairs)."""

        dx = float(target[0]) - player.pos[0]
        dz = float(target[2]) - player.pos[2]
        horiz = math.hypot(dx, dz)
        if horiz < 1e-6:
            return False
        # Dominant corridor axis unit step & perpendicular offsets
        if abs(dx) >= abs(dz):
            perp_offsets = ((0, 1), (0, -1))
        else:
            perp_offsets = ((1, 0), (-1, 0))
        px = int(math.floor(player.pos[0]))
        py = feet_y(player)
        pz = int(math.floor(player.pos[2]))
        flanks_blocked = 0
        for ox, oz in perp_offsets:
            if any(
                is_blocking_block(self._block_at(state, (px + ox, py + dy, pz + oz)))
                for dy in (0, 1)
            ):
                flanks_blocked += 1
        return flanks_blocked >= 2

    def _corridor_axis_escape(
        self,
        state: StateSnapshot,
        player: PlayerInfo,
        target: Sequence[float],
    ) -> tuple[str, float] | None:
        """Prefer corridor-axis ±1 Y step-up / forward instead of bumping perpendicular walls."""

        dx = float(target[0]) - player.pos[0]
        dz = float(target[2]) - player.pos[2]
        if math.hypot(dx, dz) < 1e-6:
            return None
        ax = (1 if dx > 0 else -1) if abs(dx) >= abs(dz) else 0
        az = 0 if abs(dx) >= abs(dz) else (1 if dz > 0 else -1)
        px = int(math.floor(player.pos[0]))
        py = feet_y(player)
        pz = int(math.floor(player.pos[2]))
        nx, nz = px + ax, pz + az
        for ny, kind in self._transition_3d(state, px, py, pz, nx, nz):
            if ny >= py:
                yaw = yaw_for_vector((nx + 0.5) - player.pos[0], (nz + 0.5) - player.pos[2])
                return ("jump" if kind == "jump" else "step", yaw)
        # Try perpendicular staircase if corridor bends 90 degrees
        for ox, oz in ((az, ax), (-az, -ax)):
            for ny, kind in self._transition_3d(state, px, py, pz, px + ox, pz + oz):
                yaw = yaw_for_vector((px + ox + 0.5) - player.pos[0], (pz + oz + 0.5) - player.pos[2])
                return ("jump" if kind == "jump" else "step", yaw)
        return None

    async def goto(
        self,
        x: float,
        y: float,
        z: float,
        *,
        range_: float = 3.5,
        timeout: float = 35.0,
        auto_resume: bool = False,
        max_iterations: int = 200,
        sprint: bool | None = None,
        fly: bool | None = None,
    ) -> dict[str, Any]:
        """Closed-loop navigation to ``(x + 0.5, y + 0.5, z + 0.5)`` (ground 3D A* or 3D flight)."""

        state = await self._state(radius=5, y_radius=3, max_blocks=1024, ore_quota=24)
        self._require_world(state)
        if state.paused:
            if not auto_resume:
                raise BridgePaused(state.pause_reason.value)
            await self.client.set_paused(False)
            state = await self._state(radius=5, y_radius=3, max_blocks=1024, ore_quota=24)
            self._require_world(state)

        player = state.player
        assert player is not None
        baseline = player.health
        guard_ctx: dict[str, Any] = {"minor_scrapes": 0, "last_health": baseline}
        if fly is True or (fly is None and player.is_flying):
            return await self._goto_flying(
                state,
                x,
                y,
                z,
                range_=range_,
                timeout=timeout,
                max_iterations=max_iterations,
                sprint=sprint,
                baseline=baseline,
                guard_ctx=guard_ctx,
                force_enable=bool(fly is True),
            )
        target = (float(x) + 0.5, float(y) + 0.5, float(z) + 0.5)
        deadline = time.monotonic() + max(0.05, float(timeout))
        history: list[float] = []
        last_dist = distance3(player.pos, target)
        blocked = 0
        sidesteps = 0
        want_jump = False
        iterations = 0

        while time.monotonic() < deadline and iterations < max_iterations:
            iterations += 1
            await self._guard(state, baseline, guard_ctx=guard_ctx)
            player = state.player
            assert player is not None
            current_dist = distance3(player.pos, target)
            horizontal = horizontal_distance(player.pos, target)
            vertical = abs(player.pos[1] - target[1])
            if current_dist <= range_ or (
                range_ <= 2.0 and horizontal <= range_ and vertical <= 1.8
            ):
                result_payload: dict[str, Any] = {
                    "ok": True,
                    "iterations": iterations,
                    "distance": round(current_dist, 3),
                    "target": list(target),
                    "pos": [round(value, 3) for value in player.pos],
                }
                if guard_ctx["minor_scrapes"] > 0:
                    result_payload["minor_scrapes"] = guard_ctx["minor_scrapes"]
                return result_payload

            in_water = self._player_in_water(state, player)
            low_air = player.air is not None and player.air < 120
            horizontal = horizontal_distance(player.pos, target)
            if low_air and in_water:
                await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 12})
            elif horizontal < 1e-4:
                await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 6})
            else:
                yaw, pitch = yaw_pitch_towards(player.pos, target)
                await self._act(ActionName.LOOK_AT, {"yaw": round(yaw, 2), "pitch": round(pitch, 2)})
                step = self._plan_step(state, player, target, force_jump=want_jump)
                if step is None:
                    # Confirm hazards against a compact high-fidelity local terrain snapshot before aborting.
                    local_state = await self._state(radius=4, y_radius=3, max_blocks=768, ore_quota=24)
                    await self._guard(local_state, baseline, guard_ctx=guard_ctx)
                    if local_state.player is not None:
                        step = self._plan_step(local_state, local_state.player, target, force_jump=want_jump)
                if step is None:
                    await self._stop()
                    raise HazardAbort("HAZARD_DROP_OR_LAVA")
                kind, yaw_override = step
                if yaw_override is not None:
                    await self._act(ActionName.LOOK_AT, {"yaw": round(yaw_override, 2), "pitch": 0.0})
                in_water = self._player_in_water(state, player)
                if kind == "jump":
                    if in_water:
                        # Upgraded bridge supports simultaneous forward+jump & auto-swim.
                        await self._act(
                            ActionName.MOVE_STEP,
                            {"direction": "forward", "jump": True, "ticks": 10},
                        )
                    else:
                        await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 4})
                        await self._act(
                            ActionName.MOVE_STEP,
                            {"direction": "forward", "jump": True, "ticks": 8},
                        )
                else:
                    should_sprint = (
                        bool(sprint)
                        if sprint is not None
                        else (horizontal > 6.0 and player.food > 8 and not in_water and yaw_override is None)
                    )
                    move_params: dict[str, Any] = {"direction": "forward", "ticks": 8}
                    if in_water:
                        move_params["jump"] = True
                    elif should_sprint:
                        move_params["sprint"] = True
                    await self._act(ActionName.MOVE_STEP, move_params)

            new_state = await self._state(radius=5, y_radius=3, max_blocks=1024, ore_quota=24)
            await self._guard(new_state, baseline, guard_ctx=guard_ctx)
            new_player = new_state.player
            assert new_player is not None
            new_dist = distance3(new_player.pos, target)
            history.append(new_dist)
            if len(history) > 12:
                history.pop(0)

            reduction = last_dist - new_dist
            if reduction < 0.05:
                blocked += 1
            else:
                blocked = 0
                sidesteps = 0

            in_water_now = self._player_in_water(new_state, new_player)
            if blocked >= 2:
                local_state = await self._state(radius=4, y_radius=3, max_blocks=768, ore_quota=24)
                await self._guard(local_state, baseline, guard_ctx=guard_ctx)
                local_player = local_state.player or new_player
                in_water_now = self._player_in_water(local_state, local_player)

                if in_water_now and sidesteps < 3:
                    shore = self._nearest_dry_shore_cell(local_state, local_player)
                    if shore is not None:
                        sidesteps += 1
                        shore_yaw = yaw_for_vector(
                            (shore[0] + 0.5) - local_player.pos[0],
                            (shore[1] + 0.5) - local_player.pos[2],
                        )
                        await self._act(
                            ActionName.LOOK_AT, {"yaw": round(shore_yaw, 2), "pitch": 0.0}
                        )
                        await self._act(
                            ActionName.MOVE_STEP,
                            {"direction": "forward", "jump": True, "ticks": 12},
                        )
                        state = await self._state(radius=5, y_radius=3, max_blocks=1024, ore_quota=24)
                        await self._guard(state, baseline, guard_ctx=guard_ctx)
                        assert state.player is not None
                        last_dist = distance3(state.player.pos, target)
                        blocked = 0
                        continue

                foliage = self._blocking_foliage_ahead(local_state, local_player, target)
                if foliage is not None and sidesteps < 3:
                    sidesteps += 1
                    await self._avoid_mining_with_food(local_state)
                    await self._act(
                        ActionName.MINE_BLOCK,
                        {"pos": list(foliage.pos), "maxTicks": 60},
                    )
                    state = await self._state(radius=5, y_radius=3, max_blocks=1024, ore_quota=24)
                    await self._guard(state, baseline, guard_ctx=guard_ctx)
                    assert state.player is not None
                    last_dist = distance3(state.player.pos, target)
                    blocked = 0
                    continue

                sidesteps += 1
                if sidesteps > 4:
                    diag = self._stuck_diagnostic(local_state, local_player)
                    await self._stop()
                    raise StuckTimeout(f"STUCK_TIMEOUT ({diag})")
                narrow_corridor = self._is_narrow_corridor(local_state, local_player, target)
                if narrow_corridor:
                    corridor_step = self._corridor_axis_escape(local_state, local_player, target)
                    if corridor_step is not None:
                        c_kind, c_yaw = corridor_step
                        await self._act(
                            ActionName.MOVE_STEP, {"direction": "back", "ticks": 5}
                        )
                        await self._act(
                            ActionName.LOOK_AT, {"yaw": round(c_yaw, 2), "pitch": 0.0}
                        )
                        if c_kind == "jump":
                            await self._act(
                                ActionName.MOVE_STEP,
                                {"direction": "forward", "jump": True, "ticks": 10},
                            )
                        else:
                            await self._act(
                                ActionName.MOVE_STEP,
                                {"direction": "forward", "ticks": 10},
                            )
                        state = await self._state(radius=5, y_radius=3, max_blocks=1024, ore_quota=24)
                        await self._guard(state, baseline, guard_ctx=guard_ctx)
                        assert state.player is not None
                        last_dist = distance3(state.player.pos, target)
                        blocked = 0
                        continue
                if sidesteps == 3:
                    back_params: dict[str, Any] = {"direction": "back", "ticks": 6}
                    if in_water_now:
                        back_params["jump"] = True
                    await self._act(ActionName.MOVE_STEP, back_params)
                astar_unstuck = self._plan_astar_step(local_state, local_player, target)
                escape_yaw = (
                    astar_unstuck[1]
                    if astar_unstuck is not None
                    else self._find_local_escape_yaw(local_state, local_player, target, sidesteps)
                )
                if escape_yaw is None:
                    if narrow_corridor:
                        yaw, _ = yaw_pitch_towards(local_player.pos, target)
                        escape_yaw = yaw
                    else:
                        side = 1 if sidesteps % 2 else -1
                        yaw, _ = yaw_pitch_towards(local_player.pos, target)
                        escape_yaw = (yaw + 70.0 * side) % 360.0
                await self._act(
                    ActionName.LOOK_AT, {"yaw": round(escape_yaw, 2), "pitch": 0.0}
                )
                side_params: dict[str, Any] = {"direction": "forward", "ticks": 10}
                if in_water_now or (astar_unstuck is not None and astar_unstuck[0] == "jump"):
                    side_params["jump"] = True
                await self._act(ActionName.MOVE_STEP, side_params)
                state = await self._state(radius=5, y_radius=3, max_blocks=1024, ore_quota=24)
                await self._guard(state, baseline, guard_ctx=guard_ctx)
                assert state.player is not None
                last_dist = distance3(state.player.pos, target)
                blocked = 0
                continue

            want_jump = in_water_now and reduction < 0.15
            state = new_state
            last_dist = new_dist

        diag = self._stuck_diagnostic(state, state.player) if state.player else "timeout"
        await self._stop()
        raise StuckTimeout(f"STUCK_TIMEOUT ({diag})")

    async def _goto_flying(
        self,
        state: StateSnapshot,
        x: float,
        y: float,
        z: float,
        *,
        range_: float,
        timeout: float,
        max_iterations: int,
        sprint: bool | None,
        baseline: float,
        guard_ctx: dict[str, Any],
        force_enable: bool,
    ) -> dict[str, Any]:
        """Free 3D flight navigation (ignores ground fall-drop hazards; steers around solid walls & lava)."""

        player = state.player
        assert player is not None
        if not player.is_flying:
            if not player.allow_flying:
                raise SkillError(
                    "[ABORT: CANNOT_FLY] player.allowFlying is False (equip flight gear such as Infinity Armor / Angel Ring first)"
                )
            resp = await self._act(ActionName.SET_FLIGHT, {"flying": True})
            if not resp.ok:
                raise SkillError(f"[ABORT: SET_FLIGHT] {self._error_text(resp)}")
            state = await self._state(radius=5, y_radius=4, max_blocks=768, ore_quota=16)
            player = state.player
            assert player is not None

        target = (float(x) + 0.5, float(y) + EYE_HEIGHT, float(z) + 0.5)
        deadline = time.monotonic() + max(0.05, float(timeout))
        iterations = 0
        blocked = 0
        last_dist = distance3(player.pos, target)

        while time.monotonic() < deadline and iterations < max_iterations:
            iterations += 1
            await self._guard(state, baseline, guard_ctx=guard_ctx)
            player = state.player
            assert player is not None

            current_dist = distance3(player.pos, target)
            if current_dist <= range_:
                return {
                    "ok": True,
                    "mode": "flight",
                    "iterations": iterations,
                    "distance": round(current_dist, 3),
                    "target": [float(x) + 0.5, float(y) + 0.5, float(z) + 0.5],
                    "pos": [round(value, 3) for value in player.pos],
                    "isFlying": player.is_flying,
                }

            if not player.is_flying and player.allow_flying:
                await self._act(ActionName.SET_FLIGHT, {"flying": True})

            dx = target[0] - player.pos[0]
            dy = target[1] - player.pos[1]
            dz = target[2] - player.pos[2]
            horiz = math.hypot(dx, dz)

            px = int(math.floor(player.pos[0]))
            py = feet_y(player)
            pz = int(math.floor(player.pos[2]))

            ux = int(round(dx / horiz)) if horiz > 0.3 else 0
            uz = int(round(dz / horiz)) if horiz > 0.3 else 0
            ahead_feet = self._block_at(state, (px + ux, py, pz + uz))
            ahead_head = self._block_at(state, (px + ux, py + 1, pz + uz))
            lava_ahead = (ahead_feet is not None and is_lava_block(ahead_feet)) or (
                ahead_head is not None and is_lava_block(ahead_head)
            )
            solid_ahead = is_blocking_block(ahead_feet) or is_blocking_block(ahead_head)

            if lava_ahead or (solid_ahead and horiz > 0.7):
                await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 8})
            elif horiz <= 0.8 and abs(dy) > 0.5:
                vert_dir = "jump" if dy > 0 else "sneak"
                ticks = max(4, min(14, int(abs(dy) * 4)))
                await self._act(ActionName.MOVE_STEP, {"direction": vert_dir, "ticks": ticks})
            else:
                yaw, pitch = yaw_pitch_towards(player.pos, target)
                await self._act(ActionName.LOOK_AT, {"yaw": round(yaw, 2), "pitch": round(pitch, 2)})
                step_params: dict[str, Any] = {
                    "direction": "forward",
                    "ticks": max(6, min(16, int(max(horiz, abs(dy)) * 3))),
                }
                if sprint is not False and horiz > 4.0:
                    step_params["sprint"] = True
                if dy > 0.75:
                    step_params["jump"] = True
                elif dy < -0.75 and not player.on_ground:
                    step_params["sneak"] = True
                await self._act(ActionName.MOVE_STEP, step_params)

            state = await self._state(radius=5, y_radius=4, max_blocks=768, ore_quota=16)
            if state.player is None:
                break
            new_dist = distance3(state.player.pos, target)
            if last_dist - new_dist < 0.08:
                blocked += 1
                if blocked >= 3:
                    await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 10})
                    await self._act(ActionName.MOVE_STEP, {"direction": "right", "ticks": 8})
                    state = await self._state(radius=5, y_radius=4, max_blocks=768, ore_quota=16)
                if blocked >= 7:
                    await self._stop()
                    raise StuckTimeout(f"FLIGHT_STUCK ({self._stuck_diagnostic(state, state.player)})")
            else:
                blocked = 0
            last_dist = new_dist

        await self._stop()
        raise StuckTimeout(f"FLIGHT_TIMEOUT ({self._stuck_diagnostic(state, state.player)})")

    # -- simple direct helpers ------------------------------------------

    async def mine(
        self,
        x: int,
        y: int,
        z: int,
        *,
        max_ticks: int = 200,
        auto_tool: bool = True,
        pickup: bool = False,
    ) -> dict[str, Any]:
        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)
        target_block = self._block_at(state, (x, y, z))
        equipped_tool: str | None = None
        if auto_tool:
            _slot, equipped_tool = await self._ensure_tool_for_block(state, target_block)
        response = await self._act(
            ActionName.MINE_BLOCK, {"pos": [int(x), int(y), int(z)], "maxTicks": int(max_ticks)}
        )
        if not response.ok:
            raise SkillError(f"[ABORT: MINE_BLOCK] {self._error_text(response)}")
        collected: list[str] = []
        if pickup:
            after = await self._state(radius=8, max_blocks=220)
            collected = await self._collect_drops(after, max_radius=8.0, all_items=True)
        return {
            "ok": True,
            "action": "mine_block",
            "pos": [int(x), int(y), int(z)],
            "auto_tool": equipped_tool,
            "collected": collected,
        }

    async def pickup(
        self,
        *,
        radius: float = 12.0,
        item_filter: str | None = None,
        allow_water: bool = False,
    ) -> dict[str, Any]:
        """Actively scan nearby ``EntityItem`` drops and walk over to pick them up."""

        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)
        collected = await self._collect_drops(
            state,
            max_radius=max(1.0, float(radius)),
            all_items=True,
            item_filter=item_filter,
            allow_water=allow_water,
        )
        return {"ok": True, "collected": collected, "count": len(collected)}

    async def interact(
        self, x: int, y: int, z: int, *, sneak: bool = False, side: int | None = None
    ) -> dict[str, Any]:
        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)
        params: dict[str, Any] = {"pos": [int(x), int(y), int(z)]}
        if sneak:
            params["sneak"] = True
        if side is not None:
            params["side"] = int(side)
        response = await self._act(ActionName.INTERACT_BLOCK, params)
        if not response.ok:
            raise SkillError(f"[ABORT: INTERACT_BLOCK] {self._error_text(response)}")
        return {"ok": True, "action": "interact_block", "pos": [int(x), int(y), int(z)]}

    async def place(
        self,
        x: int,
        y: int,
        z: int,
        item_query: str,
        *,
        side: int = 1,
    ) -> dict[str, Any]:
        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)
        item = self._find_item(state, item_query)
        if item is None:
            raise SkillError(f"[ABORT: ITEM_NOT_FOUND] no inventory item matches {item_query!r}")
        await self._guard(state)
        hotbar_slot = await self._equip_item(item, state)
        state = await self._state(radius=8, max_blocks=220)
        await self._guard(state)
        if horizontal_distance(state.player.pos, [x, y, z]) > 3.5:  # type: ignore[union-attr]
            await self.goto(x, y, z, range_=3.0)
        response = await self._act(
            ActionName.INTERACT_BLOCK, {"pos": [int(x), int(y), int(z)], "side": int(side)}
        )
        if not response.ok:
            raise SkillError(f"[ABORT: PLACE] {self._error_text(response)}")
        return {
            "ok": True,
            "action": "place",
            "pos": [int(x), int(y), int(z)],
            "item": item.display_name,
            "hotbar": hotbar_slot,
        }

    # -- chop_tree, chest storage & gather_wood --------------------------

    @staticmethod
    def _count_matching_inventory(state: StateSnapshot, query: str) -> int:
        if state.inventory is None:
            return 0
        return sum(item.count for item in state.inventory.slots if item_matches(item, query))

    @staticmethod
    def _count_wood_in_inventory(state: StateSnapshot) -> int:
        if state.inventory is None:
            return 0
        return sum(item.count for item in state.inventory.slots if is_log_block_placeholder(item))

    @staticmethod
    def _free_inventory_slots(state: StateSnapshot) -> int:
        occupied = len(state.inventory.slots) if state.inventory else 0
        return max(0, 36 - occupied)

    @staticmethod
    def _find_tree(
        blocks: Sequence[BlockInfo],
        *,
        skipped_columns: set[tuple[int, int]] | None = None,
    ) -> BlockInfo | None:
        logs = [
            block
            for block in blocks
            if is_log_block(block)
            and (skipped_columns is None or (block.pos[0], block.pos[2]) not in skipped_columns)
        ]
        if not logs:
            return None
        logs.sort(key=lambda block: (block.dist if block.dist is not None else 1e9, block.pos[1]))
        anchor = logs[0]
        same_column = [
            block
            for block in logs
            if block.pos[0] == anchor.pos[0] and block.pos[2] == anchor.pos[2]
        ] or [anchor]
        # Always walk to the base of the trunk, never to a floating canopy log.
        same_column.sort(key=lambda block: block.pos[1])
        return same_column[0]

    @staticmethod
    def _tree_logs(
        blocks: Sequence[BlockInfo], trunk: BlockInfo
    ) -> list[BlockInfo]:
        tx, ty, tz = trunk.pos
        candidates = [
            block
            for block in blocks
            if is_log_block(block)
            and abs(block.pos[0] - tx) <= 2
            and abs(block.pos[2] - tz) <= 2
            and -1 <= block.pos[1] - ty <= 14
        ]
        candidates.sort(
            key=lambda block: (
                block.pos[1],
                block.dist if block.dist is not None else 1e9,
            )
        )
        return candidates

    def _blocking_leaf(self, state: StateSnapshot, target: BlockInfo) -> BlockInfo | None:
        player = state.player
        if player is None:
            return None
        start = player.pos
        goal = [target.pos[0] + 0.5, target.pos[1] + 0.5, target.pos[2] + 0.5]
        for block in state.nearby_blocks:
            if not is_leaf_block(block):
                continue
            point = [block.pos[0] + 0.5, block.pos[1] + 0.5, block.pos[2] + 0.5]
            if _point_segment_distance(point, start, goal) <= 0.9:
                return block
        return None

    @staticmethod
    def _find_axe(state: StateSnapshot) -> ItemInfo | None:
        return choose_best_tool(state, "axe")

    @staticmethod
    def _find_scaffold_item(state: StateSnapshot) -> ItemInfo | None:
        if state.inventory is None:
            return None
        for scaffold_id in SAFE_SCAFFOLD_IDS:
            for item in state.inventory.slots:
                if item.item.lower() == scaffold_id and item.count >= 1:
                    return item
        return None

    async def _teardown_scaffolds(self, scaffolds: list[list[int]]) -> None:
        """Remove any temporary pillar blocks placed during tall-tree felling, top to bottom."""

        for pos in reversed(scaffolds):
            try:
                state = await self._state(radius=8, max_blocks=220)
                if state.paused or not state.in_world or state.player is None:
                    break
                if state.player.is_dead or state.player.hurt_time > 0:
                    break
                block = self._block_at(state, pos)
                if block is not None:
                    await self._ensure_tool_for_block(state, block)
                await self._act(ActionName.MINE_BLOCK, {"pos": list(pos), "maxTicks": 120})
            except Exception:  # noqa: BLE001 - best-effort cleanup
                continue

    async def chop_tree(
        self,
        *,
        max_logs: int = 16,
        radius: int = 24,
        skipped_columns: set[tuple[int, int]] | None = None,
    ) -> dict[str, Any]:
        """Fell a whole tree (including overhead canopy via reversible scaffolding), then pick up drops."""

        state = await self._state(radius=radius, max_blocks=220)
        self._require_world(state)
        if state.paused:
            raise BridgePaused(state.pause_reason.value)
        player = state.player
        assert player is not None
        baseline = player.health
        await self._guard(state, baseline)
        wood_before = self._count_wood_in_inventory(state)

        trunk = self._find_tree(state.nearby_blocks, skipped_columns=skipped_columns)
        if trunk is None and radius >= 12:
            # 1.2.0: when nearby lakes/ores fill the default nearbyBlocks window,
            # perform a wood-filtered scan so distant tree trunks are never hidden.
            wood_scan = await self._state(radius=radius, max_blocks=512, only_wood=True)
            await self._guard(wood_scan, baseline)
            trunk = self._find_tree(wood_scan.nearby_blocks, skipped_columns=skipped_columns)
        if trunk is None:
            raise SkillError(f"[ABORT: NO_TREE] no wood/log block within {radius} blocks")

        axe = self._find_axe(state)
        equip_hotbar: int | None = None
        if axe is not None:
            equip_hotbar = await self._equip_item(axe, state)
            state = await self._state(radius=radius, max_blocks=220)
            await self._guard(state, baseline)
        else:
            await self._avoid_mining_with_food(state)

        await self.goto(trunk.pos[0], trunk.pos[1], trunk.pos[2], range_=3.5)

        logs_felled = 0
        mined: list[str] = []
        trunk_pos = list(trunk.pos)
        placed_scaffolds: list[list[int]] = []
        aborted_emergency = False
        attempts = 0
        max_attempts = max_logs * 3 + 12

        try:
            while logs_felled < max_logs and attempts < max_attempts:
                attempts += 1
                state = await self._state(radius=min(radius, 12), max_blocks=350)
                await self._guard(state, baseline)
                candidates = self._tree_logs(state.nearby_blocks, trunk)
                if not candidates:
                    wood_scan = await self._state(radius=min(radius, 12), max_blocks=350, only_wood=True)
                    await self._guard(wood_scan, baseline)
                    candidates = self._tree_logs(wood_scan.nearby_blocks, trunk)
                if not candidates:
                    break
                target = candidates[0]

                leaf = self._blocking_leaf(state, target)
                if leaf is not None:
                    # Terrain protection: never excavate ground dirt/grass/stone while clearing leaves.
                    if not is_protected_terrain(leaf) and list(leaf.pos) not in placed_scaffolds:
                        await self._act(
                            ActionName.MINE_BLOCK, {"pos": list(leaf.pos), "maxTicks": 80}
                        )
                        state = await self._state(radius=min(radius, 12), max_blocks=350)
                        await self._guard(state, baseline)
                        continue

                player = state.player
                assert player is not None
                if distance3(player.pos, [target.pos[0] + 0.5, target.pos[1] + 0.5, target.pos[2] + 0.5]) > 4.4:
                    if horizontal_distance(player.pos, target.pos) > 2.5:
                        await self.goto(trunk.pos[0], trunk.pos[1], trunk.pos[2], range_=2.2)
                        state = await self._state(radius=min(radius, 12), max_blocks=350)
                        await self._guard(state, baseline)
                        continue

                    # Still overhead after standing under the trunk: try safe temporary scaffolding (up to 4 blocks).
                    cur_feet = feet_y(player)
                    if target.pos[1] > cur_feet + 4 and len(placed_scaffolds) < 4:
                        scaffold = self._find_scaffold_item(state)
                        if scaffold is not None:
                            await self._equip_item(scaffold, state)
                            px = int(math.floor(player.pos[0]))
                            pz = int(math.floor(player.pos[2]))
                            await self._act(ActionName.LOOK_AT, {"yaw": round(player.yaw, 2), "pitch": 88.0})
                            await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 4})
                            place_resp = await self._act(
                                ActionName.INTERACT_BLOCK,
                                {"pos": [px, cur_feet - 1, pz], "side": 1},
                            )
                            if place_resp.ok:
                                placed_scaffolds.append([px, cur_feet, pz])
                                if axe is not None:
                                    state = await self._state(radius=min(radius, 12), max_blocks=350)
                                    await self._guard(state, baseline)
                                    re_axe = self._find_axe(state)
                                    if re_axe is not None:
                                        await self._equip_item(re_axe, state)
                                continue
                    await self.goto(target.pos[0], target.pos[1], target.pos[2], range_=2.2)
                    state = await self._state(radius=min(radius, 12), max_blocks=350)
                    await self._guard(state, baseline)
                    continue

                response = await self._act(
                    ActionName.MINE_BLOCK, {"pos": list(target.pos), "maxTicks": 200}
                )
                if (
                    not response.ok
                    and response.error_code is ErrorCode.OUT_OF_REACH
                ):
                    await self.goto(target.pos[0], target.pos[1], target.pos[2], range_=2.2)
                    response = await self._act(
                        ActionName.MINE_BLOCK, {"pos": list(target.pos), "maxTicks": 200}
                    )
                if not response.ok:
                    raise SkillError(f"[ABORT: MINE_BLOCK] {self._error_text(response)}")

                logs_felled += 1
                mined.append(f"{target.display_name or target.block}@{_fmt_pos(target.pos)}")
                state = await self._state(radius=min(radius, 12), max_blocks=350)
                await self._guard(state, baseline)
        except (EmergencyAbort, BridgePaused):
            aborted_emergency = True
            raise
        finally:
            if placed_scaffolds and not aborted_emergency:
                await self._teardown_scaffolds(placed_scaffolds)

        collected = await self._collect_drops(
            state,
            all_items=bool(placed_scaffolds),
        ) if state else []
        after_state = await self._state(radius=8, max_blocks=220)
        await self._guard(after_state, baseline)
        wood_after = self._count_wood_in_inventory(after_state)
        return {
            "ok": True,
            "logs_felled": logs_felled,
            "logs_gained": max(0, wood_after - wood_before),
            "inventory_wood": wood_after,
            "trunk": trunk_pos,
            "axe_hotbar": equip_hotbar,
            "scaffolds_used": len(placed_scaffolds),
            "collected": collected,
            "mined": mined,
        }

    async def _collect_drops(
        self,
        state: StateSnapshot,
        *,
        max_radius: float = 12.0,
        all_items: bool = False,
        item_filter: str | None = None,
        allow_water: bool = False,
        max_dy: float = 3.5,
        per_drop_timeout: float = 12.0,
        total_timeout: float = 30.0,
        max_drops: int = 12,
    ) -> list[str]:
        collected: list[str] = []
        if self.drop_delay:
            await self._sleep(self.drop_delay)
        state = await self._state(radius=8, max_blocks=220)
        player_feet = feet_y(state.player) if state.player is not None else None
        candidates = [
            drop
            for drop in state.nearby_drops
            if (drop.dist is None or drop.dist <= max_radius)
            and (
                player_feet is None
                or abs(float(drop.pos[1]) - (player_feet + 0.5)) <= max_dy
            )
            and (
                (item_filter is not None and drop.item is not None and item_matches(drop.item, item_filter))
                or (item_filter is None and (all_items or is_pickup_item(drop.item)))
            )
            and (
                allow_water
                or (
                    not self._is_water_pos(
                        state,
                        int(math.floor(drop.pos[0])),
                        int(math.floor(drop.pos[1])),
                        int(math.floor(drop.pos[2])),
                    )
                    and (
                        not is_low_value_drop(drop.item)
                        or not self._is_water_edge_pos(
                            state,
                            int(math.floor(drop.pos[0])),
                            int(math.floor(drop.pos[1])),
                            int(math.floor(drop.pos[2])),
                        )
                    )
                )
            )
        ]
        candidates.sort(key=lambda drop: drop.dist if drop.dist is not None else 1e9)
        overall_deadline = time.monotonic() + max(0.5, float(total_timeout))
        for drop in candidates[: max(1, int(max_drops))]:
            remaining = overall_deadline - time.monotonic()
            if remaining <= 0.25:
                break
            await self._guard(state)
            try:
                await self.goto(
                    int(math.floor(drop.pos[0])),
                    int(math.floor(drop.pos[1])),
                    int(math.floor(drop.pos[2])),
                    range_=1.2,
                    timeout=min(float(per_drop_timeout), remaining),
                    max_iterations=45,
                )
            except (HazardAbort, StuckTimeout):
                # Skip a single unreachable drop (e.g. deep water / walled ledge) without stalling.
                state = await self._state(radius=8, max_blocks=220)
                continue
            label = drop.label()
            collected.append(label)
            state = await self._state(radius=8, max_blocks=220)
        return collected

    # -- chest storage (deposit / withdraw) & bulk gather_wood -----------

    @staticmethod
    def _find_chest_block(state: StateSnapshot, max_dist: float | None = None) -> list[int] | None:
        chests = []
        for block in state.nearby_blocks:
            id_low = block.block.lower()
            if "ender_chest" in id_low:
                continue
            if "chest" in id_low or "ironchest" in id_low:
                if max_dist is not None and block.dist is not None and block.dist > max_dist:
                    continue
                chests.append(block)
        if not chests:
            return None
        chests.sort(key=lambda b: b.dist if b.dist is not None else 1e9)
        return list(chests[0].pos)

    @staticmethod
    def _split_storage_slots(open_gui: OpenGuiInfo) -> tuple[list[Any], list[Any]]:
        """Partition ``open_gui.container_slots`` into ``(storage_slots, player_slots)``, skipping phantom slots."""

        slots = list(open_gui.container_slots)
        if any(slot.is_player_inventory is not None for slot in slots):
            storage = [
                slot
                for slot in slots
                if slot.is_player_inventory is False and not bool(getattr(slot, "is_phantom", False))
            ]
            player = [slot for slot in slots if slot.is_player_inventory is True]
            return storage, player
        # Legacy fallback when isPlayerInventory is absent: last 36 slots belong to the player.
        ordered = sorted(slots, key=lambda s: s.slot_number)
        if len(ordered) <= 36:
            return [], ordered
        cutoff = len(ordered) - 36
        storage = [slot for slot in ordered[:cutoff] if not bool(getattr(slot, "is_phantom", False))]
        return storage, ordered[cutoff:]

    @staticmethod
    def _storage_has_space(storage_slots: Sequence[Any], stack: ItemInfo) -> bool:
        for slot in storage_slots:
            if slot.item is None:
                return True
            if (
                slot.item.item == stack.item
                and slot.item.meta == stack.meta
                and not stack.is_damageable
                and slot.item.count < 64
            ):
                return True
        return False

    async def _open_storage_at(self, chest_pos: Sequence[int], baseline: float) -> StateSnapshot:
        cx, cy, cz = int(chest_pos[0]), int(chest_pos[1]), int(chest_pos[2])
        state = await self._state(radius=12, max_blocks=260)
        await self._guard(state, baseline)
        if state.gui_open:
            await self._act(ActionName.CLOSE_GUI, {})
            state = await self._state(radius=12, max_blocks=260)
            await self._guard(state, baseline)

        assert state.player is not None
        if distance3(state.player.pos, [cx + 0.5, cy + 0.5, cz + 0.5]) > 3.8:
            await self.goto(cx, cy, cz, range_=3.5, timeout=45.0)
            state = await self._state(radius=12, max_blocks=260)
            await self._guard(state, baseline)

        response = await self._act(ActionName.INTERACT_BLOCK, {"pos": [cx, cy, cz]})
        if not response.ok:
            raise SkillError(f"[ABORT: OPEN_CHEST] {self._error_text(response)}")

        for _ in range(4):
            state = await self._state(radius=8, max_blocks=220)
            await self._guard(state, baseline)
            if state.gui_open and state.open_gui is not None:
                if is_tinkers_gui(state.open_gui):
                    await self._act(ActionName.CLOSE_GUI, {})
                    raise SkillError(
                        f"[ABORT: UNEXPECTED_GUI] opened Tinkers station GUI "
                        f"({tinkers_gui_kind(state.open_gui)}) instead of storage chest"
                    )
                storage_slots, _ = self._split_storage_slots(state.open_gui)
                if storage_slots:
                    return state
            if self.drop_delay:
                await self._sleep(min(0.15, self.drop_delay))
        raise SkillError(f"[ABORT: CHEST_GUI_NOT_OPEN] chest at {[cx, cy, cz]} did not open")

    async def deposit(
        self,
        item_query: str = "log",
        *,
        chest_pos: Sequence[int] | None = None,
        keep: int = 0,
        max_items: int | None = None,
    ) -> dict[str, Any]:
        """Deposit matching player inventory stacks into a chest via shift-click."""

        state = await self._state(radius=16, max_blocks=350)
        self._require_world(state)
        self._require_active(state)
        assert state.player is not None
        baseline = state.player.health
        await self._guard(state, baseline)

        keep = max(0, int(keep))
        before_count = self._count_matching_inventory(state, item_query)
        target_chest = (
            [int(chest_pos[0]), int(chest_pos[1]), int(chest_pos[2])]
            if chest_pos is not None
            else self._find_chest_block(state)
        )
        if target_chest is None and chest_pos is None:
            chest_scan = await self._state(
                radius=24, max_blocks=256, block_filter=STATION_FILTERS["chest"][0]
            )
            await self._guard(chest_scan, baseline)
            target_chest = self._find_chest_block(chest_scan)
        if target_chest is None:
            raise SkillError("[ABORT: NO_CHEST] no chest found nearby and --chest was not provided")
        if before_count <= keep:
            return {
                "ok": True,
                "moved": 0,
                "before": before_count,
                "after": before_count,
                "chest": target_chest,
            }

        state = await self._open_storage_at(target_chest, baseline)
        budget = before_count - keep
        if max_items is not None:
            budget = min(budget, max(0, int(max_items)))
        moved_estimate = 0
        chest_full = False
        try:
            for _ in range(36):
                if moved_estimate >= budget:
                    break
                assert state.open_gui is not None
                storage_slots, player_slots = self._split_storage_slots(state.open_gui)
                matching = [
                    slot
                    for slot in player_slots
                    if slot.item is not None and item_matches(slot.item, item_query)
                ]
                if not matching:
                    break
                # Prefer smaller stacks when budget is smaller than a full stack so keep is respected.
                matching.sort(key=lambda s: (s.item.count > (budget - moved_estimate), s.slot_number))
                chosen = matching[0]
                assert chosen.item is not None
                if not self._storage_has_space(storage_slots, chosen.item):
                    chest_full = True
                    break
                want = budget - moved_estimate
                if chosen.item.count > want:
                    empty_chest_slot = next(
                        (s.slot_number for s in storage_slots if s.item is None),
                        None,
                    )
                    if empty_chest_slot is None:
                        break
                    # Pick up stack, right-click exact `want` items into empty chest slot, return remainder.
                    clicks = [{"slot": chosen.slot_number, "button": 0, "mode": 0}]
                    clicks.extend(
                        {"slot": empty_chest_slot, "button": 1, "mode": 0}
                        for _ in range(want)
                    )
                    clicks.append({"slot": chosen.slot_number, "button": 0, "mode": 0})
                    batch_resp = await self._act(
                        ActionName.WINDOW_CLICK_BATCH,
                        {"clicks": clicks, "delayTicks": 1},
                    )
                    if not batch_resp.ok:
                        break
                    state = await self._state(radius=8, max_blocks=220)
                    await self._guard(state, baseline)
                    moved_estimate += want
                    break
                before_slot_count = chosen.item.count
                click_resp = await self._act(
                    ActionName.WINDOW_CLICK,
                    {"slot": chosen.slot_number, "button": 0, "mode": 1},
                )
                if not click_resp.ok:
                    break
                state = await self._state(radius=8, max_blocks=220)
                await self._guard(state, baseline)
                after_slot = self._gui_item(state, chosen.slot_number)
                rem = after_slot.count if after_slot is not None else 0
                delta = max(0, before_slot_count - rem)
                if delta == 0:
                    chest_full = True
                    break
                moved_estimate += delta
        finally:
            await self._act(ActionName.CLOSE_GUI, {})

        after_state = await self._state(radius=8, max_blocks=220)
        await self._guard(after_state, baseline)
        after_count = self._count_matching_inventory(after_state, item_query)
        moved = max(0, before_count - after_count)
        return {
            "ok": True,
            "moved": moved,
            "before": before_count,
            "after": after_count,
            "chest": target_chest,
            "chest_full": chest_full,
        }

    async def withdraw(
        self,
        item_query: str,
        *,
        count: int = 64,
        chest_pos: Sequence[int] | None = None,
    ) -> dict[str, Any]:
        """Withdraw matching stacks from a chest into the player inventory."""

        state = await self._state(radius=16, max_blocks=350)
        self._require_world(state)
        self._require_active(state)
        assert state.player is not None
        baseline = state.player.health
        await self._guard(state, baseline)

        target_chest = (
            [int(chest_pos[0]), int(chest_pos[1]), int(chest_pos[2])]
            if chest_pos is not None
            else self._find_chest_block(state)
        )
        if target_chest is None and chest_pos is None:
            chest_scan = await self._state(
                radius=24, max_blocks=256, block_filter=STATION_FILTERS["chest"][0]
            )
            await self._guard(chest_scan, baseline)
            target_chest = self._find_chest_block(chest_scan)
        if target_chest is None:
            raise SkillError("[ABORT: NO_CHEST] no chest found nearby and --chest was not provided")

        before_count = self._count_matching_inventory(state, item_query)
        wanted = max(1, int(count))
        state = await self._open_storage_at(target_chest, baseline)
        gained = 0
        try:
            for _ in range(54):
                if gained >= wanted:
                    break
                assert state.open_gui is not None
                storage_slots, player_slots = self._split_storage_slots(state.open_gui)
                matching = [
                    slot
                    for slot in storage_slots
                    if slot.item is not None and item_matches(slot.item, item_query)
                ]
                if not matching:
                    break
                chosen = matching[0]
                assert chosen.item is not None
                want_rem = wanted - gained
                if chosen.item.count > want_rem:
                    dest_player_slot = next(
                        (
                            s.slot_number
                            for s in player_slots
                            if s.item is None
                            or (
                                s.item.item == chosen.item.item
                                and s.item.meta == chosen.item.meta
                                and not chosen.item.is_damageable
                                and s.item.count + want_rem <= 64
                            )
                        ),
                        None,
                    )
                    if dest_player_slot is None:
                        break
                    clicks = [{"slot": chosen.slot_number, "button": 0, "mode": 0}]
                    clicks.extend(
                        {"slot": dest_player_slot, "button": 1, "mode": 0}
                        for _ in range(want_rem)
                    )
                    clicks.append({"slot": chosen.slot_number, "button": 0, "mode": 0})
                    batch_resp = await self._act(
                        ActionName.WINDOW_CLICK_BATCH,
                        {"clicks": clicks, "delayTicks": 1},
                    )
                    if not batch_resp.ok:
                        break
                    state = await self._state(radius=8, max_blocks=220)
                    await self._guard(state, baseline)
                    gained += want_rem
                    break
                before_slot = chosen.item.count
                click_resp = await self._act(
                    ActionName.WINDOW_CLICK,
                    {"slot": chosen.slot_number, "button": 0, "mode": 1},
                )
                if not click_resp.ok:
                    break
                state = await self._state(radius=8, max_blocks=220)
                await self._guard(state, baseline)
                after_slot = self._gui_item(state, chosen.slot_number)
                rem = after_slot.count if after_slot is not None else 0
                delta = max(0, before_slot - rem)
                if delta == 0:
                    break
                gained += delta
        finally:
            await self._act(ActionName.CLOSE_GUI, {})

        after_state = await self._state(radius=8, max_blocks=220)
        await self._guard(after_state, baseline)
        after_count = self._count_matching_inventory(after_state, item_query)
        return {
            "ok": True,
            "moved": max(0, after_count - before_count),
            "before": before_count,
            "after": after_count,
            "chest": target_chest,
        }

    @staticmethod
    def generate_spiral_waypoints(
        origin_x: int,
        origin_z: int,
        *,
        step_radius: int = 20,
        max_radius: int = 96,
    ) -> list[tuple[int, int]]:
        """Generate octagonal expanding ring waypoints around ``(origin_x, origin_z)``."""

        step = max(8, int(step_radius))
        limit = max(step, int(max_radius))
        unit_dirs = (
            (1.0, 0.0),
            (0.7071, 0.7071),
            (0.0, 1.0),
            (-0.7071, 0.7071),
            (-1.0, 0.0),
            (-0.7071, -0.7071),
            (0.0, -1.0),
            (0.7071, -0.7071),
        )
        waypoints: list[tuple[int, int]] = []
        seen: set[tuple[int, int]] = {(origin_x, origin_z)}
        ring = step
        while ring <= limit:
            for ux, uz in unit_dirs:
                wx = origin_x + int(round(ux * ring))
                wz = origin_z + int(round(uz * ring))
                if (wx, wz) not in seen:
                    seen.add((wx, wz))
                    waypoints.append((wx, wz))
            ring += step
        return waypoints

    async def gather_wood(
        self,
        *,
        target: int = 64,
        radius: int = 28,
        max_search_radius: int = 96,
        batch_size: int = 32,
        chest_pos: Sequence[int] | None = None,
        no_deposit: bool = False,
        deposit_at_end: bool = False,
        allow_night: bool = False,
    ) -> dict[str, Any]:
        """Bulk forestry skill (1.2.0): fell trees -> collect drops -> spiral search -> chest deposit.

        Continues until ``deposited_wood + max(0, current_inventory_wood - initial_wood) >= target``.
        """

        target = max(1, int(target))
        radius = max(6, min(32, int(radius)))
        batch_size = max(4, int(batch_size))

        state = await self._state(radius=16, max_blocks=350)
        self._require_world(state)
        self._require_active(state)
        assert state.player is not None
        baseline = state.player.health
        await self._guard(state, baseline)

        home_x = int(math.floor(state.player.pos[0]))
        home_y = feet_y(state.player)
        home_z = int(math.floor(state.player.pos[2]))
        home_pos = [home_x, home_y, home_z]
        initial_wood = self._count_wood_in_inventory(state)

        explicit_chest = chest_pos is not None
        active_chest: list[int] | None = None
        if not no_deposit:
            active_chest = (
                [int(chest_pos[0]), int(chest_pos[1]), int(chest_pos[2])]
                if explicit_chest
                else self._find_chest_block(state, max_dist=16.0)
            )
        if explicit_chest:
            deposit_at_end = True

        waypoints = self.generate_spiral_waypoints(
            home_x,
            home_z,
            step_radius=max(16, int(radius * 0.75)),
            max_radius=max(radius, int(max_search_radius)),
        )
        waypoint_index = 0
        waypoints_visited = 0
        skipped_columns: set[tuple[int, int]] = set()
        deposited_wood = 0
        trees_felled = 0
        deposit_trips = 0
        max_cycles = max(24, target * 2)

        for _ in range(max_cycles):
            state = await self._state(radius=12, max_blocks=260)
            await self._guard(state, baseline)
            assert state.player is not None

            inv_wood = self._count_wood_in_inventory(state)
            net_carried = max(0, inv_wood - initial_wood)
            total_gathered = deposited_wood + net_carried
            if total_gathered >= target:
                break

            # 1) Nightfall safety guard (GTNH pitch-black hardcore nights).
            if (
                not allow_night
                and state.player.world_time is not None
                and 12800 <= (state.player.world_time % 24000) < 23000
            ):
                if horizontal_distance(state.player.pos, home_pos) > 4.0:
                    try:
                        await self.goto(home_x, home_y, home_z, range_=3.5, timeout=45.0)
                    except (HazardAbort, StuckTimeout):
                        pass
                raise SkillError(
                    f"[ABORT: NIGHTFALL_SAFETY] dusk/night reached after gathering "
                    f"{total_gathered}/{target} wood; returned to base"
                )

            # 2) Hunger maintenance.
            if state.player.food <= 12 and self._safe_foods(state):
                await self.eat(target_food=18)
                state = await self._state(radius=12, max_blocks=260)
                await self._guard(state, baseline)
                assert state.player is not None

            # 3) Batch deposit when inventory is filling up or batch threshold reached.
            free_slots = self._free_inventory_slots(state)
            if active_chest is not None and net_carried > 0 and (
                net_carried >= batch_size or free_slots <= 4
            ):
                dep = await self.deposit("log", chest_pos=active_chest, keep=initial_wood)
                if dep["moved"] > 0:
                    deposited_wood += int(dep["moved"])
                    deposit_trips += 1
                    continue
                # Chest could not accept more wood — keep gathering into inventory.
                active_chest = None

            if active_chest is None and free_slots == 0:
                can_stack = any(
                    is_log_block_placeholder(item) and item.count < 64
                    for item in (state.inventory.slots if state.inventory else [])
                )
                if not can_stack:
                    raise SkillError(
                        f"[ABORT: INVENTORY_FULL] inventory is full at {total_gathered}/{target} wood"
                    )

            # 4) Scan for a reachable tree; if none nearby, spiral outward around home.
            wood_scan = await self._state(radius=radius, max_blocks=512, only_wood=True)
            await self._guard(wood_scan, baseline)
            trunk = self._find_tree(wood_scan.nearby_blocks, skipped_columns=skipped_columns)

            while trunk is None and waypoint_index < len(waypoints):
                wx, wz = waypoints[waypoint_index]
                waypoint_index += 1
                waypoints_visited += 1
                assert wood_scan.player is not None
                try:
                    await self.goto(wx, feet_y(wood_scan.player), wz, range_=4.5, timeout=28.0)
                except (HazardAbort, StuckTimeout):
                    wood_scan = await self._state(radius=radius, max_blocks=512, only_wood=True)
                    await self._guard(wood_scan, baseline)
                    trunk = self._find_tree(wood_scan.nearby_blocks, skipped_columns=skipped_columns)
                    continue
                wood_scan = await self._state(radius=radius, max_blocks=512, only_wood=True)
                await self._guard(wood_scan, baseline)
                trunk = self._find_tree(wood_scan.nearby_blocks, skipped_columns=skipped_columns)

            if trunk is None:
                raise SkillError(
                    f"[ABORT: NO_MORE_TREES] gathered {total_gathered}/{target} wood "
                    f"after exploring {waypoints_visited} spiral waypoints (max radius {max_search_radius})"
                )

            # 5) Chop the tree and collect its drops; skip unreachable trunks gracefully.
            remaining = max(1, target - total_gathered)
            column = (trunk.pos[0], trunk.pos[2])
            try:
                chop_result = await self.chop_tree(
                    max_logs=min(24, remaining + 4),
                    radius=radius,
                    skipped_columns=skipped_columns,
                )
                if chop_result["logs_felled"] > 0:
                    trees_felled += 1
                else:
                    skipped_columns.add(column)
            except (HazardAbort, StuckTimeout):
                skipped_columns.add(column)
            except SkillError as exc:
                if "NO_TREE" in str(exc) or "MINE_BLOCK" in str(exc):
                    skipped_columns.add(column)
                else:
                    raise

        # Final tally, optional end deposit, and return near base when we wandered far.
        state = await self._state(radius=12, max_blocks=260)
        await self._guard(state, baseline)
        assert state.player is not None

        if deposit_at_end and active_chest is not None:
            inv_wood = self._count_wood_in_inventory(state)
            if inv_wood > initial_wood:
                dep = await self.deposit("log", chest_pos=active_chest, keep=initial_wood)
                deposited_wood += int(dep["moved"])
                if dep["moved"] > 0:
                    deposit_trips += 1
                state = await self._state(radius=12, max_blocks=260)
                await self._guard(state, baseline)
        elif waypoints_visited > 0 and horizontal_distance(state.player.pos, home_pos) > 8.0:
            try:
                await self.goto(home_x, home_y, home_z, range_=4.0, timeout=45.0)
                state = await self._state(radius=12, max_blocks=260)
                await self._guard(state, baseline)
            except (HazardAbort, StuckTimeout):
                pass

        final_inv_wood = self._count_wood_in_inventory(state)
        total_gathered = deposited_wood + max(0, final_inv_wood - initial_wood)
        if total_gathered < target:
            raise SkillError(
                f"[ABORT: GATHER_INCOMPLETE] gathered {total_gathered}/{target} wood within cycle budget"
            )
        return {
            "ok": True,
            "target": target,
            "total_gathered": total_gathered,
            "inventory_wood": final_inv_wood,
            "deposited_wood": deposited_wood,
            "deposit_trips": deposit_trips,
            "trees_felled": trees_felled,
            "waypoints_visited": waypoints_visited,
            "chest": active_chest,
            "home": home_pos,
        }

    # -- eat -------------------------------------------------------------

    @staticmethod
    def _safe_foods(state: StateSnapshot) -> list[ItemInfo]:
        inventory = state.inventory
        if inventory is None:
            return []
        foods = [item for item in inventory.slots if is_safe_food(item)]
        foods.sort(key=lambda item: (item.slot if item.slot is not None else 10**6))
        return foods

    def _active_food_cooldowns(self, now: float | None = None) -> set[str]:
        cur = time.time() if now is None else now
        merged: dict[str, float] = dict(self._food_cooldowns)
        if self.food_cooldown_path is not None and self.food_cooldown_path.is_file():
            try:
                raw = json.loads(self.food_cooldown_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key, expiry in raw.items():
                        if isinstance(expiry, (int, float)):
                            merged[str(key)] = max(merged.get(str(key), 0.0), float(expiry))
            except (OSError, json.JSONDecodeError):
                pass
        active = {key: exp for key, exp in merged.items() if exp > cur}
        self._food_cooldowns = dict(active)
        return set(active)

    def _update_food_cooldown(self, key: str, *, cooldown: bool) -> None:
        now = time.time()
        self._active_food_cooldowns(now)
        if cooldown and self.food_cooldown_seconds > 0:
            self._food_cooldowns[key] = now + self.food_cooldown_seconds
        else:
            self._food_cooldowns.pop(key, None)
        if self.food_cooldown_path is not None:
            try:
                self.food_cooldown_path.parent.mkdir(parents=True, exist_ok=True)
                self.food_cooldown_path.write_text(
                    json.dumps(self._food_cooldowns, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError:
                pass

    async def eat(self, *, target_food: int = 18) -> dict[str, Any]:
        """Eat safe food or Spice of Life lunchbag until ``food >= target_food``."""

        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)
        player = state.player
        assert player is not None
        if player.food >= target_food:
            return {
                "ok": True,
                "eaten": [],
                "food": player.food,
                "target_food": target_food,
                "message": "already full enough",
            }

        exhausted: set[tuple[str, int]] = set()
        zero_gain_counts: dict[tuple[str, int], int] = {}
        eaten: list[dict[str, Any]] = []
        for _ in range(16):
            state = await self._state(radius=8, max_blocks=220)
            await self._guard(state)
            player = state.player
            assert player is not None
            if player.food >= target_food:
                break
            cooldowns = self._active_food_cooldowns()
            safe_list = [
                item
                for item in self._safe_foods(state)
                if (item.item, item.meta) not in exhausted
            ]
            # Prefer foods NOT on diminishing-returns cooldown while keeping slot order within each tier.
            safe_list.sort(
                key=lambda item: (
                    1 if f"{item.item}:{item.meta}" in cooldowns else 0,
                    item.slot if item.slot is not None else 10**6,
                )
            )
            if not safe_list:
                break
            choice = safe_list[0]
            hotbar_slot = await self._equip_item(choice, state)
            state = await self._state(radius=8, max_blocks=220)
            await self._guard(state)
            player = state.player
            assert player is not None
            before_food = player.food
            response = await self._act(ActionName.USE_ITEM, {"ticks": 38, "release": True})
            if not response.ok:
                raise SkillError(f"[ABORT: EAT] {self._error_text(response)}")
            state = await self._state(radius=8, max_blocks=220)
            await self._guard(state)
            after_food = state.player.food if state.player else before_food
            key_pair = (choice.item, choice.meta)
            key_str = f"{choice.item}:{choice.meta}"
            if after_food > before_food:
                self._update_food_cooldown(key_str, cooldown=False)
                zero_gain_counts.pop(key_pair, None)
                eaten.append(
                    {
                        "item": choice.display_name,
                        "meta": choice.meta,
                        "hotbar": hotbar_slot,
                        "food_before": before_food,
                        "food_after": after_food,
                    }
                )
            else:
                fails = zero_gain_counts.get(key_pair, 0) + 1
                zero_gain_counts[key_pair] = fails
                # Food containers (lunchbag/lunchbox) may cycle internal food on use, allow extra retry.
                max_tries = (
                    min(3, max(2, len(choice.lunchbag_contents)))
                    if is_food_container_item(choice)
                    else 1
                )
                if fails >= max_tries:
                    exhausted.add(key_pair)
                    self._update_food_cooldown(key_str, cooldown=True)

        state = await self._state(radius=8, max_blocks=220)
        final_food = state.player.food if state.player else 0
        if not eaten and final_food < target_food:
            raise SkillError("[ABORT: NO_SAFE_FOOD] no safe edible food was found")
        return {
            "ok": True,
            "eaten": eaten,
            "food": final_food,
            "target_food": target_food,
            "exhausted": [f"{item}:{meta}" for item, meta in sorted(exhausted)],
        }

    # -- craft -----------------------------------------------------------

    @staticmethod
    def _find_crafting_table(state: StateSnapshot) -> BlockInfo | None:
        tables = [
            block
            for block in state.nearby_blocks
            if "crafting_table" in block.block.lower()
            or "workbench" in block.display_name.lower()
        ]
        if not tables:
            return None
        tables.sort(key=lambda block: block.dist if block.dist is not None else 1e9)
        return tables[0]

    async def _clear_cursor(self, state: StateSnapshot, layout: GuiLayout | None = None) -> StateSnapshot:
        if state.cursor_item is None:
            return state
        if layout is None or not state.gui_open:
            if layout_for_open_gui(state.open_gui) is None:
                await self._act(ActionName.OPEN_INVENTORY, {})
                state = await self._state(radius=24, max_blocks=220)
            layout = layout_for_open_gui(state.open_gui) or INVENTORY_LAYOUT
        empty_slot = self._first_empty_player_container_slot(state, layout)
        if empty_slot is None:
            raise CraftError("inventory is full; cannot put the cursor item down")
        await self._act(
            ActionName.WINDOW_CLICK, {"slot": empty_slot, "button": 0, "mode": 0}
        )
        state = await self._state(radius=24, max_blocks=220)
        if state.cursor_item is not None:
            await self._act(ActionName.CLOSE_GUI, {})
            state = await self._state(radius=24, max_blocks=220)
        return state

    async def _ensure_layout(self, state: StateSnapshot, kind: str) -> StateSnapshot:
        layout = layout_for_open_gui(state.open_gui)
        if layout is not None and layout.kind == kind:
            return state
        if state.gui_open:
            # Close crafting tables / chests / unknown GUIs before opening the
            # container this recipe actually needs.
            await self._act(ActionName.CLOSE_GUI, {})
            state = await self._state(radius=24, max_blocks=220)

        if kind == "inventory":
            await self._act(ActionName.OPEN_INVENTORY, {})
            state = await self._state(radius=24, max_blocks=220)
            if (layout_for_open_gui(state.open_gui) or INVENTORY_LAYOUT).kind != "inventory":
                raise CraftError("could not open the player inventory")
            return state

        table = self._find_crafting_table(state)
        if table is None:
            state = await self._state(
                radius=24, max_blocks=300, block_filter=STATION_FILTERS["crafting_table"][0]
            )
            table = self._find_crafting_table(state)
        if table is None:
            raise CraftError("no crafting_table found within 24 blocks for a 3x3 recipe")
        await self.goto(table.pos[0], table.pos[1], table.pos[2], range_=3.5)
        response = await self._act(ActionName.INTERACT_BLOCK, {"pos": list(table.pos)})
        if not response.ok:
            raise CraftError(f"could not interact with the crafting table: {self._error_text(response)}")
        state = await self._state(radius=24, max_blocks=220)
        layout = layout_for_open_gui(state.open_gui)
        if layout is None or layout.kind != "table":
            raise CraftError(
                "the crafting table GUI did not open (guiClass="
                f"{state.open_gui.gui_class if state.open_gui else None})"
            )
        return state

    async def _place_ingredient(
        self,
        item: ItemInfo,
        source_container_slot: int,
        grid_slot: int,
    ) -> None:
        unstackable = (
            item.count <= 1
            or item.is_damageable
            or item.item.lower() == GT_METATOOL_ID
        )
        await self._act(
            ActionName.WINDOW_CLICK, {"slot": source_container_slot, "button": 0, "mode": 0}
        )
        if unstackable:
            response = await self._act(
                ActionName.WINDOW_CLICK, {"slot": grid_slot, "button": 0, "mode": 0}
            )
            if not response.ok:
                raise CraftError(f"could not place {item.display_name} into grid slot {grid_slot}")
            return
        response = await self._act(
            ActionName.WINDOW_CLICK, {"slot": grid_slot, "button": 1, "mode": 0}
        )
        if not response.ok:
            raise CraftError(f"could not place {item.display_name} into grid slot {grid_slot}")
        if item.count > 1:
            await self._act(
                ActionName.WINDOW_CLICK,
                {"slot": source_container_slot, "button": 0, "mode": 0},
            )

    def _resolve_consistent_queries(
        self,
        state: StateSnapshot,
        grid: Mapping[int, str],
    ) -> dict[int, str]:
        """Resolve repeated wood/material queries to a single ``(item, meta)`` variant."""

        counts_needed: dict[str, int] = {}
        for query in grid.values():
            norm = query.strip().lower()
            if norm in ("planks", "plank", "log", "logs", "wood", "wool", "any_wool", "slab"):
                counts_needed[norm] = counts_needed.get(norm, 0) + 1

        resolved_queries: dict[str, str] = {}
        if state.inventory is not None:
            for norm, needed in counts_needed.items():
                if needed < 2:
                    continue
                variant_totals: dict[tuple[str, int], int] = {}
                for slot_item in state.inventory.slots:
                    if item_matches(slot_item, norm):
                        key = (slot_item.item, slot_item.meta)
                        variant_totals[key] = variant_totals.get(key, 0) + slot_item.count
                for (item_id, meta), total in sorted(
                    variant_totals.items(), key=lambda pair: (-pair[1], pair[0][1])
                ):
                    if total >= needed:
                        resolved_queries[norm] = f"{item_id}:{meta}"
                        break

        return {
            slot: resolved_queries.get(query.strip().lower(), query)
            for slot, query in grid.items()
        }

    async def _place_grid(
        self,
        state: StateSnapshot,
        layout: GuiLayout,
        grid: Mapping[int, str],
    ) -> StateSnapshot:
        consistent = self._resolve_consistent_queries(state, grid)
        for grid_slot in sorted(consistent):
            query = consistent[grid_slot]
            item = self._find_item(state, query)
            if item is None:
                raise CraftError(
                    f"missing ingredient {query!r} for grid slot {grid_slot}"
                )
            source_slot = item.slot if item.slot is not None else 9
            container_slot = layout.player_slot_to_container(source_slot)
            await self._place_ingredient(item, container_slot, grid_slot)
            state = await self._state(radius=24, max_blocks=220)
            if state.cursor_item is not None:
                # Never leave an item dangling on the cursor between placements.
                empty_slot = self._first_empty_player_container_slot(state, layout)
                if empty_slot is not None:
                    await self._act(
                        ActionName.WINDOW_CLICK, {"slot": empty_slot, "button": 0, "mode": 0}
                    )
                    state = await self._state(radius=24, max_blocks=220)
        return state

    async def _clear_grid(self, state: StateSnapshot, layout: GuiLayout) -> StateSnapshot:
        for grid_slot in layout.grid:
            if self._gui_item(state, grid_slot) is None:
                continue
            await self._act(
                ActionName.WINDOW_CLICK, {"slot": grid_slot, "button": 0, "mode": 1}
            )
            state = await self._state(radius=24, max_blocks=220)
        return state

    async def _cleanup_crafting(self, state: StateSnapshot, layout: GuiLayout) -> None:
        state = await self._clear_grid(state, layout)
        if state.cursor_item is not None:
            empty_slot = self._first_empty_player_container_slot(state, layout)
            if empty_slot is not None:
                await self._act(
                    ActionName.WINDOW_CLICK, {"slot": empty_slot, "button": 0, "mode": 0}
                )
            state = await self._state(radius=24, max_blocks=220)
        await self._act(ActionName.CLOSE_GUI, {})

    async def _craft_once(self, recipe: Recipe) -> dict[str, Any]:
        state = await self._state(radius=24, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)

        state = await self._clear_cursor(state)

        attempted: list[dict[str, Any]] = []
        try:
            for grid, is_fallback in recipe.grid_variants():
                requires_table = recipe.station == "table" or max(grid) > 4
                if recipe.explicit_station:
                    wants_table = recipe.station == "table"
                    if requires_table and not wants_table:
                        if is_fallback:
                            continue
                        raise CraftError(
                            f"recipe {recipe.name!r} needs the 3x3 table but --station inventory was pinned"
                        )
                    requires_table = wants_table
                kind = "table" if requires_table else "inventory"

                state = await self._ensure_layout(state, kind)
                layout = layout_for_open_gui(state.open_gui)
                if layout is None:
                    raise CraftError("no crafting GUI is open")
                adapted = adapt_grid(grid, layout)
                attempted.append({"grid": adapted, "fallback": is_fallback, "station": kind})
                state = await self._place_grid(state, layout, adapted)
                output = self._gui_item(state, layout.output)
                if output is not None:
                    await self._act(
                        ActionName.WINDOW_CLICK,
                        {"slot": layout.output, "button": 0, "mode": 1},
                    )
                    state = await self._state(radius=24, max_blocks=220)
                    await self._cleanup_crafting(state, layout)
                    return {
                        "output": {
                            "item": output.item,
                            "meta": output.meta,
                            "count": output.count,
                            "displayName": output.display_name,
                        },
                        "grid": adapted,
                        "fallback": is_fallback,
                        "attempts": attempted,
                    }
                state = await self._clear_grid(state, layout)
        except SkillError:
            # Exception protection: never leave the player locked inside a GUI
            # with a cursor item or a half-filled crafting grid.
            await self._safe_close_gui()
            raise

        # Close whatever GUI is still open before failing.
        state = await self._state(radius=24, max_blocks=220)
        layout = layout_for_open_gui(state.open_gui)
        if layout is not None:
            await self._cleanup_crafting(state, layout)
        else:
            await self._act(ActionName.CLOSE_GUI, {})
        raise CraftError(
            f"recipe {recipe.name!r} produced no output; the grid was cleared "
            "(check the ingredients / GTNH recipe)"
        )

    async def _safe_close_gui(self) -> None:
        """Best effort cleanup after a failed crafting attempt."""

        try:
            state = await self._state(radius=24, max_blocks=220)
            layout = layout_for_open_gui(state.open_gui)
            if layout is not None:
                await self._cleanup_crafting(state, layout)
            elif state.gui_open:
                await self._act(ActionName.CLOSE_GUI, {})
        except Exception:  # noqa: BLE001 - cleanup must never mask the real error
            return

    async def craft(
        self,
        recipe_spec: str,
        *,
        count: int = 1,
        station: str = "auto",
    ) -> dict[str, Any]:
        """Craft ``count`` times using a built-in or explicit recipe."""

        count = max(1, int(count))
        recipe = parse_recipe_spec(recipe_spec, station_override=station)
        crafted: list[dict[str, Any]] = []
        for _ in range(count):
            crafted.append(await self._craft_once(recipe))
        return {
            "ok": True,
            "recipe": recipe.name,
            "station": recipe.station,
            "count": count,
            "crafted": crafted,
        }

    async def station(
        self,
        kind: str = "crafting_table",
        *,
        open_: bool = False,
        radius: int = 24,
    ) -> dict[str, Any]:
        """Dynamically locate the nearest workstation (multiplayer-resilient), optionally navigate & open."""

        norm = (kind or "crafting_table").strip().lower().replace("-", "_")
        aliases = {"table": "crafting_table", "workbench": "crafting_table", "tic": "tinkers"}
        norm = aliases.get(norm, norm)
        if norm not in STATION_FILTERS:
            raise SkillError(
                f"[ABORT: INVALID_STATION] unsupported station {kind!r}; expected one of: "
                + ", ".join(sorted(STATION_FILTERS))
            )
        block_filter, match_tokens = STATION_FILTERS[norm]
        scan_radius = max(4, min(32, int(radius)))
        state = await self._state(radius=scan_radius, max_blocks=256, block_filter=block_filter)
        self._require_world(state)
        matches = [
            b
            for b in state.nearby_blocks
            if any(
                tok in f"{b.block} {b.display_name}".lower()
                for tok in match_tokens
            )
            and not (norm == "chest" and "ender_chest" in b.block.lower())
        ]
        matches.sort(key=lambda b: b.dist if b.dist is not None else 1e9)
        if not matches:
            raise SkillError(f"[ABORT: STATION_NOT_FOUND] no {norm} found within {scan_radius} blocks")
        chosen = matches[0]
        gui_info: dict[str, Any] | None = None
        if open_:
            self._require_active(state)
            await self._guard(state)
            await self.goto(chosen.pos[0], chosen.pos[1], chosen.pos[2], range_=3.5)
            resp = await self._act(ActionName.INTERACT_BLOCK, {"pos": list(chosen.pos)})
            if not resp.ok:
                raise SkillError(f"[ABORT: OPEN_STATION] {self._error_text(resp)}")
            after = await self._state(radius=8, max_blocks=128)
            if after.open_gui is not None and after.open_gui.is_open:
                gui_info = {
                    "guiClass": after.open_gui.gui_class,
                    "stationKind": tinkers_gui_kind(after.open_gui)
                    or (after.open_gui.gui_meta or {}).get("stationKind"),
                    "isTinkersGui": is_tinkers_gui(after.open_gui),
                }
        return {
            "ok": True,
            "kind": norm,
            "block": chosen.block,
            "displayName": chosen.display_name,
            "pos": list(chosen.pos),
            "dist": chosen.dist,
            "opened": gui_info,
        }

    async def chat(self, message: str) -> dict[str, Any]:
        """Send a controlled chat line or slash command (e.g. ``/home``) via ``send_chat``."""

        state = await self._state(radius=4, max_blocks=32)
        self._require_world(state)
        self._require_active(state)
        response = await self._act(ActionName.SEND_CHAT, {"message": str(message)}, preempt=False)
        if not response.ok:
            raise SkillError(f"[ABORT: SEND_CHAT] {self._error_text(response)}")
        return {"ok": True, **(response.data or {})}

    async def recipe(
        self,
        query: str,
        *,
        mode: str = "crafting",
        handler: str | None = None,
        max_recipes: int = 8,
        as_json: bool = False,
    ) -> str | dict[str, Any]:
        """Query NEI / crafting recipes on the live client (read-only; works while PAUSED)."""

        data = await self.client.get_recipes(
            query,
            mode="usage" if str(mode).lower() == "usage" else "crafting",
            handler=handler,
            max_recipes=max(1, min(32, int(max_recipes))),
        )
        payload = {"ok": bool(data.get("available", True)), **data}
        if as_json:
            return payload

        recipes = payload.get("recipes") or []
        lines = [
            f"NEI Recipe Query: {payload.get('query')!r} (mode={payload.get('mode', mode)}, "
            f"source={payload.get('source', '?')}, count={len(recipes)})"
        ]
        if not recipes:
            lines.append("  (no matching recipes found; verify item id/displayName)")
            return "\n".join(lines)
        for idx, rec in enumerate(recipes, 1):
            outs = ", ".join(
                f"{o.get('displayName', o.get('item'))} [{o.get('item')}:{o.get('meta', 0)}] x{o.get('count', 1)}"
                for o in (rec.get("outputs") or [])
            ) or "?"
            lines.append(f"  [{idx}] {rec.get('handlerName', '?')} -> {outs}")
            if rec.get("gridSpec"):
                lines.append(f"      craft_grid: {rec['gridSpec']}")
            ings: list[str] = []
            for ing in rec.get("ingredients") or []:
                slot_prefix = f"#{ing['gridSlot']}:" if "gridSlot" in ing else ""
                alts = ing.get("alternatives") or []
                alt_txt = (
                    f" (+{len(alts) - 1} alts)"
                    if len(alts) > 1
                    else ""
                )
                ings.append(
                    f"{slot_prefix}{ing.get('displayName', ing.get('item'))} "
                    f"[{ing.get('item')}:{ing.get('meta', 0)} x{ing.get('count', 1)}]{alt_txt}"
                )
            lines.append("      ingredients: " + (", ".join(ings) if ings else "(none)"))
            others = rec.get("others") or []
            if others:
                oth_txt = ", ".join(
                    f"{o.get('displayName', o.get('item'))} [{o.get('item')}:{o.get('meta', 0)}]"
                    for o in others
                )
                lines.append(f"      catalysts/others: {oth_txt}")
        return "\n".join(lines)

    # -- v1.4.0 skills: intro, chat_log, wakeword, flight, travel, explore_interact, ae2, oc --

    async def intro(self, *, as_json: bool = False) -> str | dict[str, Any]:
        """Fetch built-in structured Intro documentation from the mod (read-only; works while PAUSED)."""

        data = await self.client.get_intro()
        payload = {"ok": True, **data}
        if as_json:
            return payload
        lines = [
            f"GTNH AI Bridge Intro (v{payload.get('version', '?')}) — {payload.get('architecture', '')}",
            f"Summary: {payload.get('summary', '')}",
            "Wakewords: " + (", ".join(payload.get("wakewords") or []) or "(none)"),
            "Prohibitions:",
        ]
        for rule in payload.get("prohibitions") or []:
            lines.append(f"  - {rule}")
        lines.append("Tips:")
        for tip in payload.get("tips") or []:
            lines.append(f"  - {tip}")
        return "\n".join(lines)

    async def chat_log(
        self,
        *,
        since_id: int | None = None,
        limit: int = 30,
        wakewords_only: bool = False,
        as_json: bool = False,
    ) -> str | dict[str, Any]:
        """Poll recent received client chat messages (read-only; works while PAUSED)."""

        data = await self.client.get_chat(
            since_id=since_id, limit=max(1, min(256, int(limit))), wakewords_only=bool(wakewords_only)
        )
        payload = {"ok": True, **data}
        if as_json:
            return payload
        msgs = payload.get("messages") or []
        words = payload.get("wakewords") or []
        lines = [
            f"Chat History (count={len(msgs)}, latestId={payload.get('latestId', 0)}, "
            f"wakewords={words})"
        ]
        if not msgs:
            lines.append("  (no messages)")
            return "\n".join(lines)
        for m in msgs:
            sender = m.get("sender") or m.get("type", "system")
            wake_list = m.get("matchedWakewords") or []
            wake_tag = f" [WAKE:{','.join(wake_list)}]" if wake_list else ""
            lines.append(f"  [#{m.get('id')}] <{sender}> {m.get('content', m.get('text', ''))}{wake_tag}")
        return "\n".join(lines)

    async def wakeword(self, op: str = "list", word: str | None = None) -> dict[str, Any]:
        """List, add, or remove configured client wakewords (works while PAUSED)."""

        norm_op = str(op).strip().lower()
        if norm_op == "list":
            data = await self.client.get_wakewords()
            return {"ok": True, "op": "list", **data}
        if norm_op not in ("add", "remove", "del", "rm"):
            raise SkillError(f"[ABORT: INVALID_OP] wakeword op must be list|add|remove, got {op!r}")
        if not word or not str(word).strip():
            raise SkillError(f"[ABORT: INVALID_WORD] wakeword '{norm_op}' requires a non-empty word")
        data = await self.client.manage_wakewords(norm_op, str(word).strip())
        return {"ok": True, **data}

    async def flight(self, mode: str = "status") -> dict[str, Any]:
        """Inspect or toggle player flight via ``set_flight`` (vanilla capabilities packet)."""

        state = await self._state(radius=4, max_blocks=32)
        self._require_world(state)
        player = state.player
        assert player is not None
        norm = str(mode).strip().lower()
        if norm == "status":
            return {
                "ok": True,
                "allowFlying": player.allow_flying,
                "isFlying": player.is_flying,
                "flySpeed": player.fly_speed,
                "onGround": player.on_ground,
            }
        self._require_active(state)
        if norm in ("on", "start", "takeoff", "enable", "true"):
            wanted = True
        elif norm in ("off", "stop", "land", "disable", "false"):
            wanted = False
        elif norm == "toggle":
            wanted = not player.is_flying
        else:
            raise SkillError(f"[ABORT: INVALID_MODE] flight mode must be status|on|off|toggle, got {mode!r}")
        if wanted and not player.allow_flying:
            raise SkillError(
                "[ABORT: CANNOT_FLY] player.allowFlying is False (equip flight gear such as Angel Ring / Infinity Armor)"
            )
        resp = await self._act(ActionName.SET_FLIGHT, {"flying": wanted})
        if not resp.ok:
            raise SkillError(f"[ABORT: SET_FLIGHT] {self._error_text(resp)}")
        return {"ok": True, **(resp.data or {})}

    @staticmethod
    def _find_travel_staff(state: StateSnapshot) -> ItemInfo | None:
        if state.inventory is None:
            return None
        for item in state.inventory.slots:
            if item.is_travel_staff or "travelstaff" in item.item.lower() or "staff of traveling" in item.display_name.lower():
                return item
        return None

    async def travel(
        self,
        *,
        mode: str = "auto",
        pos: Sequence[float] | None = None,
        yaw: float | None = None,
        pitch: float | None = None,
        min_energy: int = 1000,
        allow_swap: bool = True,
    ) -> dict[str, Any]:
        """Use EnderIO Staff of Traveling (``EnderIO:itemTravelStaff``) with RF energy pre-check.

        - ``blink``: sneak + right-click (``use_item(sneak=True)``) to blink in the aimed direction.
        - ``anchor``: stand + right-click (``use_item(sneak=False)``) to teleport to an aimed Travel Anchor.
        - ``auto``: uses ``anchor`` when aiming at a Travel Anchor block, otherwise ``blink``.
        """

        state = await self._state(radius=24, max_blocks=256, block_filter="travel")
        self._require_world(state)
        self._require_active(state)
        player = state.player
        assert player is not None

        staff = self._find_travel_staff(state)
        if staff is None:
            raise SkillError(
                "[ABORT: NO_TRAVEL_STAFF] EnderIO:itemTravelStaff not found in inventory"
            )
        if staff.energy_stored is not None and staff.energy_stored < int(min_energy):
            raise SkillError(
                f"[ABORT: LOW_ENERGY] Staff of Traveling has {staff.energy_stored} RF "
                f"(< required {min_energy} RF); recharge before using"
            )

        # Equip staff onto hotbar
        slot = staff.slot if staff.slot is not None else 0
        if slot >= 9:
            if not allow_swap:
                raise SkillError(f"[ABORT: NOT_IN_HOTBAR] Travel Staff is in slot {slot}")
            await self.equip(staff.item)
            state = await self._state(radius=24, max_blocks=256, block_filter="travel")
            staff = self._find_travel_staff(state) or staff
            slot = staff.slot if staff.slot is not None else 0
        if state.player is not None and state.player.held_slot != slot and 0 <= slot <= 8:
            await self._act(ActionName.SELECT_HOTBAR, {"slot": slot})

        norm_mode = str(mode).strip().lower()
        target_anchor: BlockInfo | None = None
        if pos is not None:
            tx, ty, tz = float(pos[0]), float(pos[1]), float(pos[2])
            await self._act(ActionName.LOOK_AT, {"pos": [tx + 0.5, ty + 0.5, tz + 0.5], "exact": True})
            for blk in state.nearby_blocks:
                if blk.pos == [int(math.floor(tx)), int(math.floor(ty)), int(math.floor(tz))]:
                    if "travelanchor" in blk.block.lower() or "travel" in blk.display_name.lower():
                        target_anchor = blk
                    break
        elif yaw is not None and pitch is not None:
            await self._act(ActionName.LOOK_AT, {"yaw": float(yaw), "pitch": float(pitch), "exact": True})
        elif norm_mode == "anchor":
            anchors = [
                blk
                for blk in state.nearby_blocks
                if ("travelanchor" in blk.block.lower() or "travel anchor" in blk.display_name.lower())
                and (blk.dist is None or blk.dist >= 2.5)
            ]
            if not anchors:
                raise SkillError("[ABORT: NO_TRAVEL_ANCHOR] no EnderIO Travel Anchor found within 24 blocks")
            anchors.sort(key=lambda b: b.dist if b.dist is not None else 1e9)
            target_anchor = anchors[0]
            await self._act(
                ActionName.LOOK_AT,
                {"pos": [target_anchor.pos[0] + 0.5, target_anchor.pos[1] + 0.5, target_anchor.pos[2] + 0.5], "exact": True},
            )

        pos_before = list(state.player.pos) if state.player else [0.0, 0.0, 0.0]
        energy_before = staff.energy_stored
        if norm_mode == "blink":
            use_sneak = True
            resolved_mode = "blink"
        elif norm_mode == "anchor":
            use_sneak = False
            resolved_mode = "anchor"
        else:
            crosshair_is_anchor = bool(
                state.crosshair
                and state.crosshair.block
                and "travelanchor" in state.crosshair.block.lower()
            )
            use_sneak = not (target_anchor is not None or crosshair_is_anchor)
            resolved_mode = "blink" if use_sneak else "anchor"

        resp = await self._act(ActionName.USE_ITEM, {"ticks": 2, "release": True, "sneak": use_sneak})
        if not resp.ok:
            raise SkillError(f"[ABORT: TRAVEL] {self._error_text(resp)}")
        if self.drop_delay:
            await self._sleep(min(0.25, self.drop_delay))
        after = await self._state(radius=8, max_blocks=64)
        pos_after = list(after.player.pos) if after.player else pos_before
        moved = round(distance3(pos_before, pos_after), 3)
        after_staff = self._find_travel_staff(after)
        return {
            "ok": True,
            "mode": resolved_mode,
            "sneak": use_sneak,
            "teleported": moved >= 1.2,
            "movedDistance": moved,
            "posBefore": [round(v, 3) for v in pos_before],
            "posAfter": [round(v, 3) for v in pos_after],
            "energyBefore": energy_before,
            "energyAfter": after_staff.energy_stored if after_staff else None,
            "targetAnchor": list(target_anchor.pos) if target_anchor else None,
        }

    async def explore_interact(
        self,
        x: int,
        y: int,
        z: int,
        *,
        try_left_click: bool = True,
        screenshot: bool = True,
        sneak: bool = False,
        close_after: bool = False,
    ) -> dict[str, Any]:
        """Human-like exploration loop for unknown blocks/devices:
        approach -> look around/aim -> right-click -> observe GUI/block/chat delta ->
        optional gentle 1-tick left-click probe -> optional screenshot confirmation.
        """

        state = await self._state(radius=12, max_blocks=300)
        self._require_world(state)
        self._require_active(state)
        player = state.player
        assert player is not None

        chat_since_id = 0
        try:
            chat_init = await self.client.get_chat(limit=1)
            chat_since_id = int(chat_init.get("latestId", 0))
        except Exception:  # noqa: BLE001 - optional on older mocks
            chat_since_id = 0

        target_center = (float(x) + 0.5, float(y) + 0.5, float(z) + 0.5)
        if distance3(player.pos, target_center) > 4.2:
            await self.goto(x, y, z, range_=3.6)
            state = await self._state(radius=8, max_blocks=256)

        # Look around briefly / aim straight at target center to inspect crosshair & metadata
        await self._act(ActionName.LOOK_AT, {"pos": list(target_center), "exact": True})
        before = await self._state(radius=8, max_blocks=256)
        blk_before = before.find_block([x, y, z])
        gui_before_open = bool(before.open_gui and before.open_gui.is_open)
        gui_before_cls = before.open_gui.gui_class if before.open_gui else None

        # Step 1: Right-click probe
        right_resp = await self._act(
            ActionName.INTERACT_BLOCK,
            {"pos": [int(x), int(y), int(z)], "sneak": bool(sneak)},
        )
        if self.drop_delay:
            await self._sleep(min(0.25, self.drop_delay))
        after_right = await self._state(radius=8, max_blocks=256)
        blk_after_right = after_right.find_block([x, y, z])
        gui_opened = bool(
            after_right.open_gui
            and after_right.open_gui.is_open
            and (not gui_before_open or after_right.open_gui.gui_class != gui_before_cls)
        )
        block_changed_right = (
            (blk_before.block if blk_before else None) != (blk_after_right.block if blk_after_right else None)
            or (blk_before.meta if blk_before else None) != (blk_after_right.meta if blk_after_right else None)
        )

        new_chat: list[dict[str, Any]] = []
        try:
            chat_after = await self.client.get_chat(since_id=chat_since_id, limit=10)
            new_chat = list(chat_after.get("messages") or [])
            chat_since_id = int(chat_after.get("latestId", chat_since_id))
        except Exception:  # noqa: BLE001
            pass

        # Step 2: Optional gentle 1-tick left-click probe if right-click produced no observable reaction
        left_probed = False
        left_delta: dict[str, Any] = {}
        final_state = after_right
        if (
            try_left_click
            and not gui_opened
            and not block_changed_right
            and not new_chat
            and blk_after_right is not None
        ):
            left_probed = True
            await self._avoid_mining_with_food(after_right)
            left_resp = await self._act(
                ActionName.MINE_BLOCK,
                {"pos": [int(x), int(y), int(z)], "maxTicks": 1},
            )
            final_state = await self._state(radius=8, max_blocks=256)
            blk_after_left = final_state.find_block([x, y, z])
            left_chat: list[dict[str, Any]] = []
            try:
                c2 = await self.client.get_chat(since_id=chat_since_id, limit=10)
                left_chat = list(c2.get("messages") or [])
                new_chat.extend(left_chat)
            except Exception:  # noqa: BLE001
                pass
            left_delta = {
                "ok": left_resp.ok,
                "blockChanged": (blk_after_right.block != (blk_after_left.block if blk_after_left else None))
                or (blk_after_right.meta != (blk_after_left.meta if blk_after_left else None)),
                "guiOpened": bool(final_state.open_gui and final_state.open_gui.is_open),
                "chatCount": len(left_chat),
            }

        # Step 3: Optional screenshot for visual confirmation
        shot_info: dict[str, Any] | None = None
        if screenshot or gui_opened or (blk_before is None):
            try:
                shot = await self.screenshot(as_json=True)
                if isinstance(shot, dict):
                    shot_info = {
                        "path": shot.get("path"),
                        "latestPath": shot.get("latestPath"),
                        "sha256": shot.get("sha256"),
                    }
            except Exception:  # noqa: BLE001 - screenshot failure shouldn't discard exploration data
                shot_info = None

        open_gui_summary: dict[str, Any] | None = None
        if final_state.open_gui and final_state.open_gui.is_open:
            open_gui_summary = {
                "guiClass": final_state.open_gui.gui_class,
                "screenClass": final_state.open_gui.screen_class,
                "windowId": final_state.open_gui.window_id,
                "slotCount": len(final_state.open_gui.container_slots),
                "guiMeta": final_state.open_gui.gui_meta,
            }
            if close_after:
                await self._act(ActionName.CLOSE_GUI, {})

        return {
            "ok": True,
            "target": [int(x), int(y), int(z)],
            "blockBefore": blk_before.model_dump(by_alias=True) if blk_before else None,
            "blockAfter": (
                final_state.find_block([x, y, z]).model_dump(by_alias=True)
                if final_state.find_block([x, y, z])
                else None
            ),
            "rightClick": {
                "ok": right_resp.ok,
                "guiOpened": gui_opened,
                "blockChanged": block_changed_right,
            },
            "leftClickProbed": left_probed,
            "leftClick": left_delta if left_probed else None,
            "openGui": open_gui_summary,
            "newChatMessages": new_chat,
            "screenshot": shot_info,
        }

    async def ae2(
        self,
        action: str = "status",
        *,
        query: str | None = None,
        screenshot: bool = False,
        as_json: bool = False,
    ) -> str | dict[str, Any]:
        """Inspect or search an open Applied Energistics 2 GUI (Terminal / Pattern / CraftConfirm / CraftingStatus)."""

        norm = str(action).strip().lower()
        state = await self._state(radius=6, max_blocks=64)
        self._require_world(state)

        if norm == "search":
            if not query:
                raise SkillError("[ABORT: INVALID_QUERY] ae2 search requires --query <text>")
            self._require_active(state)
            resp = await self._act(
                ActionName.OC_INPUT,
                {"text": str(query), "enter": False, "waitTicks": 4},
            )
            if not resp.ok:
                raise SkillError(f"[ABORT: AE2_SEARCH] {self._error_text(resp)}")
            state = await self._state(radius=6, max_blocks=64)

        open_gui = state.open_gui
        ae2_meta = open_gui.ae2 if open_gui else None
        shot_info: dict[str, Any] | None = None
        if screenshot:
            shot = await self.screenshot(as_json=True)
            if isinstance(shot, dict):
                shot_info = {"path": shot.get("path"), "latestPath": shot.get("latestPath")}

        payload: dict[str, Any] = {
            "ok": ae2_meta is not None,
            "guiOpen": bool(open_gui and open_gui.is_open),
            "guiClass": open_gui.gui_class if open_gui else None,
            "ae2": ae2_meta,
            "screenshot": shot_info,
        }
        if as_json:
            return payload
        if ae2_meta is None:
            return f"AE2 GUI not open (current guiClass={payload['guiClass']})"
        lines = [
            f"AE2 GUI: kind={ae2_meta.get('guiKind', '?')} search={ae2_meta.get('searchText', '')!r} "
            f"visible={ae2_meta.get('totalVisibleItems', '?')} storedTypes={ae2_meta.get('totalStoredTypes', '?')}"
        ]
        if ae2_meta.get("items"):
            lines.append("  Items:")
            for item in (ae2_meta["items"] or [])[:20]:
                craft_tag = " [CRAFTABLE]" if item.get("craftable") else ""
                lines.append(
                    f"    - {item.get('displayName', item.get('item', '?'))} x{item.get('count', 0)}{craft_tag}"
                )
        if ae2_meta.get("craftConfirm"):
            cc = ae2_meta["craftConfirm"]
            lines.append(
                f"  CraftConfirm: bytes={cc.get('bytesUsed', '?')}/{cc.get('cpuBytesAvail', '?')} "
                f"noCPU={cc.get('noCPU', False)} err={cc.get('errorMessage', '')}"
            )
        if ae2_meta.get("missing"):
            lines.append("  MISSING materials:")
            for item in ae2_meta["missing"]:
                lines.append(f"    ! {item.get('displayName', item.get('item', '?'))} x{item.get('count', 0)}")
        if ae2_meta.get("craftingEntries"):
            lines.append(f"  Crafting CPU (remainingOps={ae2_meta.get('remainingOperations', '?')}):")
            for row in (ae2_meta["craftingEntries"] or [])[:20]:
                lines.append(
                    f"    - {row.get('displayName', '?')}: stored={row.get('storedAmount', 0)} "
                    f"active={row.get('activeAmount', 0)} pending={row.get('pendingAmount', 0)}"
                )
        if shot_info and shot_info.get("path"):
            lines.append(f"  Screenshot: {shot_info['path']}")
        return "\n".join(lines)

    async def oc(
        self,
        action: str = "read",
        *,
        text: str | None = None,
        enter: bool = True,
        wait_ticks: int = 8,
        screenshot: bool = False,
        as_json: bool = False,
    ) -> str | dict[str, Any]:
        """Read an open OpenComputers Screen/Case or inject commands/text/Ctrl+C via ``oc_input``."""

        norm = str(action).strip().lower()
        state = await self._state(radius=6, max_blocks=64)
        self._require_world(state)

        oc_meta: dict[str, Any] | None = None
        input_result: dict[str, Any] | None = None
        if norm == "read":
            oc_meta = state.open_gui.oc if state.open_gui else None
        elif norm in ("run", "type", "ctrlc"):
            self._require_active(state)
            params: dict[str, Any] = {"waitTicks": max(0, min(100, int(wait_ticks)))}
            if norm == "ctrlc":
                params["ctrlC"] = True
                params["enter"] = False
            else:
                if not text:
                    raise SkillError(f"[ABORT: INVALID_OC_INPUT] oc {norm} requires text")
                params["text"] = str(text)
                params["enter"] = bool(enter) if norm == "run" else False
            resp = await self._act(ActionName.OC_INPUT, params)
            if not resp.ok:
                raise SkillError(f"[ABORT: OC_INPUT] {self._error_text(resp)}")
            input_result = resp.data or {}
            if isinstance(input_result.get("oc"), dict):
                oc_meta = input_result["oc"]
            else:
                state = await self._state(radius=6, max_blocks=64)
                oc_meta = state.open_gui.oc if state.open_gui else None
        else:
            raise SkillError(f"[ABORT: INVALID_OP] oc action must be read|run|type|ctrlc, got {action!r}")

        shot_info: dict[str, Any] | None = None
        if screenshot:
            shot = await self.screenshot(as_json=True)
            if isinstance(shot, dict):
                shot_info = {"path": shot.get("path"), "latestPath": shot.get("latestPath")}

        payload: dict[str, Any] = {
            "ok": oc_meta is not None or input_result is not None,
            "action": norm,
            "oc": oc_meta,
            "input": input_result,
            "screenshot": shot_info,
        }
        if as_json:
            return payload
        if oc_meta is None:
            return f"OpenComputers GUI not open (screenClass={state.open_gui.screen_class if state.open_gui else None})"
        lines = [
            f"OpenComputers GUI: kind={oc_meta.get('guiKind', '?')} "
            f"size={oc_meta.get('width', '?')}x{oc_meta.get('height', '?')} "
            f"hasKeyboard={oc_meta.get('hasKeyboard', '?')} power={oc_meta.get('powerState', '?')}"
        ]
        if oc_meta.get("computer"):
            lines.append(f"  Computer: {oc_meta['computer']}")
        if oc_meta.get("powerButton"):
            lines.append(f"  PowerButton: {oc_meta['powerButton']}")
        screen_lines = oc_meta.get("lines") or []
        if screen_lines:
            lines.append("--- OC Screen ---")
            lines.extend(str(ln) for ln in screen_lines)
            lines.append("-----------------")
        if shot_info and shot_info.get("path"):
            lines.append(f"Screenshot: {shot_info['path']}")
        return "\n".join(lines)

    # -- survival, generic resource gathering, combat, GUI, triggers ----

    async def gather_block(
        self,
        block_filter: str,
        *,
        target: int = 16,
        radius: int = 24,
        max_search_radius: int = 64,
        chest_pos: Sequence[int] | None = None,
        allow_night: bool = False,
    ) -> dict[str, Any]:
        """Gather target blocks (gravel/clay/sand/garden/ores) with auto-tool, pickup & spiral search."""

        target = max(1, int(target))
        radius = max(4, min(32, int(radius)))
        state = await self._state(radius=16, max_blocks=350)
        self._require_world(state)
        self._require_active(state)
        assert state.player is not None
        baseline = state.player.health
        await self._guard(state, baseline)

        home_x = int(math.floor(state.player.pos[0]))
        home_y = feet_y(state.player)
        home_z = int(math.floor(state.player.pos[2]))
        waypoints = self.generate_spiral_waypoints(
            home_x,
            home_z,
            step_radius=max(16, int(radius * 0.75)),
            max_radius=max(radius, int(max_search_radius)),
        )
        wp_idx = 0
        mined_count = 0
        skipped: set[tuple[int, int, int]] = set()
        drop_query = block_filter.split(",", 1)[0].strip()

        for _ in range(max(16, target * 3)):
            if mined_count >= target:
                break
            state = await self._state(radius=radius, max_blocks=256, block_filter=block_filter)
            await self._guard(state, baseline)
            assert state.player is not None
            if (
                not allow_night
                and state.player.world_time is not None
                and 12800 <= (state.player.world_time % 24000) < 23000
            ):
                raise SkillError(
                    f"[ABORT: NIGHTFALL_SAFETY] nightfall reached after mining {mined_count}/{target} {block_filter!r}"
                )
            if state.player.food <= 12 and self._safe_foods(state):
                await self.eat(target_food=18)
                state = await self._state(radius=radius, max_blocks=256, block_filter=block_filter)
                await self._guard(state, baseline)

            def _block_priority(b: BlockInfo) -> tuple[int, float]:
                above = self._block_at(state, (b.pos[0], b.pos[1] + 1, b.pos[2]))
                underwater = 1 if (above is not None and "water" in above.block.lower()) else 0
                return (underwater, b.dist if b.dist is not None else 1e9)

            candidates = [
                b for b in state.nearby_blocks if (b.pos[0], b.pos[1], b.pos[2]) not in skipped
            ]
            candidates.sort(key=_block_priority)
            while not candidates and wp_idx < len(waypoints):
                wx, wz = waypoints[wp_idx]
                wp_idx += 1
                try:
                    await self.goto(wx, home_y, wz, range_=4.5, timeout=28.0)
                except (HazardAbort, StuckTimeout):
                    pass
                state = await self._state(radius=radius, max_blocks=256, block_filter=block_filter)
                await self._guard(state, baseline)
                candidates = [
                    b for b in state.nearby_blocks if (b.pos[0], b.pos[1], b.pos[2]) not in skipped
                ]
                candidates.sort(key=_block_priority)

            if not candidates:
                break
            chosen = candidates[0]
            key = (chosen.pos[0], chosen.pos[1], chosen.pos[2])
            shore_resource = any(tok in drop_query.lower() for tok in ("clay", "sand", "gravel"))
            try:
                await self.goto(chosen.pos[0], chosen.pos[1], chosen.pos[2], range_=3.5)
                await self.mine(chosen.pos[0], chosen.pos[1], chosen.pos[2], auto_tool=True, pickup=False)
                mined_count += 1
                await self._collect_drops(
                    state,
                    max_radius=8.0,
                    all_items=True,
                    item_filter=drop_query,
                    allow_water=shore_resource,
                )
            except (HazardAbort, StuckTimeout, SkillError):
                skipped.add(key)

        if chest_pos is not None:
            await self.deposit(drop_query, chest_pos=chest_pos, keep=0)
        return {
            "ok": True,
            "filter": block_filter,
            "target": target,
            "mined": mined_count,
            "waypoints_visited": wp_idx,
        }

    async def retreat(
        self,
        *,
        home: Sequence[int] | None = None,
        eat_food: bool = True,
        target_food: int = 18,
    ) -> dict[str, Any]:
        """Retreat away from hostiles or back to *home* with sprint, then optionally eat."""

        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        player = state.player
        assert player is not None

        moved_to: list[int] | None = None
        if home is not None:
            hx, hy, hz = int(home[0]), int(home[1]), int(home[2])
            moved_to = [hx, hy, hz]
            try:
                await self.goto(hx, hy, hz, range_=3.5, timeout=30.0, sprint=True)
            except (HazardAbort, StuckTimeout):
                pass
        else:
            hostiles = sorted(
                state.nearby_hostiles,
                key=lambda h: h.dist if h.dist is not None else 1e9,
            )
            if hostiles:
                h = hostiles[0]
                dx = player.pos[0] - h.pos[0]
                dz = player.pos[2] - h.pos[2]
                norm = math.hypot(dx, dz) or 1.0
                dest_x = int(math.floor(player.pos[0] + (dx / norm) * 14.0))
                dest_z = int(math.floor(player.pos[2] + (dz / norm) * 14.0))
                moved_to = [dest_x, feet_y(player), dest_z]
                try:
                    await self.goto(dest_x, feet_y(player), dest_z, range_=3.5, timeout=20.0, sprint=True)
                except (HazardAbort, StuckTimeout):
                    pass

        ate: dict[str, Any] | None = None
        state = await self._state(radius=8, max_blocks=220)
        if eat_food and state.player and state.player.food <= 16 and self._safe_foods(state):
            try:
                ate = await self.eat(target_food=target_food)
            except SkillError:
                ate = None
        return {
            "ok": True,
            "retreated_to": moved_to,
            "ate": ate,
            "health": state.player.health if state.player else None,
            "food": state.player.food if state.player else None,
        }

    async def attack(
        self,
        *,
        entity_id: int | None = None,
        max_range: float = 4.5,
        equip_weapon: bool = True,
    ) -> dict[str, Any]:
        """Equip best sword/axe and attack a nearby entity."""

        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)

        weapon: ItemInfo | None = None
        if equip_weapon:
            weapon = choose_best_tool(state, "sword") or choose_best_tool(state, "axe")
            if weapon is not None:
                await self._equip_item(weapon, state)
        params: dict[str, Any] = {"maxRange": float(max_range)}
        if entity_id is not None:
            params["entityId"] = int(entity_id)
        response = await self._act(ActionName.ATTACK_ENTITY, params)
        if not response.ok:
            raise SkillError(f"[ABORT: ATTACK_ENTITY] {self._error_text(response)}")
        return {"ok": True, "weapon": weapon.display_name if weapon else "hand", **(response.data or {})}

    async def gui_click(
        self,
        *,
        x: float | None = None,
        y: float | None = None,
        normalized: bool = False,
        button: int = 0,
        key_code: int | None = None,
        key_char: str | None = None,
    ) -> dict[str, Any]:
        """Dispatch a generic mouse click or key press inside any open GUI."""

        state = await self._state(radius=4, max_blocks=64)
        self._require_active(state)
        params: dict[str, Any] = {"button": int(button), "normalized": bool(normalized)}
        if x is not None:
            params["x"] = float(x)
        if y is not None:
            params["y"] = float(y)
        if key_code is not None:
            params["keyCode"] = int(key_code)
        if key_char is not None:
            params["keyChar"] = str(key_char)
        response = await self._act(ActionName.GUI_CLICK, params)
        if not response.ok:
            raise SkillError(f"[ABORT: GUI_CLICK] {self._error_text(response)}")
        return {"ok": True, **(response.data or {})}

    async def triggers(self, *, ack: bool = False) -> dict[str, Any]:
        """Fetch (and optionally clear) pending in-game ``/ai`` triggers."""

        data = await self.client.get_triggers(ack=ack)
        return {"ok": True, **data}

    async def watch(
        self,
        *,
        interval: float = 1.0,
        timeout: float = 60.0,
        ack: bool = True,
    ) -> dict[str, Any]:
        """Wait until an in-game ``/ai <instruction>`` trigger arrives or *timeout* elapses."""

        deadline = time.monotonic() + max(0.2, float(timeout))
        step_sleep = max(0.1, float(interval))
        while time.monotonic() < deadline:
            data = await self.client.get_triggers(ack=False)
            items = data.get("triggers") or []
            if items:
                if ack:
                    await self.client.ack_triggers(up_to_id=items[-1].get("id"))
                return {"ok": True, "triggered": True, "count": len(items), "triggers": items}
            await self._sleep(step_sleep)
        return {"ok": True, "triggered": False, "count": 0, "triggers": []}

    async def run_macro_steps(self, steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """Execute a sequence of stored macro CLI steps (e.g. ``{"command": "eat", "args": {...}}``)."""

        results: list[dict[str, Any]] = []
        for idx, step in enumerate(steps):
            cmd = str(step.get("command", "")).strip()
            params = dict(step.get("args") or {})
            if cmd == "goto":
                res = await self.goto(params["x"], params["y"], params["z"], range_=float(params.get("range", 3.5)))
            elif cmd == "chop_tree":
                res = await self.chop_tree(max_logs=int(params.get("max_logs", 16)), radius=int(params.get("radius", 24)))
            elif cmd == "craft":
                res = await self.craft(str(params["spec"]), count=int(params.get("count", 1)), station=str(params.get("station", "auto")))
            elif cmd == "eat":
                res = await self.eat(target_food=int(params.get("target_food", 18)))
            elif cmd == "equip":
                res = await self.equip(str(params["query"]))
            elif cmd == "pickup":
                res = await self.pickup(radius=float(params.get("radius", 12.0)))
            elif cmd == "deposit":
                res = await self.deposit(str(params.get("item_query", "log")), keep=int(params.get("keep", 0)))
            elif cmd == "withdraw":
                res = await self.withdraw(str(params["item_query"]), count=int(params.get("count", 64)))
            elif cmd == "mine":
                res = await self.mine(int(params["x"]), int(params["y"]), int(params["z"]), pickup=bool(params.get("pickup", False)))
            elif cmd == "interact":
                res = await self.interact(int(params["x"]), int(params["y"]), int(params["z"]), sneak=bool(params.get("sneak", False)))
            elif cmd == "screenshot":
                res = await self.screenshot(as_json=True)  # type: ignore[assignment]
            else:
                raise SkillError(f"[ABORT: MACRO_STEP] step #{idx} uses unsupported command {cmd!r}")
            results.append({"step": idx, "command": cmd, "result": res})
        return {"ok": True, "steps_executed": len(results), "results": results}

    async def summarize(
        self,
        *,
        milestone: str | None = None,
        note: str | None = None,
        next_step: str | None = None,
        memory_path: Path | None = None,
    ) -> dict[str, Any]:
        """Collect current world/base/inventory snapshot and append/update rolling memory."""

        state = await self._state(radius=16, max_blocks=512)
        data = build_status_data(state, 16)
        target_path = Path(memory_path) if memory_path is not None else DEFAULT_MEMORY_PATH
        updated_text = update_memory_markdown(
            target_path.read_text(encoding="utf-8") if target_path.is_file() else "",
            data,
            milestone=milestone,
            note=note,
            next_step=next_step,
        )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(updated_text, encoding="utf-8")
        return {
            "ok": True,
            "memoryPath": str(target_path),
            "player": data.get("player"),
            "interactiveCount": len(data["blocks"]["interactive"]),
            "inventoryStacks": len(data.get("inventory") or []),
        }


def load_macros(path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = Path(path) if path is not None else DEFAULT_MACROS_PATH
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_macro_entry(
    name: str,
    steps: list[dict[str, Any]],
    *,
    description: str = "",
    path: Path | None = None,
) -> Path:
    key = name.strip()
    if not key:
        raise SkillError("[ABORT: INVALID_MACRO] macro name must not be empty")
    target = Path(path) if path is not None else DEFAULT_MACROS_PATH
    registry = load_macros(target)
    registry[key] = {
        "description": description.strip(),
        "updatedAt": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "steps": steps,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def delete_macro_entry(name: str, *, path: Path | None = None) -> bool:
    target = Path(path) if path is not None else DEFAULT_MACROS_PATH
    registry = load_macros(target)
    if name not in registry:
        return False
    del registry[name]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def update_memory_markdown(
    existing_text: str,
    status_data: Mapping[str, Any],
    *,
    milestone: str | None = None,
    note: str | None = None,
    next_step: str | None = None,
) -> str:
    """Merge live coordinates, tools and session summary into *AGENT_MEMORY.md*."""

    now_str = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    player = status_data.get("player") or {}
    feet = player.get("feet")
    pos_str = _fmt_pos(feet) if feet else "unknown"
    dim_str = str(player.get("dimension", "?"))
    hp_str = f"{_fmt(player.get('health'))}/{_fmt(player.get('maxHealth'))}"
    food_str = str(player.get("food", "?"))

    interactive = status_data.get("blocks", {}).get("interactive") or []
    inv = status_data.get("inventory") or []
    inv_summary = ", ".join(
        f"{entry['displayName']} x{entry['count']}" for entry in inv[:10]
    ) or "(empty)"
    base_lines = [
        f"| {entry['displayName']} (`{entry['block']}`) | {dim_str} | `{list(entry['pos'])}` | d={_fmt(entry.get('dist'))} |"
        for entry in interactive[:8]
    ]

    summary_block = "\n".join(
        [
            "## 自动汇总快照 (Latest Auto Summary)",
            f"- **更新时间**: `{now_str}`",
            f"- **位置与状态**: 维度 `{dim_str}` 坐标 `{pos_str}` | HP `{hp_str}` | Food `{food_str}`",
            f"- **背包摘要**: {inv_summary}",
            *([f"- **阶段里程碑**: {milestone}"] if milestone else []),
            *([f"- **经验/备忘**: {note}"] if note else []),
            *([f"- **下一步**: {next_step}"] if next_step else []),
            "",
            "### 周边交互方块",
            "| 设施 | 维度 | 坐标 `[x, y, z]` | 距离 |",
            "| :--- | :---: | :---: | :---: |",
            *(base_lines or ["| (暂无) | - | - | - |"]),
            "",
        ]
    )

    marker = "## 自动汇总快照 (Latest Auto Summary)"
    if existing_text.strip():
        idx = existing_text.find(marker)
        head = existing_text[:idx].rstrip() if idx >= 0 else existing_text.rstrip()
        return head + "\n\n" + summary_block
    return "# GTNH 自主游玩滚动记忆 (`AGENT_MEMORY.md`)\n\n" + summary_block


def render_help_text(topic: str | None = None) -> str:
    """Offline self-documentation rendered by ``python skills_cli.py help``."""

    all_help = """GTNH AI Bridge CLI (`skills_cli.py`) — 纯本地操控工具集 (127.0.0.1:17710)

定位说明:
  本工具专注在"状态感知、精准移动、工具匹配、方块/实体/容器/GUI 交互与截图"的可靠控制底座。
  任务书进度与自主策略请使用独立模块 `quest_cli.py`（control vs strategy 分离）。

常用命令速览:
  intro [--json]                              拉取 Mod 内置结构化自说明文档 (GET /intro，新接入 Agent 必看)
  status [--radius 16] [--json]               查看玩家位置、血量/饥饿、飞行能力、手持/副手/能量、周边方块与触发队列
  help [topic]                                离线显示本操控说明与注意事项 (专题库见 ai-brain/skills/)
  resume / pause                              激活或暂停 AI 控制权 (游戏内按 F8 随时急停接管)
  screenshot [--output <path>] [--json]       OpenGL 原生截图 (每次落盘到 shots/view_*.png + 刷新 latest_view.png，返回 sha256)
  chat_log [--since-id N] [--wakewords-only]  轮询客户端聊天环形缓冲 (含发送者与命中的呼唤词；WS 实时推送 CHAT_MESSAGE/WAKEWORD_TRIGGERED)
  wakeword <list|add|remove> [word]           管理客户端多呼唤词配置 (同步游戏内 /gtnhai wakeword <add|remove|list>)
  recipe <query> [--mode crafting|usage] [--handler H] 查 NEI 配方与前置材料 (合成前必先查 NEI，严禁盲猜试错!)
  scan <filter> [--radius 24]                 按过滤器专项扫描方块 (如: gravel,clay,water,garden 或 ore)，不会被地下矿脉淹没
  flight <status|on|off|toggle>               查询或切换飞行状态 (原版能力包，适配无尽套/天使环等飞行装备)
  goto <x> <y> <z> [--fly|--no-fly] [--range 3.5] 3D A* 避障寻路或 3D 自由飞行推进 (高草穿行、窄矿道步进、地下防截断)
  travel [--mode auto|blink|anchor] [--pos X Y Z] [--min-energy 1000] EnderIO 旅行权杖机动 (前置检查 RF 能量；潜行瞬移/站立旅行锚)
  explore_interact <x> <y> <z> [--no-left-click] 通用未知设备试探闭环 (走近->瞄准->右键->可选轻点左键->截图确认)
  ae2 [status|search] [--query Q] [--screenshot] 读取打开的 AE2 终端/合成终端/样板终端/接口/CraftConfirm缺料与 CPU 进度
  oc [read|run|type|ctrlc] [text] [--wait-ticks 8] 读取 OpenComputers 屏幕文本或注入指令/回车/Ctrl+C 调试脚本
  equip <axe|pickaxe|shovel|sword|hand|query> 智能挑选背包最强可用工具并切到快捷栏
  mine <x> <y> <z> [--no-auto-tool] [--pickup] 挖掘方块 (默认自动匹配最佳工具，严禁拿食物硬挖)
  chop_tree [--max-logs 16] [--radius 24]     砍整棵树 (护地形禁挖泥土、自动用可回收脚手架够高处树干并拆除+捡掉落)
  gather_wood --target 64 [...]               大批量砍树+螺旋扩圈+满批回箱存木
  gather_block <filter> --target 16 [...]     通用批量采集 (如沙砾/黏土/矿石/菜园)
  pickup [--radius 12] [--filter <query>]     主动捡起周边散落掉落物 (自动过滤水边低价值/大高差掉落并带超时保护)
  station <crafting_table|furnace|chest|tinkers> [--open] 动态扫描最近工作站并可选走近打开
  interact <x> <y> <z> [--sneak] [--side N]   右键交互/打开容器 (支持 GTNH 潜行扳手与 ModularUI 机器槽位识别)
  place <x> <y> <z> <item> [--side 1]         切换物品并放置/右键方块
  deposit [query] / withdraw <query>          箱子/机器存取 (兼容 ModularUI 1/2 isPlayerInventory，自动跳过幽灵槽)
  craft <recipe_or_json> [--count N]          2x2/3x3 合成 (先用 recipe 查 NEI 获取精确 gridSpec，同木种匹配 + GT工具回收)
  chat "<text_or_/cmd>"                       受控发送聊天或斜杠指令 (如 `/home`，限 <=100 字符且屏蔽高危管理指令)
  eat [--target-food 18]                      避开毒食物，支持 Spice of Life 午餐袋与边际递减冷却进食
  retreat [--home X Y Z] [--eat]              受击/危险时疾跑撤离并进食自保
  attack [--entity-id ID] [--max-range 4.5]   切换武器攻击最近敌对生物或指定实体
  gui_click <x> <y> [--normalized] [--key-code K] 通用 GUI 坐标点击或按键 (兼容非容器界面与 ModularUI)
  triggers [--ack] / watch [--timeout 60]     读取或阻塞等待游戏内 `/ai <指令>` 唤醒触发
  macro list|save|run|delete ...              沉淀、复用与执行已验证的组合技能宏
  summarize [--milestone ...] [--next ...]    自动汇总当前坐标、设施与背包到 AGENT_MEMORY.md

关键规则与注意事项:
  1. 合成前必须先调用 `python skills_cli.py recipe <物品>` 查清 NEI 配方与 `gridSpec`，严禁在工作台盲猜试错。
  2. `window_click` 的 `button` 在 `mode=2`（热键交换）时支持 `0..8`，`0..2` 用于左右中键。
  3. GTNH 蒸汽/电力机器使用 ModularUI：仅在 `isPlayerInventory == false` 且 `isPhantom == false` 的槽位存取机器物料。
  4. 地下或狭窄矿道移动由 Bridge 优先保留紧身 5x6x5 包络并使用 `yRadius=3` 防止截断。

退出码 (Exit Codes):
  0 = 成功 | 1 = 一般错误 | 2 = 受击/死亡急停(PLAYER_HURT) | 3 = 岩浆/深坑(HAZARD) | 4 = 卡死(STUCK) | 5 = Bridge 暂停(PAUSED) | 6 = 合成失败
"""
    if not topic:
        return all_help.strip()
    t = topic.strip().lower()
    matched = [line for line in all_help.splitlines() if t in line.lower()]
    if matched:
        return "\n".join(matched)
    return all_help.strip()
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Point/segment distance (leaves in the line of sight)
# ---------------------------------------------------------------------------


def _point_segment_distance(point: Sequence[float], start: Sequence[float], end: Sequence[float]) -> float:
    px, py, pz = float(point[0]), float(point[1]), float(point[2])
    ax, ay, az = float(start[0]), float(start[1]), float(start[2])
    bx, by, bz = float(end[0]), float(end[1]), float(end[2])
    abx, aby, abz = bx - ax, by - ay, bz - az
    length_sq = abx * abx + aby * aby + abz * abz
    if length_sq <= 1e-9:
        return math.sqrt((px - ax) ** 2 + (py - ay) ** 2 + (pz - az) ** 2)
    t = ((px - ax) * abx + (py - ay) * aby + (pz - az) * abz) / length_sq
    t = max(0.0, min(1.0, t))
    cx = ax + abx * t
    cy = ay + aby * t
    cz = az + abz * t
    return math.sqrt((px - cx) ** 2 + (py - cy) ** 2 + (pz - cz) ** 2)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> Any:
    import argparse

    parser = argparse.ArgumentParser(
        prog="skills_cli.py",
        description="GTNH 1.7.10 compound skill CLI (protocol 1.1.0, fully local).",
        epilog="All commands talk to 127.0.0.1:17710 only; no LLM API is used.",
    )
    parser.add_argument("--workspace", type=Path, default=None, help="override the workspace root")
    parser.add_argument("--ws-url", default=None, help="override the bridge WebSocket URL")
    parser.add_argument("--http-url", default=None, help="override the bridge HTTP URL")
    parser.add_argument("--verbose", "-v", action="store_true", help="log bridge failures")
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="print the concise bridge/player/inventory summary")
    status.add_argument("--radius", type=int, default=16)
    status.add_argument("--json", action="store_true")

    help_cmd = sub.add_parser("help", help="show offline control guide, commands, and exit codes")
    help_cmd.add_argument("topic", nargs="?", default=None)

    scan_cmd = sub.add_parser("scan", help="scan nearby blocks matching a filter (e.g. gravel,clay,water,garden)")
    scan_cmd.add_argument("block_filter")
    scan_cmd.add_argument("--radius", type=int, default=24)
    scan_cmd.add_argument("--max-blocks", dest="max_blocks", type=int, default=128)
    scan_cmd.add_argument("--json", action="store_true")

    equip_cmd = sub.add_parser("equip", help="equip best tool (axe/pickaxe/shovel/sword/hand) or item")
    equip_cmd.add_argument("query")
    equip_cmd.add_argument("--json", action="store_true")

    shot = sub.add_parser(
        "screenshot",
        help="capture the OpenGL framebuffer to a fresh PNG (plus latest_view.png)",
    )
    shot.add_argument("--output", dest="output_path", type=Path, default=None)
    shot.add_argument("--max-dimension", dest="max_dimension", type=int, default=1280)
    shot.add_argument("--json", action="store_true")

    goto = sub.add_parser("goto", help="closed-loop navigation to a block position")
    goto.add_argument("x", type=float)
    goto.add_argument("y", type=float)
    goto.add_argument("z", type=float)
    goto.add_argument("--range", dest="range_", type=float, default=3.5)
    goto.add_argument("--timeout", type=float, default=35.0)
    goto.add_argument("--auto-resume", dest="auto_resume", action="store_true")
    goto_sprint = goto.add_mutually_exclusive_group()
    goto_sprint.add_argument("--sprint", dest="sprint", action="store_const", const=True, default=None)
    goto_sprint.add_argument("--no-sprint", dest="sprint", action="store_const", const=False)
    goto_fly = goto.add_mutually_exclusive_group()
    goto_fly.add_argument("--fly", dest="fly", action="store_const", const=True, default=None)
    goto_fly.add_argument("--no-fly", dest="fly", action="store_const", const=False)
    goto.add_argument("--json", action="store_true")

    chop = sub.add_parser("chop_tree", help="fell a whole tree and collect the drops")
    chop.add_argument("--max-logs", dest="max_logs", type=int, default=16)
    chop.add_argument("--radius", type=int, default=24)
    chop.add_argument("--json", action="store_true")

    gather = sub.add_parser(
        "gather_wood",
        help="bulk forestry loop: chop -> pickup -> spiral search -> chest deposit until target met",
    )
    gather.add_argument("--target", type=int, default=64)
    gather.add_argument("--radius", type=int, default=28)
    gather.add_argument("--max-search-radius", dest="max_search_radius", type=int, default=96)
    gather.add_argument("--batch-size", dest="batch_size", type=int, default=32)
    gather.add_argument("--chest", nargs=3, type=int, metavar=("X", "Y", "Z"), default=None)
    gather.add_argument("--no-deposit", dest="no_deposit", action="store_true")
    gather.add_argument("--deposit-at-end", dest="deposit_at_end", action="store_true")
    gather.add_argument("--allow-night", dest="allow_night", action="store_true")
    gather.add_argument("--json", action="store_true")

    deposit_cmd = sub.add_parser("deposit", help="deposit matching items into a nearby or specified chest")
    deposit_cmd.add_argument("item_query", nargs="?", default="log")
    deposit_cmd.add_argument("--chest", nargs=3, type=int, metavar=("X", "Y", "Z"), default=None)
    deposit_cmd.add_argument("--keep", type=int, default=0)
    deposit_cmd.add_argument("--max-items", dest="max_items", type=int, default=None)
    deposit_cmd.add_argument("--json", action="store_true")

    withdraw_cmd = sub.add_parser("withdraw", help="withdraw matching items from a nearby or specified chest")
    withdraw_cmd.add_argument("item_query")
    withdraw_cmd.add_argument("--count", type=int, default=64)
    withdraw_cmd.add_argument("--chest", nargs=3, type=int, metavar=("X", "Y", "Z"), default=None)
    withdraw_cmd.add_argument("--json", action="store_true")

    craft = sub.add_parser("craft", help="craft a named or explicit-grid recipe")
    craft.add_argument("recipe_spec")
    craft.add_argument("--count", type=int, default=1)
    craft.add_argument("--station", choices=("auto", "inventory", "table"), default="auto")
    craft.add_argument("--json", action="store_true")

    eat = sub.add_parser("eat", help="eat safe food until the hunger target is reached")
    eat.add_argument("--target-food", dest="target_food", type=int, default=18)
    eat.add_argument("--json", action="store_true")

    sub.add_parser("resume", help="set_paused(false)")
    sub.add_parser("pause", help="set_paused(true)")

    mine = sub.add_parser("mine", help="mine one block (auto-equips matching tool by default)")
    mine.add_argument("x", type=int)
    mine.add_argument("y", type=int)
    mine.add_argument("z", type=int)
    mine.add_argument("--max-ticks", dest="max_ticks", type=int, default=200)
    mine.add_argument("--no-auto-tool", dest="auto_tool", action="store_false", default=True)
    mine.add_argument("--pickup", action="store_true")
    mine.add_argument("--json", action="store_true")

    pickup_cmd = sub.add_parser("pickup", help="walk over and collect nearby ground drops")
    pickup_cmd.add_argument("--radius", type=float, default=12.0)
    pickup_cmd.add_argument("--filter", dest="item_filter", default=None)
    pickup_cmd.add_argument("--json", action="store_true")

    station_cmd = sub.add_parser(
        "station",
        help="dynamically locate (and optionally walk to & open) nearest crafting_table/furnace/chest/tinkers",
    )
    station_cmd.add_argument("kind", default="crafting_table")
    station_cmd.add_argument("--open", dest="open_station", action="store_true")
    station_cmd.add_argument("--radius", type=int, default=24)
    station_cmd.add_argument("--json", action="store_true")

    gather_blk = sub.add_parser("gather_block", help="gather matching blocks with auto-tool, pickup & spiral search")
    gather_blk.add_argument("block_filter")
    gather_blk.add_argument("--target", type=int, default=16)
    gather_blk.add_argument("--radius", type=int, default=24)
    gather_blk.add_argument("--max-search-radius", dest="max_search_radius", type=int, default=64)
    gather_blk.add_argument("--chest", nargs=3, type=int, metavar=("X", "Y", "Z"), default=None)
    gather_blk.add_argument("--allow-night", dest="allow_night", action="store_true")
    gather_blk.add_argument("--json", action="store_true")

    retreat_cmd = sub.add_parser("retreat", help="sprint away from hostiles or back home, optionally eat")
    retreat_cmd.add_argument("--home", nargs=3, type=int, metavar=("X", "Y", "Z"), default=None)
    retreat_cmd.add_argument("--no-eat", dest="eat_food", action="store_false", default=True)
    retreat_cmd.add_argument("--target-food", dest="target_food", type=int, default=18)
    retreat_cmd.add_argument("--json", action="store_true")

    attack_cmd = sub.add_parser("attack", help="equip weapon and strike nearest hostile or target entity")
    attack_cmd.add_argument("--entity-id", dest="entity_id", type=int, default=None)
    attack_cmd.add_argument("--max-range", dest="max_range", type=float, default=4.5)
    attack_cmd.add_argument("--no-weapon", dest="equip_weapon", action="store_false", default=True)
    attack_cmd.add_argument("--json", action="store_true")

    gui_cmd = sub.add_parser("gui_click", help="click coordinates or press key inside open GUI")
    gui_cmd.add_argument("x", nargs="?", type=float, default=None)
    gui_cmd.add_argument("y", nargs="?", type=float, default=None)
    gui_cmd.add_argument("--normalized", action="store_true")
    gui_cmd.add_argument("--button", type=int, default=0)
    gui_cmd.add_argument("--key-code", dest="key_code", type=int, default=None)
    gui_cmd.add_argument("--key-char", dest="key_char", default=None)
    gui_cmd.add_argument("--json", action="store_true")

    trig_cmd = sub.add_parser("triggers", help="read pending in-game /ai triggers")
    trig_cmd.add_argument("--ack", action="store_true")
    trig_cmd.add_argument("--json", action="store_true")

    watch_cmd = sub.add_parser("watch", help="wait for next in-game /ai trigger")
    watch_cmd.add_argument("--interval", type=float, default=1.0)
    watch_cmd.add_argument("--timeout", type=float, default=60.0)
    watch_cmd.add_argument("--no-ack", dest="ack", action="store_false", default=True)
    watch_cmd.add_argument("--json", action="store_true")

    macro_cmd = sub.add_parser("macro", help="manage & execute reusable verified skill macros")
    macro_cmd.add_argument("macro_op", choices=("list", "save", "run", "delete"))
    macro_cmd.add_argument("name", nargs="?", default=None)
    macro_cmd.add_argument("--steps", default=None, help="JSON array of {command, args} steps")
    macro_cmd.add_argument("--desc", default="")
    macro_cmd.add_argument("--json", action="store_true")

    sum_cmd = sub.add_parser("summarize", help="summarize current world/base/inventory into AGENT_MEMORY.md")
    sum_cmd.add_argument("--milestone", default=None)
    sum_cmd.add_argument("--note", default=None)
    sum_cmd.add_argument("--next", dest="next_step", default=None)
    sum_cmd.add_argument("--memory", dest="memory_path", type=Path, default=None)
    sum_cmd.add_argument("--json", action="store_true")

    interact = sub.add_parser("interact", help="right-click one block")
    interact.add_argument("x", type=int)
    interact.add_argument("y", type=int)
    interact.add_argument("z", type=int)
    interact.add_argument("--sneak", action="store_true")
    interact.add_argument("--side", type=int, default=None)
    interact.add_argument("--json", action="store_true")

    place = sub.add_parser("place", help="select an item and place/use it on a block")
    place.add_argument("x", type=int)
    place.add_argument("y", type=int)
    place.add_argument("z", type=int)
    place.add_argument("item_query")
    place.add_argument("--side", type=int, default=1)
    place.add_argument("--json", action="store_true")

    chat_cmd = sub.add_parser("chat", help="send a controlled chat line or slash command (e.g. /home)")
    chat_cmd.add_argument("message")
    chat_cmd.add_argument("--json", action="store_true")

    recipe_cmd = sub.add_parser(
        "recipe",
        help="query NEI crafting/usage recipes (always check before crafting unfamiliar items)",
    )
    recipe_cmd.add_argument("query")
    recipe_cmd.add_argument("--mode", choices=("crafting", "usage"), default="crafting")
    recipe_cmd.add_argument("--handler", default=None)
    recipe_cmd.add_argument("--limit", dest="max_recipes", type=int, default=8)
    recipe_cmd.add_argument("--json", action="store_true")

    intro_cmd = sub.add_parser("intro", help="fetch built-in structured Mod Intro documentation (GET /intro)")
    intro_cmd.add_argument("--json", action="store_true")

    chat_log_cmd = sub.add_parser("chat_log", help="poll client-received chat history & wakeword matches")
    chat_log_cmd.add_argument("--since-id", dest="since_id", type=int, default=None)
    chat_log_cmd.add_argument("--limit", type=int, default=30)
    chat_log_cmd.add_argument("--wakewords-only", dest="wakewords_only", action="store_true")
    chat_log_cmd.add_argument("--json", action="store_true")

    wake_cmd = sub.add_parser("wakeword", help="list/add/remove configured client wakewords")
    wake_cmd.add_argument("wake_op", choices=("list", "add", "remove"), default="list", nargs="?")
    wake_cmd.add_argument("word", nargs="?", default=None)
    wake_cmd.add_argument("--json", action="store_true")

    flight_cmd = sub.add_parser("flight", help="inspect or toggle player flight (requires allowFlying)")
    flight_cmd.add_argument("flight_mode", choices=("status", "on", "off", "toggle"), default="status", nargs="?")
    flight_cmd.add_argument("--json", action="store_true")

    travel_cmd = sub.add_parser("travel", help="use EnderIO Staff of Traveling (blink or Travel Anchor) with RF check")
    travel_cmd.add_argument("--mode", choices=("auto", "blink", "anchor"), default="auto")
    travel_cmd.add_argument("--pos", nargs=3, type=float, metavar=("X", "Y", "Z"), default=None)
    travel_cmd.add_argument("--yaw", type=float, default=None)
    travel_cmd.add_argument("--pitch", type=float, default=None)
    travel_cmd.add_argument("--min-energy", dest="min_energy", type=int, default=1000)
    travel_cmd.add_argument("--json", action="store_true")

    explore_cmd = sub.add_parser(
        "explore_interact",
        help="explore an unknown block/device: approach -> aim -> right-click -> optional left-click -> screenshot",
    )
    explore_cmd.add_argument("x", type=int)
    explore_cmd.add_argument("y", type=int)
    explore_cmd.add_argument("z", type=int)
    explore_cmd.add_argument("--no-left-click", dest="try_left_click", action="store_false", default=True)
    explore_cmd.add_argument("--no-screenshot", dest="screenshot", action="store_false", default=True)
    explore_cmd.add_argument("--sneak", action="store_true")
    explore_cmd.add_argument("--close-after", dest="close_after", action="store_true")
    explore_cmd.add_argument("--json", action="store_true")

    ae2_cmd = sub.add_parser("ae2", help="inspect or search open AE2 Terminal / CraftConfirm / CraftingStatus GUI")
    ae2_cmd.add_argument("ae2_action", choices=("status", "search"), default="status", nargs="?")
    ae2_cmd.add_argument("--query", default=None)
    ae2_cmd.add_argument("--screenshot", action="store_true")
    ae2_cmd.add_argument("--json", action="store_true")

    oc_cmd = sub.add_parser("oc", help="read OpenComputers Screen/Case or inject commands/text/Ctrl+C")
    oc_cmd.add_argument("oc_action", choices=("read", "run", "type", "ctrlc"), default="read", nargs="?")
    oc_cmd.add_argument("text", nargs="?", default=None)
    oc_cmd.add_argument("--no-enter", dest="enter", action="store_false", default=True)
    oc_cmd.add_argument("--wait-ticks", dest="wait_ticks", type=int, default=8)
    oc_cmd.add_argument("--screenshot", action="store_true")
    oc_cmd.add_argument("--json", action="store_true")
    return parser


def _print_result(payload: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    elif isinstance(payload, str):
        print(payload)
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


async def run_command(args: Any, skills: Skills) -> int:
    """Dispatch one parsed command; returns the process exit code."""

    command = args.command
    as_json = bool(getattr(args, "json", False))

    if command == "help":
        print(render_help_text(getattr(args, "topic", None)))
        return EXIT_OK
    if command == "status":
        payload = await skills.status(radius=args.radius, as_json=as_json)
        print(payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False))
        return EXIT_OK
    if command == "scan":
        payload = await skills.scan(
            args.block_filter,
            radius=args.radius,
            max_blocks=args.max_blocks,
            as_json=as_json,
        )
        print(payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False))
        return EXIT_OK
    if command == "equip":
        result = await skills.equip(args.query)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "screenshot":
        payload = await skills.screenshot(
            output_path=args.output_path,
            max_dimension=args.max_dimension,
            as_json=as_json,
        )
        print(payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False))
        return EXIT_OK
    if command == "goto":
        result = await skills.goto(
            args.x,
            args.y,
            args.z,
            range_=args.range_,
            timeout=args.timeout,
            auto_resume=args.auto_resume,
            sprint=getattr(args, "sprint", None),
            fly=getattr(args, "fly", None),
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "chop_tree":
        result = await skills.chop_tree(max_logs=args.max_logs, radius=args.radius)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "gather_wood":
        result = await skills.gather_wood(
            target=args.target,
            radius=args.radius,
            max_search_radius=args.max_search_radius,
            batch_size=args.batch_size,
            chest_pos=args.chest,
            no_deposit=args.no_deposit,
            deposit_at_end=args.deposit_at_end,
            allow_night=args.allow_night,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "deposit":
        result = await skills.deposit(
            args.item_query,
            chest_pos=args.chest,
            keep=args.keep,
            max_items=args.max_items,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "withdraw":
        result = await skills.withdraw(
            args.item_query,
            count=args.count,
            chest_pos=args.chest,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "craft":
        result = await skills.craft(args.recipe_spec, count=args.count, station=args.station)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "eat":
        result = await skills.eat(target_food=args.target_food)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "resume":
        result = await skills.resume()
        _print_result(result, as_json=True)
        return EXIT_OK
    if command == "pause":
        result = await skills.pause()
        _print_result(result, as_json=True)
        return EXIT_OK
    if command == "mine":
        result = await skills.mine(
            args.x,
            args.y,
            args.z,
            max_ticks=args.max_ticks,
            auto_tool=bool(getattr(args, "auto_tool", True)),
            pickup=bool(getattr(args, "pickup", False)),
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "pickup":
        result = await skills.pickup(radius=args.radius, item_filter=args.item_filter)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "station":
        result = await skills.station(
            args.kind, open_=bool(args.open_station), radius=int(args.radius)
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "chat":
        result = await skills.chat(args.message)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "recipe":
        result = await skills.recipe(
            args.query,
            mode=args.mode,
            handler=args.handler,
            max_recipes=int(args.max_recipes),
            as_json=as_json,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "intro":
        result = await skills.intro(as_json=as_json)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "chat_log":
        result = await skills.chat_log(
            since_id=args.since_id,
            limit=args.limit,
            wakewords_only=bool(args.wakewords_only),
            as_json=as_json,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "wakeword":
        result = await skills.wakeword(args.wake_op, args.word)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "flight":
        result = await skills.flight(args.flight_mode)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "travel":
        result = await skills.travel(
            mode=args.mode,
            pos=args.pos,
            yaw=args.yaw,
            pitch=args.pitch,
            min_energy=int(args.min_energy),
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "explore_interact":
        result = await skills.explore_interact(
            args.x,
            args.y,
            args.z,
            try_left_click=bool(args.try_left_click),
            screenshot=bool(args.screenshot),
            sneak=bool(args.sneak),
            close_after=bool(args.close_after),
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "ae2":
        result = await skills.ae2(
            args.ae2_action,
            query=args.query,
            screenshot=bool(args.screenshot),
            as_json=as_json,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "oc":
        result = await skills.oc(
            args.oc_action,
            text=args.text,
            enter=bool(args.enter),
            wait_ticks=int(args.wait_ticks),
            screenshot=bool(args.screenshot),
            as_json=as_json,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "gather_block":
        result = await skills.gather_block(
            args.block_filter,
            target=args.target,
            radius=args.radius,
            max_search_radius=args.max_search_radius,
            chest_pos=args.chest,
            allow_night=args.allow_night,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "retreat":
        result = await skills.retreat(
            home=args.home,
            eat_food=args.eat_food,
            target_food=args.target_food,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "attack":
        result = await skills.attack(
            entity_id=args.entity_id,
            max_range=args.max_range,
            equip_weapon=args.equip_weapon,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "gui_click":
        result = await skills.gui_click(
            x=args.x,
            y=args.y,
            normalized=args.normalized,
            button=args.button,
            key_code=args.key_code,
            key_char=args.key_char,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "triggers":
        result = await skills.triggers(ack=args.ack)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "watch":
        result = await skills.watch(interval=args.interval, timeout=args.timeout, ack=args.ack)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "macro":
        op = args.macro_op
        if op == "list":
            _print_result({"ok": True, "macros": load_macros()}, as_json=as_json)
            return EXIT_OK
        if not args.name:
            raise SkillError("[ABORT: INVALID_MACRO] macro name is required")
        if op == "save":
            if not args.steps:
                raise SkillError("[ABORT: INVALID_MACRO] --steps JSON array is required")
            try:
                parsed_steps = json.loads(args.steps)
            except json.JSONDecodeError as exc:
                raise SkillError(f"[ABORT: INVALID_MACRO] invalid --steps JSON: {exc}") from exc
            if not isinstance(parsed_steps, list):
                raise SkillError("[ABORT: INVALID_MACRO] --steps must be a JSON list")
            saved_path = save_macro_entry(args.name, parsed_steps, description=args.desc)
            _print_result({"ok": True, "saved": args.name, "path": str(saved_path)}, as_json=as_json)
            return EXIT_OK
        if op == "delete":
            removed = delete_macro_entry(args.name)
            _print_result({"ok": removed, "deleted": args.name}, as_json=as_json)
            return EXIT_OK
        registry = load_macros()
        if args.name not in registry:
            raise SkillError(f"[ABORT: MACRO_NOT_FOUND] unknown macro {args.name!r}")
        result = await skills.run_macro_steps(registry[args.name].get("steps") or [])
        _print_result({"macro": args.name, **result}, as_json=as_json)
        return EXIT_OK
    if command == "summarize":
        result = await skills.summarize(
            milestone=args.milestone,
            note=args.note,
            next_step=args.next_step,
            memory_path=args.memory_path,
        )
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "interact":
        result = await skills.interact(args.x, args.y, args.z, sneak=args.sneak, side=args.side)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    if command == "place":
        result = await skills.place(args.x, args.y, args.z, args.item_query, side=args.side)
        _print_result(result, as_json=as_json)
        return EXIT_OK
    raise SkillError(f"unknown command {command!r}")


async def _run(args: Any) -> int:
    try:
        settings: Settings = load_settings(workspace_root=args.workspace)
    except ConfigError as exc:
        print(f"configuration error: {exc}")
        return EXIT_ERROR
    client = BridgeClient(
        ws_url=args.ws_url or settings.bridge_ws_url,
        http_url=args.http_url or settings.bridge_http_url,
    )
    try:
        await client.connect()
    except BridgeConnectionError as exc:
        print(
            f"bridge unreachable: {exc}\n"
            "Is the Minecraft client running with the gtnhaibridge mod loaded?"
        )
        return EXIT_ERROR
    skills = Skills(client, food_cooldown_path=DEFAULT_FOOD_COOLDOWN_PATH)
    try:
        return await run_command(args, skills)
    finally:
        await client.close()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point (``python skills_cli.py ...``)."""

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "help":
        print(render_help_text(getattr(args, "topic", None)))
        return EXIT_OK
    if args.command == "macro" and args.macro_op in ("list", "save", "delete"):
        try:
            if args.macro_op == "list":
                _print_result({"ok": True, "macros": load_macros()}, as_json=bool(getattr(args, "json", False)))
                return EXIT_OK
            if not args.name:
                raise SkillError("[ABORT: INVALID_MACRO] macro name is required")
            if args.macro_op == "save":
                if not args.steps:
                    raise SkillError("[ABORT: INVALID_MACRO] --steps JSON array is required")
                parsed_steps = json.loads(args.steps)
                if not isinstance(parsed_steps, list):
                    raise SkillError("[ABORT: INVALID_MACRO] --steps must be a JSON list")
                saved_path = save_macro_entry(args.name, parsed_steps, description=args.desc)
                _print_result({"ok": True, "saved": args.name, "path": str(saved_path)}, as_json=bool(getattr(args, "json", False)))
                return EXIT_OK
            removed = delete_macro_entry(args.name)
            _print_result({"ok": removed, "deleted": args.name}, as_json=bool(getattr(args, "json", False)))
            return EXIT_OK
        except SkillError as exc:
            print(str(exc))
            return exc.exit_code
        except json.JSONDecodeError as exc:
            print(f"[ABORT: INVALID_MACRO] invalid --steps JSON: {exc}")
            return EXIT_ERROR
    try:
        return asyncio.run(_run(args))
    except SkillError as exc:
        print(str(exc))
        return exc.exit_code
    except BridgeRequestRejected as exc:
        print(f"bridge rejected the request: {exc}")
        return EXIT_ERROR
    except (BridgeError, BridgeProtocolError) as exc:
        print(f"bridge error: {exc}")
        return EXIT_ERROR
    except KeyboardInterrupt:  # pragma: no cover - interactive
        print("interrupted")
        return 130


__all__ = [
    "BridgePaused",
    "CraftError",
    "EmergencyAbort",
    "GuiLayout",
    "HazardAbort",
    "INVENTORY_LAYOUT",
    "RECIPES",
    "Recipe",
    "SkillError",
    "Skills",
    "StuckTimeout",
    "TABLE_LAYOUT",
    "adapt_grid",
    "build_parser",
    "build_status_data",
    "choose_best_tool",
    "day_phase",
    "delete_macro_entry",
    "distance3",
    "ensure_runtime",
    "feet_y",
    "group_inventory",
    "is_log_block",
    "is_low_value_drop",
    "is_passable_block",
    "is_pickaxe",
    "is_protected_terrain",
    "is_safe_food",
    "is_shovel",
    "is_sword",
    "is_tinkers_gui",
    "item_matches",
    "layout_for_open_gui",
    "load_macros",
    "main",
    "missing_modules",
    "parse_recipe_spec",
    "render_help_text",
    "render_status",
    "required_tool_for_block",
    "run_command",
    "save_macro_entry",
    "tinkers_gui_kind",
    "update_memory_markdown",
    "venv_python_path",
    "yaw_pitch_towards",
]


if __name__ == "__main__":
    raise SystemExit(main())
