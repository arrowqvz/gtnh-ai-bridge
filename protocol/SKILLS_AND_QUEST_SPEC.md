# GTNH Autonomous Play Tooling Specification (`skills_cli.py` & `quest_cli.py`)

Both tools MUST run completely locally against `127.0.0.1:17710` (and local GTNH 2.9.2 files) with **ZERO external LLM API calls**.

---

## Part 1: Protocol v1.1.0 Sync & Compound Skills CLI (`skills_cli.py`)

### 1.1 Sync `ai-brain/brain/` with `protocol/schema.json` v1.1.0
1. `brain/schemas.py`:
   - `ErrorCode.OUT_OF_REACH = "OUT_OF_REACH"`
   - `Command.GET_QUESTS = "get_quests"`
   - `ActionName.OPEN_INVENTORY = "open_inventory"` + `OpenInventoryParams` (also update `ACTION_PARAM_MODELS`, `AnyActionParams`, `planner.py`, `monitor.py`)
   - `ItemInfo`: `is_food: bool = False`, `food_heal: int | None = None`
   - `BlockInfo`: `tier: int | None = None`, `tier_name: str | None = None`, `is_wood: bool = False`, `solid: bool | None = None`
   - `PlayerInfo`: `hurt_time: int = 0`, `world_time: int | None = None`
   - `DropInfo`: `entity_id: int`, `pos: FloatVec3`, `dist: float | None = None`, `item: ItemInfo | None = None`
   - `HostileInfo`: `entity_id: int`, `name: str`, `pos: FloatVec3`, `dist: float | None = None`, `health: float = 0.0`
   - `StateSnapshot`: `nearby_drops: list[DropInfo] = Field(default_factory=list)`, `nearby_hostiles: list[HostileInfo] = Field(default_factory=list)`
2. `brain/bridge_client.py`:
   - `get_state(self, *, radius: int | None = None, max_blocks: int | None = None, timeout: float | None = None)`: sends `params={"radius": radius, "maxBlocks": max_blocks}` when specified.
   - `get_quests(self, *, timeout: float | None = None) -> dict[str, Any]`: sends `cmd="get_quests"` over WS; also add `quests_http(url, timeout)` helper for `GET /quests`.
   - `send_action(..., *, preempt: bool = False)`: when `preempt=True`, sets `params["preempt"] = True` so compound CLI skills cleanly preempt any orphaned in-flight action.

### 1.2 Entry Points & Auto-Venv Re-exec
- Implement `ai-brain/skills_cli.py` and create a thin launcher `skills_cli.py` at workspace root (`<workspace>/skills_cli.py`).
- Before importing third-party libraries (`websockets`, `pydantic`, `rich`), check if they are importable; if not and `<workspace>/ai-brain/.venv/Scripts/python.exe` exists, re-execute via `subprocess.call([venv_python, script_path, *sys.argv[1:]])` and `sys.exit(rc)` so `python skills_cli.py ...` works seamlessly with system `python` from any directory.

### 1.3 Required Subcommands of `skills_cli.py`
1. **`python skills_cli.py status [--radius 16] [--json]`**
   - Works even when `PAUSED`.
   - Prints concise summary: Bridge status (`ACTIVE` / `PAUSED` + reason), Player position `(x, feet_y, z)` (note: 1.7.10 client `player.pos[1]` includes `+1.62` eye height, so report both `eye_pos` and `feet_y = floor(pos[1] - 1.62)`), dimension, day/night phase (`worldTime`: 0..12000 DAY, 12000..13000 DUSK WARNING, 13000..23000 PITCH-BLACK NIGHT DANGER), HP/MaxHP, Food/Saturation, safety alerts (`hurtTime > 0`, `nearbyHostiles`), base/interactive blocks (`crafting_table`, `chest`, `furnace`, `bed`, `gregtech:*`), nearest wood logs, nearby ground drops, cursor item warning, and grouped inventory (highlighting GT5 tool durability `%` and edible foods).
