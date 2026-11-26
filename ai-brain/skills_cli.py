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
import importlib.util
import json
import math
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
)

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


def is_food_item(item: ItemInfo) -> bool:
    """``True`` when the stack is edible (``isFood`` or a known food)."""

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
    haystack = f"{item.item} {item.display_name}".lower()
    return not any(keyword in haystack for keyword in UNSAFE_FOODS)


def is_pickup_item(item: ItemInfo | None) -> bool:
    if item is None:
        return False
    haystack = f"{item.item} {item.display_name}".lower()
    return any(keyword in haystack for keyword in DROP_KEYWORDS)


def item_has_durability(item: ItemInfo) -> bool:
    return item.durability_remaining is None or item.durability_remaining > 0


def is_axe(item: ItemInfo) -> bool:
    haystack = f"{item.item} {item.display_name}".lower()
    if "pickaxe" in haystack:
        return False
    return "axe" in haystack or "hatchet" in haystack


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


def layout_for_open_gui(open_gui: OpenGuiInfo | None) -> GuiLayout | None:
    if open_gui is None or not open_gui.is_open:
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
        },
        "drops": [],
        "cursor": None,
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
    data["blocks"]["wood"].sort(key=lambda entry: entry["dist"] if entry["dist"] is not None else 1e9)
    data["blocks"]["interactive"].sort(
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
    for group in group_inventory(state.inventory):
        item: ItemInfo = group["item"]
        data["inventory"].append(
            {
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
        )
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
    ) -> None:
        self.client = client
        self._sleep = sleep or asyncio.sleep  # type: ignore[name-defined]
        self.drop_delay = drop_delay
        self.action_timeout = action_timeout

    # -- low level -------------------------------------------------------

    async def _state(
        self,
        *,
        radius: int | None = None,
        max_blocks: int | None = None,
        only_wood: bool = False,
    ) -> StateSnapshot:
        if only_wood:
            try:
                return await self.client.get_state(
                    radius=radius, max_blocks=max_blocks, only_wood=True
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

    async def _guard(self, state: StateSnapshot, baseline_health: float | None = None) -> None:
        self._require_world(state)
        player = state.player
        assert player is not None  # ``_require_world`` guarantees this
        if player.is_dead:
            await self._stop()
            raise EmergencyAbort("PLAYER_DEAD")
        if player.hurt_time > 0:
            await self._stop()
            raise EmergencyAbort("PLAYER_HURT")
        if baseline_health is not None and player.health < baseline_health - 0.05:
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
        """Capture the OpenGL framebuffer to a PNG file (works while PAUSED & unfocused)."""

        target = (
            Path(output_path).expanduser().resolve()
            if output_path is not None
            else DEFAULT_SCREENSHOT_PATH.resolve()
        )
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
        result: dict[str, Any] = {"ok": True, **data}
        if as_json:
            return result
        gui_desc = result.get("guiClass") or ("open" if result.get("guiOpen") else "none")
        return (
            f"Screenshot saved: {result['path']}"
            f" ({result.get('width', '?')}x{result.get('height', '?')},"
            f" {result.get('bytes', '?')} bytes, inWorld={result.get('inWorld')}, gui={gui_desc})"
        )

    # -- navigation ------------------------------------------------------

    def _block_at(self, state: StateSnapshot, pos: Sequence[int]) -> BlockInfo | None:
        return state.find_block([int(pos[0]), int(pos[1]), int(pos[2])])

    def _cell_safe(self, state: StateSnapshot, x: int, y: int, z: int) -> bool:
        """``False`` when the cell is lava/fire or has no floor within 3 blocks."""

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
            return any(
                block.solid is not False and y - 3 <= block.pos[1] <= y - 1
                for block in column
            )
        # No data in the exact column: if the scan covers the surrounding area
        # but not this column, treat it as a hole/cliff.
        area = [
            block
            for block in state.nearby_blocks
            if abs(block.pos[0] - x) <= 1
            and abs(block.pos[2] - z) <= 1
            and y - 3 <= block.pos[1] <= y + 2
        ]
        return not area

    def _is_water_cell(self, state: StateSnapshot, x: int, feet: int, z: int) -> bool:
        for check_y in (feet, feet - 1):
            block = self._block_at(state, (x, check_y, z))
            if block is not None and "water" in block.block.lower():
                return True
        return False

    def _cell_step_kind(self, state: StateSnapshot, x: int, feet: int, z: int) -> str | None:
        """Return ``'walk'``, ``'jump'`` or ``None`` (impassable/unsafe) for cell ``(x, z)``."""

        if not self._cell_safe(state, x, feet, z):
            return None
        ahead = self._block_at(state, (x, feet, z))
        above = self._block_at(state, (x, feet + 1, z))
        above2 = self._block_at(state, (x, feet + 2, z))
        solid_ahead = ahead is not None and ahead.solid is not False
        clear_above = (above is None or above.solid is False) and (
            above2 is None or above2.solid is False
        )
        if solid_ahead and not clear_above:
            return None
        return "jump" if solid_ahead else "walk"

    def _plan_astar_step(
        self,
        state: StateSnapshot,
        player: PlayerInfo,
        target: Sequence[float],
    ) -> tuple[str, float] | None:
        """Bounded local 2D A* detour around walls, cliffs and water."""

        import heapq

        px, pz = player.pos[0], player.pos[2]
        feet = feet_y(player)
        sx, sz = int(math.floor(px)), int(math.floor(pz))
        tx, tz = int(math.floor(float(target[0]))), int(math.floor(float(target[2])))
        if (sx, sz) == (tx, tz):
            return None

        bound = 8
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
        g_score: dict[tuple[int, int], float] = {(sx, sz): 0.0}
        came_from: dict[tuple[int, int], tuple[int, int]] = {}
        step_kinds: dict[tuple[int, int], str] = {}
        counter = 0
        open_heap: list[tuple[float, int, tuple[int, int]]] = [
            (math.hypot(tx - sx, tz - sz), counter, (sx, sz))
        ]
        best_cell: tuple[int, int] | None = None
        start_goal_dist = math.hypot(float(target[0]) - px, float(target[2]) - pz)
        best_goal_dist = start_goal_dist

        while open_heap:
            _f, _ord, current = heapq.heappop(open_heap)
            cx, cz = current
            if current == (tx, tz):
                best_cell = current
                break
            if current != (sx, sz):
                dist_to_goal = math.hypot(float(target[0]) - (cx + 0.5), float(target[2]) - (cz + 0.5))
                if dist_to_goal + 0.55 < best_goal_dist:
                    best_goal_dist = dist_to_goal
                    best_cell = current

            base_cost = g_score[current]
            for ox, oz in directions:
                nx, nz = cx + ox, cz + oz
                if abs(nx - sx) > bound or abs(nz - sz) > bound:
                    continue
                kind = self._cell_step_kind(state, nx, feet, nz)
                if kind is None:
                    continue
                if ox != 0 and oz != 0:
                    # Avoid corner-clipping into diagonal walls/hazards.
                    if (
                        self._cell_step_kind(state, cx + ox, feet, cz) is None
                        and self._cell_step_kind(state, cx, feet, cz + oz) is None
                    ):
                        continue
                move_cost = 1.4142 if (ox != 0 and oz != 0) else 1.0
                if kind == "jump":
                    move_cost += 2.2
                if self._is_water_cell(state, nx, feet, nz):
                    move_cost += 12.0
                tentative = base_cost + move_cost
                if tentative + 1e-6 < g_score.get((nx, nz), float("inf")):
                    g_score[(nx, nz)] = tentative
                    came_from[(nx, nz)] = current
                    step_kinds[(nx, nz)] = kind
                    counter += 1
                    heuristic = math.hypot(tx - nx, tz - nz)
                    heapq.heappush(open_heap, (tentative + heuristic, counter, (nx, nz)))

        if best_cell is None or best_cell not in came_from:
            return None
        path: list[tuple[int, int]] = []
        cursor: tuple[int, int] | None = best_cell
        while cursor is not None and cursor != (sx, sz):
            path.append(cursor)
            cursor = came_from.get(cursor)
        path.reverse()
        if not path:
            return None
        first_cell = path[0]
        kind = "jump" if step_kinds.get(first_cell) == "jump" else "step"
        steer_cell = path[1] if len(path) >= 2 and kind == "step" and step_kinds.get(path[1]) == "walk" else first_cell
        yaw = yaw_for_vector((steer_cell[0] + 0.5) - px, (steer_cell[1] + 0.5) - pz)
        return (kind, yaw)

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
        feet = feet_y(player)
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
        solid_ahead = ahead is not None and ahead.solid is not False
        clear_above = (above is None or above.solid is False) and (
            above2 is None or above2.solid is False
        )
        if solid_ahead and not clear_above:
            astar = self._plan_astar_step(state, player, target)
            if astar is not None:
                return astar
            for delta in (65.0, -65.0, 90.0, -90.0):
                angle = math.atan2(uz, ux) + math.radians(delta)
                cand_x = int(math.floor(px + math.cos(angle)))
                cand_z = int(math.floor(pz + math.sin(angle)))
                if self._cell_safe(state, cand_x, feet, cand_z):
                    return ("step", yaw_for_vector(math.cos(angle), math.sin(angle)))
            return None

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

        if solid_ahead and clear_above:
            return ("jump", None)
        if force_jump:
            return ("jump", None)
        return ("step", None)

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
    ) -> dict[str, Any]:
        """Closed-loop navigation to ``(x + 0.5, y + 0.5, z + 0.5)``."""

        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        if state.paused:
            if not auto_resume:
                raise BridgePaused(state.pause_reason.value)
            await self.client.set_paused(False)
            state = await self._state(radius=8, max_blocks=220)
            self._require_world(state)

        player = state.player
        assert player is not None
        baseline = player.health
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
            await self._guard(state, baseline)
            player = state.player
            assert player is not None
            current_dist = distance3(player.pos, target)
            horizontal = horizontal_distance(player.pos, target)
            vertical = abs(player.pos[1] - target[1])
            # 1.7.10 reports the *eye* position: a ground item two blocks below
            # the eyes can never satisfy a pure 3D ``1.2`` range, so a close
            # horizontal approach with a bounded height offset also counts for
            # short (item pickup) ranges.
            if current_dist <= range_ or (
                range_ <= 2.0 and horizontal <= range_ and vertical <= 1.8
            ):
                return {
                    "ok": True,
                    "iterations": iterations,
                    "distance": round(current_dist, 3),
                    "target": list(target),
                    "pos": [round(value, 3) for value in player.pos],
                }

            horizontal = horizontal_distance(player.pos, target)
            if horizontal < 1e-4:
                await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 6})
            else:
                yaw, pitch = yaw_pitch_towards(player.pos, target)
                await self._act(ActionName.LOOK_AT, {"yaw": round(yaw, 2), "pitch": round(pitch, 2)})
                step = self._plan_step(state, player, target, force_jump=want_jump)
                if step is None:
                    await self._stop()
                    raise HazardAbort("HAZARD_DROP_OR_LAVA")
                kind, yaw_override = step
                if yaw_override is not None:
                    await self._act(ActionName.LOOK_AT, {"yaw": round(yaw_override, 2), "pitch": 0.0})
                if kind == "jump":
                    await self._act(ActionName.MOVE_STEP, {"direction": "jump", "ticks": 4})
                    await self._act(ActionName.MOVE_STEP, {"direction": "forward", "ticks": 8})
                else:
                    await self._act(ActionName.MOVE_STEP, {"direction": "forward", "ticks": 8})

            new_state = await self._state(radius=8, max_blocks=220)
            await self._guard(new_state, baseline)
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

            if blocked >= 2:
                sidesteps += 1
                if sidesteps > 4:
                    await self._stop()
                    raise StuckTimeout("STUCK_TIMEOUT")
                side = 1 if sidesteps % 2 else -1
                yaw, _ = yaw_pitch_towards(new_player.pos, target)
                await self._act(
                    ActionName.LOOK_AT, {"yaw": round((yaw + 65.0 * side) % 360, 2), "pitch": 0.0}
                )
                await self._act(ActionName.MOVE_STEP, {"direction": "forward", "ticks": 10})
                state = await self._state(radius=8, max_blocks=220)
                await self._guard(state, baseline)
                assert state.player is not None
                last_dist = distance3(state.player.pos, target)
                blocked = 0
                continue

            want_jump = reduction < 0.12
            state = new_state
            last_dist = new_dist

        await self._stop()
        raise StuckTimeout("STUCK_TIMEOUT")

    # -- simple direct helpers ------------------------------------------

    async def mine(self, x: int, y: int, z: int, *, max_ticks: int = 200) -> dict[str, Any]:
        state = await self._state(radius=8, max_blocks=220)
        self._require_world(state)
        self._require_active(state)
        await self._guard(state)
        response = await self._act(
            ActionName.MINE_BLOCK, {"pos": [int(x), int(y), int(z)], "maxTicks": int(max_ticks)}
        )
        if not response.ok:
            raise SkillError(f"[ABORT: MINE_BLOCK] {self._error_text(response)}")
        return {"ok": True, "action": "mine_block", "pos": [int(x), int(y), int(z)]}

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
            and -1 <= block.pos[1] - ty <= 5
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
        inventory = state.inventory
        if inventory is None:
            return None
        candidates = [
            item
            for item in inventory.slots
            if is_axe(item) and item_has_durability(item)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda item: item.slot if item.slot is not None else 10**6)
        return candidates[0]

    async def chop_tree(
        self,
        *,
        max_logs: int = 16,
        radius: int = 24,
        skipped_columns: set[tuple[int, int]] | None = None,
    ) -> dict[str, Any]:
        """Fell a whole tree, then pick up the drops around the trunk."""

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

        await self.goto(trunk.pos[0], trunk.pos[1], trunk.pos[2], range_=3.5)

        logs_felled = 0
        mined: list[str] = []
        trunk_pos = list(trunk.pos)
        attempts = 0
        max_attempts = max_logs * 3 + 6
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
                await self._act(
                    ActionName.MINE_BLOCK, {"pos": list(leaf.pos), "maxTicks": 80}
                )
                state = await self._state(radius=min(radius, 12), max_blocks=350)
                await self._guard(state, baseline)
                continue

            player = state.player
            assert player is not None
            if distance3(player.pos, [target.pos[0], target.pos[1], target.pos[2]]) > 4.4:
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

        collected = await self._collect_drops(state) if state else []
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
            "collected": collected,
            "mined": mined,
        }

    async def _collect_drops(self, state: StateSnapshot) -> list[str]:
        collected: list[str] = []
        if self.drop_delay:
            await self._sleep(self.drop_delay)
        state = await self._state(radius=8, max_blocks=220)
        candidates = [
            drop
            for drop in state.nearby_drops
            if (drop.dist is None or drop.dist <= 12.0) and is_pickup_item(drop.item)
        ]
        candidates.sort(key=lambda drop: drop.dist if drop.dist is not None else 1e9)
        for drop in candidates:
            await self._guard(state)
            try:
                await self.goto(
                    int(math.floor(drop.pos[0])),
                    int(math.floor(drop.pos[1])),
                    int(math.floor(drop.pos[2])),
                    range_=1.2,
                )
            except (HazardAbort, StuckTimeout):
                # Skip a single unreachable drop (e.g. fell into deep water) rather than failing the tree.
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
        """Partition ``open_gui.container_slots`` into ``(storage_slots, player_slots)``."""

        slots = list(open_gui.container_slots)
        if any(slot.is_player_inventory is not None for slot in slots):
            storage = [slot for slot in slots if slot.is_player_inventory is False]
            player = [slot for slot in slots if slot.is_player_inventory is True]
            return storage, player
        # Legacy fallback when isPlayerInventory is absent: last 36 slots belong to the player.
        ordered = sorted(slots, key=lambda s: s.slot_number)
        if len(ordered) <= 36:
            return [], ordered
        cutoff = len(ordered) - 36
        return ordered[:cutoff], ordered[cutoff:]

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

    async def eat(self, *, target_food: int = 18) -> dict[str, Any]:
        """Eat safe food until ``food >= target_food`` (SoL aware)."""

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
        eaten: list[dict[str, Any]] = []
        for _ in range(16):
            state = await self._state(radius=8, max_blocks=220)
            await self._guard(state)
            player = state.player
            assert player is not None
            if player.food >= target_food:
                break
            candidates = [
                item
                for item in self._safe_foods(state)
                if (item.item, item.meta) not in exhausted
            ]
            if not candidates:
                break
            choice = candidates[0]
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
            if after_food > before_food:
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
                exhausted.add((choice.item, choice.meta))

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
            state = await self._state(radius=24, max_blocks=300)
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

    async def _place_grid(
        self,
        state: StateSnapshot,
        layout: GuiLayout,
        grid: Mapping[int, str],
    ) -> StateSnapshot:
        for grid_slot in sorted(grid):
            query = grid[grid_slot]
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

    shot = sub.add_parser(
        "screenshot",
        help="capture the OpenGL framebuffer to ai-brain/runtime/latest_view.png (works unfocused/paused)",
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

    mine = sub.add_parser("mine", help="mine one block")
    mine.add_argument("x", type=int)
    mine.add_argument("y", type=int)
    mine.add_argument("z", type=int)
    mine.add_argument("--max-ticks", dest="max_ticks", type=int, default=200)
    mine.add_argument("--json", action="store_true")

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

    if command == "status":
        payload = await skills.status(radius=args.radius, as_json=as_json)
        print(payload if isinstance(payload, str) else json.dumps(payload, indent=2, ensure_ascii=False))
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
        result = await skills.mine(args.x, args.y, args.z, max_ticks=args.max_ticks)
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
    skills = Skills(client)
    try:
        return await run_command(args, skills)
    finally:
        await client.close()


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point (``python skills_cli.py ...``)."""

    parser = build_parser()
    args = parser.parse_args(argv)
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
    "day_phase",
    "distance3",
    "ensure_runtime",
    "feet_y",
    "group_inventory",
    "is_log_block",
    "is_safe_food",
    "item_matches",
    "layout_for_open_gui",
    "main",
    "missing_modules",
    "parse_recipe_spec",
    "render_status",
    "run_command",
    "venv_python_path",
    "yaw_pitch_towards",
]


if __name__ == "__main__":
    raise SystemExit(main())