2. **`python skills_cli.py goto <x> <y> <z> [--range 3.5] [--timeout 35] [--auto-resume]`**
   - Closed-loop navigation toward `(x + 0.5, y + 0.5, z + 0.5)` until 3D distance `<= range` (default `3.5` blocks, safely inside 1.7.10's `4.5` block reach).
   - **Damage / Hit Abort**: Record initial `health`; on EVERY iteration, if `health < initial_health - 0.05` or `hurt_time > 0`, immediately send `stop_all`, print `[EMERGENCY_ABORT: PLAYER_HURT]`, and exit with non-zero code (`2`).
   - **Terrain & Hazard Navigation**:
     - Smoothly `look_at` horizontal direction toward target.
     - Inspect `nearby_blocks` (`solid` flag) at `next_x, feet_y, next_z` (`feet_y = floor(pos[1] - 1.62)`):
       - **Cliff / Lava / Fire Avoidance**: If `lava` or `fire` is at/below the next step, OR there is no solid ground within 3 blocks below `(next_x, feet_y, next_z)` (`feet_y - 1`, `feet_y - 2`, `feet_y - 3` all absent when nearby blocks cover that radius), attempt ±45° / ±90° safe detour; if still unsafe, send `stop_all` and exit safely (`HAZARD_DROP_OR_LAVA`).
       - **1-Block Step Auto-Jump**: If block ahead at `feet_y` is `solid` while `feet_y + 1` and `feet_y + 2` are clear (or horizontal progress `< 0.12` after a forward step), execute jump + forward step (`move_step` with `direction="jump"` + forward / vector step).
       - **Stuck Wall Detection & Timeout**: Track position history; if blocked for 2 steps, sidestep left/right (`left`/`right` or ±65° tangent); if no net distance reduction over stuck window or `timeout` exceeded, call `stop_all` and exit non-zero (`STUCK_TIMEOUT`).
3. **`python skills_cli.py chop_tree [--max-logs 16] [--radius 24]`**
   - Scans `get_state(radius=24, max_blocks=220)` for the nearest wood block (`b.is_wood` or log registry IDs).
   - If an axe (`axe` / `hatchet` with remaining durability > 0) is in inventory: if in main inventory (`9..35`), swaps into hotbar via `open_inventory` -> `window_click(slot=inv_container_slot, button=hotbar_slot, mode=2)` -> `close_gui`, then calls `select_hotbar`.
   - Calls `goto` to walk within `3.5` blocks of the trunk base.
   - **Whole-Tree Felling Loop**:
     - Repeatedly mines reachable logs belonging to the tree (`|dx| <= 2, |dz| <= 2, -1 <= dy <= 5` around trunk X/Z, closest/lowest first, up to `max_logs`):
       - **Immediate Damage Abort**: Check `health` and `hurt_time` before and after EVERY mine; if hurt or HP drops, immediately `stop_all` and exit with `[EMERGENCY_ABORT: PLAYER_HURT]`!
       - If obstructing leaves block line-of-sight or `OUT_OF_REACH` occurs on upper logs, clear blocking leaf or step closer (`range=2.2`).
   - **Drop Pickup**: Wait ~`0.4s`, scan `nearby_drops` within 8 blocks (logs, saplings, sticks, apples), walk via `goto --range 1.2` over drop coordinates to pick them up, and print summary of logs felled & items collected!
4. **`python skills_cli.py craft <recipe_spec> [--count 1] [--station auto|inventory|table]`**
   - Supports **both**:
     - Built-in named recipes: `planks` (1 log -> 4 planks, 2x2), `sticks` (2 planks -> 4 sticks, 2x2), `crafting_table` (4 planks -> 1 table, 2x2), `flint` (3 gravel -> 1 flint in GTNH! Try 3 gravel in 2x2 `[1,2,3]`, fallback 3x3 diagonal/row if needed), `torch` (coal/charcoal over stick, 2x2), `chest` (8 planks ring, 3x3, note: in GTNH vanilla chest may require flint/log/planks or standard ring depending on tier—verify slot 0 output!), `furnace` (8 cobblestone ring, 3x3), `wooden_pickaxe`, `wooden_axe`, `wooden_shovel`, `wooden_sword`, `stone_pickaxe`, `bed`.
     - Explicit Grid / Slot Recipe Spec (JSON string or `slot=query` pairs):
       - JSON: `'{"grid": {"1": "Hammer", "2": "minecraft:iron_ingot", "5": "minecraft:iron_ingot"}, "station": "table"}'`
       - Compact: `"1=Hammer,2=iron_ingot,5=iron_ingot"`
       - Item matcher supports `modid:name:meta`, `modid:name`, displayName substring, or GT tool alias (`Hammer`, `File`, `Wrench`, `Saw`, `Screwdriver`, `Mortar`, `WireCutter` matching `gregtech:gt.metatool.01` / displayName with remaining durability > 0).
   - **Execution Flow**:
     1. Ensure any lingering `cursorItem` is placed into an empty slot first.
     2. Open station:
        - `2x2` (`inventory`): send `open_inventory` (`GuiInventory`: slot `0` = output, `1..4` = 2x2 grid, `9..35` = main inv, `36..44` = hotbar `0..8`).
        - `3x3` (`table`): if not already in `GuiCrafting`, find nearest `crafting_table` (radius 24) -> `goto --range 3.5` -> `interact_block` (`GuiCrafting`: slot `0` = output, `1..9` = 3x3 grid, `10..36` = main inv, `37..45` = hotbar `0..8`).
     3. Place ingredients: for each target grid slot, pick up matching stack from player container slots and right-click (`button=1, mode=0`) 1 item into the target grid slot (or left-click `button=0, mode=0` for unstackable tools like GT Hammer/File!), then return remainder on cursor back to source slot.
     4. Verify output slot `0` is non-empty! Shift-click (`slot=0, button=0, mode=1`) or pickup+place slot `0` to collect crafted output.
     5. **GTNH Tool-Retention & Residual Cleanup**: Re-read `get_state`; for EVERY non-empty slot in grid (`1..4` or `1..9`) — especially GT tools (`gregtech:gt.metatool.01`) that stayed in the grid with increased `damage`! — shift-click (`mode=1`) or move back into an empty player inventory slot; if `cursor_item` is still non-empty, place it into an empty player slot; finally call `close_gui`.
5. **`python skills_cli.py eat [--target-food 18]`**
   - Scans inventory for safe edible items (`is_food == True` or known food names, excluding `rotten_flesh`, `spider_eye`, `poisonous_potato`).
   - Moves chosen food into a hotbar slot via `open_inventory` + `window_click(mode=2)` + `close_gui` if currently in main inventory (`slot >= 9`), selects hotbar slot, executes `use_item(ticks=38, release=True)`.
   - Re-checks `player.food`; if a food gave 0 hunger (GTNH Spice of Life diminishing returns), marks that `(item, meta)` as exhausted for this run and tries a different food type until `food >= target_food` or no other safe foods remain.
6. **Additional Direct Helpers**:
   - `resume` / `pause` (`set_paused`), `mine <x> <y> <z>`, `interact <x> <y> <z> [--sneak]`, `place <x> <y> <z> <item_query> [--side 1]`.

---

## Part 2: Local GTNH 2.9.2 Quest Book Reader (`quest_cli.py`)

### 2.1 Discovered Local GTNH 2.9.2 Paths (Default Auto-Discovery + Override Flags)
- Default GTNH instance root fallback:
  `~/.minecraft/versions/GTNH 2.9.2`
  (Configure `GTNH_INSTANCE_DIR` in `.env` or pass `--instance <path>`; automatic search also scans common `.minecraft/versions/GTNH*` paths.)
- Quest Database (BetterQuesting 3.8.x-GTNH split directory format, PLUS fallback support for monolithic `DefaultQuests.json`):
  - `config/betterquesting/DefaultQuests/Quests/**/*.json`
  - `config/betterquesting/DefaultQuests/QuestLines/**/*.json`
  - `config/betterquesting/DefaultQuests/QuestLinesOrder.txt`
- Chinese Localization (`.lang`):
  - `config/txloader/forceload/betterquesting/lang/zh_CN.lang`
  - Keys: `betterquesting.quest.<base64_uuid_without_padding>.name` and `.desc`, `betterquesting.questline.<base64_uuid_without_padding>.name` (convert `%n` to `\n` and strip `§x` Minecraft formatting codes for clean CLI output!).
  - UUID Encoding Rule: `(questIDHigh: int64, questIDLow: int64)` -> 16-byte big-endian signed two's complement -> `base64.urlsafe_b64encode(raw16).decode('ascii')` (matching `UuidConverter.encodeUuid`).

### 2.2 Dual-Mode Quest Progress & Live Inventory Diff
1. **Progress Source Priority**:
   - **Mode 1 — Live Bridge (`GET http://127.0.0.1:17710/quests` + `/state`)**: Primary source when GTNH client is running (essential for **Multiplayer servers** where `QuestProgress.json` only exists on the server and is synced into client `QuestDatabase.INSTANCE`!). Uses `completedIds`, `unlockedIds`, `claimableIds` + live `inventory.slots`.
   - **Mode 2 — Local Save File Fallback (`saves/<World>/betterquesting/QuestProgress.json` or `saves/<World>/betterquesting/QuestProgress/**/*.json`)**: Used automatically when client bridge is offline or `--save <path>` is specified.
2. **Unlock & Mainline Filtering (`python quest_cli.py current`)**:
   - Evaluates prerequisites (`preRequisites:9`, ignoring `IMPLICIT` visual-only prerequisites where `"type:1" == 1`, honoring `questLogic:8` `"AND"` / `"OR"`). When live bridge provides `unlockedIds` & `completedIds`, combine/cross-check so newly unlocked quests are always accurate.
   - By default filters for **Unlocked & Uncompleted Mainline Quests (`isMain:1 == 1`)** ordered by chapter (`QuestLinesOrder.txt`), with `--include-side` to also include side quests, `--chapter <filter>`, `--limit <N>` (default 10), and `--json`.
   - Also provide `python quest_cli.py detail <quest_id>` and `python quest_cli.py search <keyword>`.
   - **Output per Quest**:
     - Quest ID (Base64-URL & numeric ID), Chapter Title (Chinese), Quest Title (Chinese + English), concise description key points.
     - Required Tasks (`retrieval`, `crafting`, `optional_retrieval`, `checkbox`, `hunt`, `fluid`): item registry name (`id`), metadata (`Damage`, `32767` = any meta), `OreDict`, required `Count`, **current player inventory count**, and **exact missing items (`还缺材料`)**!
