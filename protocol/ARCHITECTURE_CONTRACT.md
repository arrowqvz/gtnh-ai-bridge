# GTNH 1.7.10 AI Takeover System — Architecture & API Contract

This document defines the strict 1.7.10 Forge/GTNH client constraints and shared interfaces. Both `client-mod/` and `ai-brain/` MUST adhere to `protocol/schema.json` and the rules below.

---

## 1. Pure Client & Multiplayer Safety Constraints (`client-mod/`)

1. **`@Mod` Declaration & Client Class Isolation**:
   ```java
   @Mod(
       modid = GtnhAiBridgeMod.MODID,
       name = GtnhAiBridgeMod.NAME,
       version = GtnhAiBridgeMod.VERSION,
       acceptableRemoteVersions = "*"
   )
   ```
   *(Note: FML 1.7.10 `@Mod` does not have Forge 1.8's `clientSideOnly` attribute; `acceptableRemoteVersions = "*"` + strict `event.getSide().isClient()` guards + `@SideOnly(Side.CLIENT)` isolation class `ClientBootstrap` achieves 100% client-only behavior and avoids loading `net.minecraft.client.*` classes if ever scanned on a server.)*
   - `MODID = "gtnhaibridge"`
   - Guard initialization with `if (!event.getSide().isClient()) return;` and delegate all `net.minecraft.client.*` / `KeyBinding` / event registration to a `@SideOnly(Side.CLIENT)` helper class `com.gtnh.aibridge.ClientBootstrap`.
   - **NEVER** register `SimpleNetworkWrapper` or send custom `C17PacketCustomPayload` channels.
   - **Gradle Cache Note**: Reuse `GRADLE_USER_HOME=<workspace>\.gradle-home` when running `gradlew.bat` inside sandboxed CLI environments so cached MC 1.7.10 & Zulu JDK 8 toolchains build in seconds.

2. **1.7.10 Dual Event Bus Rule (CRITICAL)**:
   Minecraft Forge 1.7.10 separates FML events and Forge events onto **two distinct buses**:
   - **`FMLCommonHandler.instance().bus().register(handler)`** MUST be used for:
     - `cpw.mods.fml.common.gameevent.TickEvent.ClientTickEvent`
     - `cpw.mods.fml.common.gameevent.InputEvent.KeyInputEvent`
     - `cpw.mods.fml.common.network.FMLNetworkEvent.ClientDisconnectionFromServerEvent`
     - `cpw.mods.fml.common.network.FMLNetworkEvent.ClientConnectedToServerEvent`
   - **`MinecraftForge.EVENT_BUS.register(handler)`** MUST be used for:
     - `net.minecraftforge.client.event.RenderGameOverlayEvent.Text`
     - `net.minecraftforge.event.world.WorldEvent.Unload`

3. **Classpath Library Compatibility in MC 1.7.10 (CRITICAL)**:
   - **Netty Version is `4.0.10.Final`** (bundled in MC 1.7.10):
     - Use `HttpHeaders.Names.CONTENT_TYPE`, `HttpHeaders.Names.CONTENT_LENGTH`, `HttpHeaders.Names.CONNECTION` (do **NOT** use Netty 4.1's `HttpHeaderNames`).
     - Use `SimpleChannelInboundHandler<Object>` with `WebSocketServerHandshakerFactory` on `/ws` so `GET /health`, `GET /state`, and `ws://127.0.0.1:17710/ws` share port `17710` cleanly.
     - Bind **strictly** to `new InetSocketAddress(InetAddress.getByName("127.0.0.1"), port)`. Reject any non-loopback `remoteAddress` as defense-in-depth.
   - **Gson Version is `2.2.4`** (bundled in MC 1.7.10):
     - Use `new JsonParser().parse(jsonText)` (do **NOT** use Gson 2.8.6+ static `JsonParser.parseString(...)`).
     - Use `JsonElement`, `JsonObject`, `JsonArray`, `JsonPrimitive` compatible with Gson 2.2.4.

---

## 2. Core State & Safety Controller (`AiStateController`)

1. **Safe Initial State**:
   - Starts with `paused = true` and `pauseReason = PauseReason.INITIAL_SAFE_DEFAULT`.
2. **Global `F8` Emergency Takeover (Works Even Inside Open GUIs)**:
   - Register `KeyBinding("key.gtnhaibridge.toggle", Keyboard.KEY_F8, "key.categories.gtnhaibridge")` via `ClientRegistry.registerKeyBinding(...)`.
   - Because 1.7.10 `KeyInputEvent` does NOT fire while a `GuiContainer` / `GuiScreen` is open, detect rising-edge `Keyboard.isKeyDown(toggleKey.getKeyCode())` directly inside `ClientTickEvent` (`event.phase == TickEvent.Phase.START`), skipping only when `mc.currentScreen instanceof GuiControls`.
   - Pressing `F8` toggles `paused`:
     - Active -> Paused: `triggerPause(PauseReason.USER_HOTKEY_F8, "Manual F8 emergency takeover", "MANUAL_OVERRIDE_CHANGED")`
     - Paused -> Active: Only allowed if `mc.thePlayer != null && mc.theWorld != null && !mc.thePlayer.isDead && mc.thePlayer.getHealth() > 0.0F`. Sets `paused = false`, `pauseReason = PauseReason.NONE`, broadcasts `MANUAL_OVERRIDE_CHANGED`.
3. **Automatic Safety Pause Guards (Death / Dimension Switch / Disconnect)**:
   In `ClientTickEvent (Phase.START)` and network/world events:
   - **Disconnect / World Exit**:
     - On `ClientDisconnectionFromServerEvent`, OR if `wasInWorld && (mc.thePlayer == null || mc.theWorld == null)`:
       call `triggerPause(PauseReason.DISCONNECTED, "Disconnected from world/server", "SAFETY_AUTO_PAUSED")` and reset `wasInWorld = false`, `lastDimensionId = null`.
   - **Player Death**:
     - When `mc.thePlayer != null` and `(mc.thePlayer.isDead || mc.thePlayer.getHealth() <= 0.0F || mc.currentScreen instanceof GuiGameOver)`:
       if `!wasDead || !paused`, call `triggerPause(PauseReason.PLAYER_DIED, "Player died", "SAFETY_AUTO_PAUSED")` and set `wasDead = true`. Reset `wasDead = false` once player respawns (`!isDead && getHealth() > 0`).
   - **Dimension Change**:
     - Track `Integer lastDimensionId` while `mc.thePlayer != null && mc.theWorld != null`.
     - If `lastDimensionId != null && mc.thePlayer.dimension != lastDimensionId`:
       call `triggerPause(PauseReason.DIMENSION_CHANGED, "Dimension changed: " + lastDimensionId + " -> " + mc.thePlayer.dimension, "SAFETY_AUTO_PAUSED")`.
     - Update `lastDimensionId = mc.thePlayer.dimension`.
4. **Atomic `triggerPause(...)` Behavior**:
   - Sets `paused = true`, updates `pauseReason`.
   - Clears `MainThreadTaskQueue` pending actions and aborts any active multi-tick action immediately.
   - Releases all AI-simulated `KeyBinding`s (`KeyBinding.setKeyBindState(keyCode, false)`) and calls `mc.playerController.resetBlockRemoving()` if `mc.playerController != null`.
   - Pushes JSON event (`type = "event"`) to all active WebSocket sessions.
5. **HUD Overlay**:
   - On `RenderGameOverlayEvent.Text` (when `!mc.gameSettings.showDebugInfo`), append a top-left line to `event.left`:
     - When paused: `"\u00a7a[GTNH-AI] PAUSED (" + pauseReason.name() + ") - Press F8"`
     - When active: `"\u00a76[GTNH-AI] ACTIVE - Press F8 to Takeover"`

---

## 3. MainThreadTaskQueue & Thread Model

- Netty IO threads NEVER access `Minecraft.getMinecraft().theWorld` or `thePlayer` directly.
- `MainThreadTaskQueue` runs on `ClientTickEvent` (`Phase.START`):
  1. Increments monotonically increasing client tick counter.
  2. Executes read-only queries (`ping`, `get_state`, `set_paused`) even when `paused == true`.
  3. Rejects mutating `action` requests with `ok = false, error.code = "AI_PAUSED"` when `paused == true`, or `error.code = "NOT_IN_WORLD"` when `mc.thePlayer == null || mc.theWorld == null`.
  4. Advances at most one active `ITickAction` per tick when `!paused`.

---

## 4. Python Decision Layer (`ai-brain/`)

- Target Python `3.12`.
- Reads configuration from workspace root `.env` (fallback `.env.example` defaults except API key):
  - `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL` (`https://api.deepseek.com`), `DEEPSEEK_MODEL` (`deepseek-chat`)
  - `BRIDGE_WS_URL` (`ws://127.0.0.1:17710/ws`), `BRIDGE_HTTP_URL` (`http://127.0.0.1:17710`)
- Modules:
  - `brain/config.py`: Typed settings loader.
  - `brain/schemas.py`: Pydantic v2 models matching `protocol/schema.json` (`StateSnapshot`, `BridgeRequest`, `BridgeResponse`, `BridgeEvent`, and all atomic action parameter models).
  - `brain/bridge_client.py`: Async `websockets` client supporting request/response correlation by `reqId`, background event listener for `MANUAL_OVERRIDE_CHANGED` / `SAFETY_AUTO_PAUSED`, and HTTP `/health` check.
  - `brain/compressor.py`: Converts verbose `StateSnapshot` into token-efficient Markdown/JSON summary for DeepSeek (highlighting GT5 tool durability, cursor item, open container slots).
  - `brain/planner.py` & `brain/monitor.py`: Closed-loop DeepSeek planner + post-action verification.
  - `scripts/self_check.py`: Offline schema/compressor self-test + optional live bridge `/health` & DeepSeek connectivity check.


---

## 5. Phase 2 — Client-Mod Atomic Action Layer & GTNH Refinements

### 5.1 Error Propagation Enhancement (`ActionFailureException`)
- Add `com.gtnh.aibridge.core.ActionFailureException extends RuntimeException` carrying `(String errorCode, String message)`.
- In `MainThreadTaskQueue`:
  - When `context.createAction(actionName, params)` or `action.tick()` throws `ActionFailureException`, respond with `ok = false` and `error.code = ex.getErrorCode()` (`INVALID_REQUEST`, `ACTION_TIMEOUT`, `EXECUTION_ERROR`, `NOT_IN_WORLD`).
  - When `IllegalArgumentException` is thrown during parameter parsing in `createAction`, map it to `ERROR_INVALID_REQUEST` (`"INVALID_REQUEST"`).

### 5.2 1.7.10 Client Coordinate & Eye-Origin Rule (CRITICAL)
- In Minecraft **1.7.10**, on the client (`EntityClientPlayerMP`), `player.posY` ALREADY includes `player.yOffset` (`1.62F`, eye height), whereas `player.boundingBox.minY` is feet Y!
- NEVER compute eye Y as `player.posY + 1.62` on 1.7.10 client! Always use `Vec3 eye = player.getPosition(1.0F)` (or `Vec3.createVectorHelper(player.posX, player.posY, player.posZ)` adjusted by `player.getEyeHeight() - player.getDefaultEyeHeight()` when sneaking, which is exactly what `EntityPlayer.getPosition(1.0F)` / `mc.entityRenderer.getMouseOver` uses).
- In `WorldScanner.scanNearbyBlocks`, center Y should use `(int) Math.floor(mc.thePlayer.boundingBox.minY)` (fallback `mc.thePlayer.posY`) so scanning is centered around the player's body rather than 1.62 blocks higher.

### 5.3 `WorldScanner` & `AiStateController` Refinements
1. **`AiStateController.releaseSimulatedKeys()`**:
   - Also release `mc.gameSettings.keyBindSprint`!
2. **`WorldScanner` Priority & GTNH Display Names**:
   - Raise `DEFAULT_RADIUS = 5` and `DEFAULT_MAX_BLOCKS = 48` (matching `.env.example`).
   - Resolve accurate metadata-aware `displayName` for GTNH blocks (e.g. `gregtech:gt.blockmachines`, `gregtech:gt.blockores`):
     1. Try `block.getPickBlock(...)` or `Item.getItemFromBlock(block)` with `block.getDamageValue(world, x, y, z)` -> `stack.getDisplayName()` (wrapped in `try/catch`).
     2. Fallback to `block.getLocalizedName()`.
   - Sort scanned blocks by **`(priorityTier ASC, dist ASC)`** before truncating to `clampedMax`:
     - **Tier 0 (Interactive / Functional)**: `world.getTileEntity(x, y, z) != null` OR registry ID / displayName contains interactive keywords (`crafting_table`, `workbench`, `chest`, `furnace`, `machine`, `gregtech:`, `gt.block`, `ore`, `anvil`, `bed`, `hopper`, `barrel`, `crate`, `tank`, `hatch`, `bus`, `cable`, `pipe`, `ic2:`, `appliedenergistics2:`, `enderio:`, `thermalexpansion:`, `railcraft:`).
     - **Tier 1 (Non-terrain other)**: Planks, torches, crops, ladders, fluids, etc.
     - **Tier 2 (Mundane terrain)**: `stone`, `dirt`, `grass`, `cobblestone`, `gravel`, `sand`, `netherrack`, `bedrock`, `leaves`, `tallgrass`.

### 5.4 Exact Wire Default Semantics (Aligned with Python `ActionParams.to_params(exclude_defaults=True)`)
Python `ai-brain` omits fields equal to their default values when serializing `params`. Java actions MUST apply these exact defaults when fields are absent:

1. **`look_at` (`LookAction`)**:
   - `pos`: `[x, y, z]` (if all 3 JSON numbers are integral / have no fractional part, e.g. `[12, 64, -4]` from `BlockInfo.pos`, target block center `(x + 0.5, y + 0.5, z + 0.5)`; if fractional floats are given, use as-is) OR explicit `yaw` + `pitch` (both required when `pos` is absent; `pitch` clamped to `[-90, 90]`).
   - `exact`: boolean, default **`false`**.
   - `speedDegPerTick`: float, default **`25.0F`** (smoothly interpolates yaw via `MathHelper.wrapAngleTo180_float` and pitch each tick when `!exact`, updates `rotationYawHead`, and calls `mc.entityRenderer.getMouseOver(1.0F)`).
2. **`move_step` (`MoveAction`)**:
   - `direction`: `"forward" | "back" | "left" | "right" | "jump" | "sneak" | "sprint"` OR `dx` / `dz` (`[-10..10]` world-space vector).
   - `ticks`: int, default **`10`** (`1..200`).
   - `sprint`: boolean, default **`false`**.
   - `sneak`: boolean, default **`false`**.
   - Always releases all pressed `KeyBinding`s on finish and in `abort()`.
3. **`select_hotbar` (`SelectHotbarAction`)**:
   - `slot`: int (`0..8`, required). Sets `player.inventory.currentItem = slot` and calls `mc.playerController.updateController()`.
4. **`mine_block` (`MineBlockAction`)**:
   - `pos`: optional `[x, y, z]` (defaults to current `mc.objectMouseOver` block hit; fails with `EXECUTION_ERROR` if crosshair is not hitting a block).
   - `maxTicks`: int, default **`200`** (`1..72000`).
   - `expectedBlock`: optional string (fails fast with `EXECUTION_ERROR` if target block ID does not match).
   - Checks reach distance (`mc.playerController.getBlockReachDistance()`); a target beyond `reach + 0.5` fails with `OUT_OF_REACH` in the constructor **and** on every tick (the player can walk away). The head is re-aimed at the block centre **every** tick, then `clickBlock` (once) and `onPlayerDamageBlock` + `swingItem` are issued.
   - **1.1.0 instant break detection**: the initial registry id and the initial `Material.isReplaceable()` state are recorded. The target is re-validated at the start of every tick and immediately after the damage calls of the same tick (before the `maxTicks` budget): air, a newly replaceable block (only when it was not replaceable before) or a changed block id finish the action with `broken = true` in that very tick. The `redstone_ore` ↔ `lit_redstone_ore` transition is explicitly tolerated. Every exit path (broken, `maxTicks`, `OUT_OF_REACH`, throwable, `abort`) calls `resetBlockRemoving()` and releases `ATTACK` / `USE_ITEM`. If still unbroken at `maxTicks`, throws `ActionFailureException("ACTION_TIMEOUT", ...)`.
5. **`interact_block` (`InteractBlockAction`)**:
   - `pos`: optional `[x, y, z]` (defaults to current `mc.objectMouseOver` block hit).
   - `side`: optional int `0..5` (defaults to `objectMouseOver.sideHit` if hitting `pos`, otherwise best visible face toward player eye).
   - `sneak`: boolean, default **`false`** (if `true`, presses `keyBindSneak` 1 tick prior to `onPlayerRightClick` and releases on completion/abort so GTNH shift-right-click wrench/cover interactions work reliably).
   - A target beyond `reach + 0.5` fails with `OUT_OF_REACH` (1.1.0), i.e. the same code `mine_block` uses.
   - Before `onPlayerRightClick` the head is always rotated (`setRotation`) so the crosshair ray passes through the centre of the requested face: directional GTNH machines (furnace / GT machine casings) read `player.rotationYaw` on the **server** when the right-click packet arrives, so without this alignment they would face the previous heading (and an anti-cheat would see an implausible rotation).
   - `swingItem()` is called when `onPlayerRightClick` returns `true`, mirroring `Minecraft.clickMouse()`; a rejected click never swings.

6. **`use_item` (`UseItemAction`)**:
   - `ticks`: int, default **`1`** (`1..200`).
   - `release`: boolean, default **`true`**.
   - Calls `sendUseItem` / holds `keyBindUseItem` for `ticks` ticks (supporting multi-tick food eating in GTNH), then releases & calls `onStoppedUsingItem` if `release == true`.
7. **`window_click` (`WindowClickAction`)**:
   - `slot`: int (required, `-999` or `0..containerSlots.size()-1`).
   - `button`: int, default **`0`** (`0..8`: `0..2` mouse buttons, `0..8` hotbar swap indices when `mode == 2`).
   - `mode`: int, default **`0`** (`0..6`).
   - `windowId`: optional int (if present and mismatches open `GuiContainer.inventorySlots.windowId`, fail with `EXECUTION_ERROR`).
   - Missing open `GuiContainer` and an out-of-range `slot` also fail with `EXECUTION_ERROR` (state problem, not a malformed request); malformed/absent fields are `INVALID_REQUEST`.
   - Executes `mc.playerController.windowClick(activeWindowId, slot, button, mode, mc.thePlayer)` and returns `windowId`, `slot`, `button`, `mode`, `cursorItem`, `slotItem` in `resultData` (the post-click cursor / slot stacks as `ItemInfo`, JSON `null` when empty, `slotItem` is `null` for the `-999` drop click).
8. **`window_click_batch` (`WindowClickBatchAction`)**:
   - `clicks`: required non-empty array of `window_click` objects (`slot`, `button=0`, `mode=0`, `windowId?`).
   - `delayTicks`: int, default **`1`** (`0..20`) — waits `delayTicks` client ticks between consecutive clicks to prevent 1.7.10 multiplayer container transaction desync during GTNH tool-durability crafting.
   - `closeWhenDone`: boolean, default **`false`** (if `true`, closes screen after final click).
   - If the container GUI disappears or its `windowId` changes mid-batch the action fails with `EXECUTION_ERROR` (no click is sent into a stale/foreign container). `resultData` reports `windowId`, `requestedClicks`, `clicksPerformed`, `delayTicks`, `closeWhenDone`, `guiClosed`, `ticks` and a per-click `clicks` array with `windowId`/`slot`/`button`/`mode`/`cursorItem`/`slotItem`.
9. **`close_gui` (`CloseGuiAction`)**:
   - `windowId`: optional int (if present and mismatches open `GuiContainer`, fail with `EXECUTION_ERROR`). Calls `mc.thePlayer.closeScreen()`.
   - Idempotent: when no GUI is open any more the action succeeds without touching the game. `closeGui()` prefers `mc.thePlayer.closeScreen()` (sends `C0DPacketCloseWindow`, clears the cursor stack, resets `openContainer` and closes the screen through `EntityPlayerSP.closeScreen()`) and falls back to `mc.displayGuiScreen(null)`.

---

## 6. 1.1.0 — Timeout Recovery, Perception Expansion & Quests

### 6.1 No More "Timeout Occupies The Slot"
- `ClientBootstrap.REQUEST_TIMEOUT_MILLIS = 65000L`, `AiRequestRouter.DEFAULT_TIMEOUT_MILLIS = 30000L` (the explicit
  `timeoutMillis` constructor is kept).
- `MainThreadTaskQueue` observes `activeRequest != null && activeRequest.isCancelled()` at the **start** of `tick()`, in
  `advanceActiveAction()` and in `handleAction()`. When it fires, the slot is cleared synchronously, then
  `action.abort()` (action level cleanup) and `Context.stopAll()` (`playerController.resetBlockRemoving()` + releasing
  every simulated key binding) run. An abandoned action can therefore never keep the single action slot pinned.
- `handleAction` also honours `params.preempt = true`: the running action is aborted safely (`ACTION_ABORTED` to its
  caller) and the new action is accepted.

### 6.2 `OUT_OF_REACH`
- `ActionFailureException.OUT_OF_REACH` / `outOfReach(...)` and `MainThreadTaskQueue.ERROR_OUT_OF_REACH` are part of the
  `schema.json` error enum.
- `mine_block` (constructor and every tick, `> reach + 0.5`) and `interact_block` report `OUT_OF_REACH`.
- `ActionHost.isReplaceableBlock(x, y, z)` returns `world.getBlock(x, y, z).getMaterial().isReplaceable()`.

### 6.3 Perception (`get_state`)
- `get_state` may carry `params.radius` / `params.maxBlocks`; `MainThreadTaskQueue.Context` exposes the default method
  `buildStateSnapshot(long tick, JsonObject params)`.
- `WorldScanner`: `DEFAULT_RADIUS = 8`, `MAX_RADIUS = 32`, `DEFAULT_MAX_BLOCKS = 64`, `MAX_BLOCKS = 256`; every block
  entry carries `isWood` (`Block.isWood`) and `solid` (`Material.blocksMovement()`); `nearbyDrops` (`EntityItem`, 16
  blocks: `entityId`, `pos`, `dist`, `item`) and `nearbyHostiles` (`IMob`, 16 blocks: `entityId`, `name`, `pos`, `dist`,
  `health`) are added to the `StateSnapshot`.
- `BlockClassifier`: wood / logs (`minecraft:log`, `minecraft:log2`, any `*log*` name, `rubwood`, `Block.isWood`) are
  `TIER_OTHER = 1` instead of terrain.
- `PlayerStateScanner`: `hurtTime`, `worldTime` (`player.worldObj.getWorldTime() % 24000`).
- `InventoryScanner.itemToJson`: `isFood` (`getItem() instanceof ItemFood`) and `foodHeal`.

### 6.4 Quests
- `com.gtnh.aibridge.core.QuestProgressScanner` (`@SideOnly(Side.CLIENT)`) reads BetterQuesting **only** through
  reflection: `betterquesting.api.api.QuestingAPI.getQuestingUUID(player)`,
  `betterquesting.questing.QuestDatabase.INSTANCE` (`Map<UUID, IQuest>`), `IQuest.isComplete/isUnlocked/canClaim` and
  `betterquesting.api.utils.UuidConverter.encodeUuid`. Any failure (mod absent, API renamed, database not initialised)
  degrades to `available = false` with a `reason`.
- Wire surface: read only command `get_quests` (answered while paused, like `ping` / `get_state`) and `GET /quests`.

---

## 7. 1.2.0 — Unfocused Mining Fix, Framebuffer Screenshot & Storage Ownership

### 7.1 Dual-Phase Mining Protection (`MiningStateGuard`)
- In 1.7.10 `Minecraft.runTick()`, `func_147115_a(currentScreen == null && keyBindAttack.getIsKeyPressed() && inGameHasFocus)` calls `playerController.resetBlockRemoving()` every tick whenever `currentScreen == null` and either the physical mouse button is unpressed or `!inGameHasFocus`, sending `C07PacketPlayerDigging(1, ABORT)` and zeroing `curBlockDamageMP`.
- `AiStateController` now runs dual-phase on `ClientTickEvent`:
  1. `Phase.START`: `MiningStateGuard.shieldBeforeVanillaTick(mc.playerController)` snapshots `PlayerControllerMP` breaking fields (supporting both SRG `field_78778_j`/`field_78770_f` and MCP `isHittingBlock`/`curBlockDamageMP`) and sets `isHittingBlock = false` so `func_147115_a(false)` sends zero abort packets. Also holds `gameSettings.pauseOnLostFocus = false` in memory while `ACTIVE` (restoring on `PAUSED`).
  2. `Phase.END`: `MiningStateGuard.restoreAfterVanillaTick(mc.playerController)` restores accumulated progress before `MainThreadTaskQueue.tick()` advances `MineBlockAction` (`onPlayerDamageBlock` + `addBlockHitEffects` + `swingItem`).

### 7.2 Native Framebuffer Screenshot (`FramebufferCapturer` + `ScreenshotAction`)
- Scheduled by `action: "screenshot"` (or `GET /screenshot`) and fulfilled on `TickEvent.RenderTickEvent (Phase.END)` on the GL-owning client thread from `mc.getFramebuffer()` (`glGetTexImage` / `glReadPixels`), vertically flipped, bilinearly downscaled (`maxDimension = 1280` default), and atomically written as PNG to `ai-brain/runtime/latest_view.png`.
- Allowed even while `PAUSED` and outside a world so unknown GTNH GUIs and menu screens can always be inspected visually.

### 7.3 Extended World & Container Perception
- `WorldScanner`: `MAX_BLOCKS = 1024`, optional `get_state` parameter `onlyWood = true`, and `TileEntitySign` text export (`signText`).
- `InventoryScanner.scanOpenGui`: exports `screenClass` for non-container screens plus `slotIndex` and `isPlayerInventory` (`slot.inventory == player.inventory`) on every `ContainerSlot` so chest/machine transfers never confuse storage slots with player inventory slots.

---

## 8. Ongoing GitHub Repository & Release Maintenance Convention

Whenever this project reaches a new milestone or completes significant capability upgrades, bug fixes, or performance improvements, the maintaining agent MUST keep the public GitHub repository and Releases synchronized:

1. **Bump Semantic Version** consistently across:
   - `client-mod/gradle.properties` & `client-mod/build.gradle`
   - `client-mod/src/main/java/com/gtnh/aibridge/GtnhAiBridgeMod.java` (`VERSION`)
   - `protocol/schema.json`
2. **Verify & Rebuild Production Artifacts**:
   - Run `client-mod` unit tests and reobfuscated build (`gradlew.bat test build` / `reobfJar`), producing `client-mod/build/libs/gtnh-ai-bridge-client-<ver>.jar`.
   - Run full Python test suite (`pytest ai-brain/tests -q`).
   - Update local GTNH `mods/` deployment if applicable.
3. **Privacy & Hygiene Audit**:
   - Ensure `.env`, `AGENT_MEMORY.md`, `ai-brain/runtime/`, local absolute paths, private server addresses, and API keys are never committed.
4. **Git Commit, Tag & GitHub Release**:
   - Commit clean changes (`git commit`) and push (`git push origin main`).
   - Tag `v<ver>` and create a corresponding GitHub Release with concise release notes.
   - Attach **ONLY** the reobfuscated production JAR (`client-mod/build/libs/gtnh-ai-bridge-client-<ver>.jar`). **NEVER** upload `-dev.jar`.

---

## 9. 1.3.0 — Control-Layer Convergence, Ore Anti-Flooding, Fresh Screenshots & Triggers

1. **Architecture Separation (`SKILL.md` vs `quest_cli.py` / `PLAY_PROTOCOL.md`)**:
   - The Java bridge and `ai-brain/skills_cli.py` stay focused strictly on deterministic control, perception, pathing, tool matching, container/GUI input, and safety guards; BetterQuesting strategy and progression loops live independently in `quest_cli.py` and `PLAY_PROTOCOL.md`.
2. **`WorldScanner` Ore Quota, Walking Envelope & `blockFilter`**:
   - Added `WorldScanner.selectCandidates(...)` with `DEFAULT_ORE_QUOTA = 24`, reserving the player's local `±4` walking ground envelope and prioritizing non-ore interactive blocks & surface resources (`gravel`, `clay`, `water`, Pam's `garden`, crops, `wood`) ahead of underground ore veins (`gregtech:gt.blockores*`).
   - `get_state` supports optional `blockFilter` (comma/space tokens) and `oreQuota`, and `StateSnapshot` emits `nearbyBlocksTruncated` and `nearbyBlocksTotalFound` plus `harvestTool` / `harvestLevel` per block.
3. **`FramebufferCapturer` Fresh-Frame Barrier & Hash Telemetry**:
   - Tracks monotonic `renderFrameCounter` and `captureSequence`, waits for `currentFrame > enqueuedAtRenderFrame`, resets GL pixel store state (`GL_PACK_ROW_LENGTH = 0`, `GL_PACK_SKIP_PIXELS = 0`, `GL_PACK_SKIP_ROWS = 0`, `GL_PACK_ALIGNMENT = 1`), calls `GL11.glFinish()` before texture/pixel readback, and emits `frameSeq`, `renderFrame`, `sha256`, and `identicalToPrevious`. HTTP `sendJson` sets `Cache-Control: no-store`.
4. **`InventoryScanner` Extended Perception**:
   - Exports Forge `toolClasses` & `harvestLevels` on `ItemInfo`, plus `heldItem`, `offhandItem` (reflective GTNH Backhand support), and 4-slot `armor` array on `inventory`.
5. **New Actions (`gui_click`, `attack_entity`, `quest_action`) & In-Game `/ai` Command**:
   - Registered pure client-side `/ai` command (`AiBridgeClientCommand` on `ClientCommandHandler`), queuing triggers exposed via `IN_GAME_TRIGGER` events, `get_triggers` / `ack_triggers`, `GET /triggers`, and `GET /help`.
   - Added `GuiClickAction`, `AttackEntityAction`, and `QuestAction` (`QuestActionHelper` via reflection for `NetTaskCheckbox` / `NetQuestAction`).

---

## 10. 1.3.1 — Water-Escape, `window_click` Hotbar Swap, 3D A*, Tinkers / Spice of Life & Graded Safety

1. **`window_click` `button` Range `[0..8]` (`WindowClickSpec`)**:
   - Relaxed `WindowClickSpec.MAX_BUTTON` from `2` to `8` (matching `WindowClickParams` in Python) so `mode == 2` hotbar swaps into slots `3..8` succeed cleanly.
2. **Simultaneous Jump + Forward & Swim Telemetry (`MoveAction` / `PlayerStateScanner`)**:
   - `move_step` supports boolean `jump` alongside directional movement and automatically holds `JUMP` in `inWater` unless sneaking. `PlayerInfo` exports `inWater` and `air`.
3. **Tinkers' Construct & Spice of Life Perception (`ItemNbtInspector` / `InventoryScanner`)**:
   - Exports `InfiTool` fields (`tinkersHarvestLevel`, `tinkersToolLevel`, `tinkersToolXp`, `tinkersModifiers`, `tinkersBroken`), Spice of Life lunchbag/lunchbox contents (`isFoodContainer`, `lunchbagContents`, `isFood`), and `openGui.guiMeta` (`stationKind`, `isTinkersGui`, slot breakdown).
4. **`skills_cli.py` 3D Navigation, Local Unstuck, Dynamic Stations & Graded Guard**:
   - True 3D `(x, y, z)` ±1 A*, non-colliding plant passability, independent `radius=4` local terrain snapshot on block/hazard/unstuck, water-edge low-value drop skip, dynamic station discovery, SoL lunchbag cooldown eating, and non-lethal minor-scrape tolerance in `_guard`.

---

## 11. 1.3.2 — Underground Anti-Truncation, ModularUI Slot Ownership, Controlled `send_chat` & NEI `get_recipes`

1. **Underground Immediate-Shell Anti-Truncation (`WorldScanner` + `AiStateController`)**:
   - `get_state` accepts optional `params.yRadius` (`<= 0` defaults to `radius`) so `goto` can query wide XZ envelopes (`radius=5, yRadius=3, maxBlocks=1024`) without wasting budget on deep ceiling/floor rock.
   - `WorldScanner.selectCandidates(...)` adds a Tier-0 `IMMEDIATE_SHELL_RADIUS = 2` (`|dx|<=2, |dz|<=2, y in [cy-2..cy+3]`) preserving all nearby solid and ore blocks around head/feet/front first so dense underground stone/ore veins never truncate nearby blocks or create false cliffs.
2. **ModularUI 1 / 2 Slot Ownership (`SlotOwnershipInspector` + `InventoryScanner`)**:
   - `isPlayerInventory` resolves across Vanilla `Slot.inventory`, `Slot.isSlotInInventory(...)`, ModularUI 1 (`BaseSlot` / `SlotItemHandler` / `PlayerMainInvWrapper`), and ModularUI 2 (`ModularSlot.isPlayerSlot` / `PlayerMainInvWrapper`).
   - Container slot entries also expose `isPhantom` and optional `slotGroup`, preventing chest/machine skills from interacting with ModularUI ghost filter slots.
3. **Controlled Chat / Slash Commands (`send_chat` / `SendChatAction`)**:
   - Required `message` (`1..100` chars, trimmed, rejects ASCII control chars and `\u00a7`), denylists admin/destructive commands (`/ai`, `/op`, `/kill`, `/clear`, `/gamemode`, `/give`, `/setblock`, `/delhome`, etc.), and enforces `800ms` rate-limit. Routes client commands first via `ClientCommandHandler`, then `thePlayer.sendChatMessage(...)`.
4. **NEI Recipe Lookup (`get_recipes` / `GET /recipes` / `NeiRecipeScanner`)**:
   - Read-only command accepted while `PAUSED`, reflectively querying NEI `ItemList` / `GuiCraftingRecipe` / `GuiUsageRecipe` (with `CraftingManager` / `FurnaceRecipes` fallback) and emitting structured `outputs`, `ingredients` (with `gridSlot 1..9` & `alternatives`), `others`, and `gridSpec` (`1=...,2=...`).
   - Hard agent rule: **Always query NEI (`skills_cli.py recipe <query>`) before crafting unfamiliar recipes; never trial-and-error in a crafting table.**


## 12. 1.4.0 Extensions (Intro, Chat/Wakewords, Flight, Travel Staff, AE2 & OpenComputers)

1. **Mod Built-in Intro (`GET /intro`, `cmd: "get_intro"`, `/gtnhai intro`)**:
   - Returns structured JSON (or Markdown via `GET /intro?format=text`) describing all endpoints, atomic actions, parameters, prohibitions, and tips.
   - `/gtnhai` and `/ai` client commands both support `intro`, `wakeword <add|remove|list>`, `status`, `pause`, `resume`, `help`, `clear`, and `<task>`.
2. **Client Chat Ring Buffer & Multi-Wakeword Config (`GET /chat`, `GET /wakewords`, `CHAT_MESSAGE`, `WAKEWORD_TRIGGERED`)**:
   - Subscribes to `ClientChatReceivedEvent`, stores recent messages in a bounded ring buffer (`ChatHistoryBuffer`), strips `§` formatting codes, parses senders, and pushes real-time `CHAT_MESSAGE` events over WebSocket.
   - `WakewordConfigStore` persists multiple custom wakewords in UTF-8 `<config>/gtnhaibridge.json`, ignores `[GTNH-AI]` self-messages, and emits `WAKEWORD_TRIGGERED` + queues a `"wakeword"` trigger without auto-resuming control (external Agent decides whether to take over).
3. **Flight Control & 3D Flight Navigation (`allowFlying` / `isFlying` / `set_flight`)**:
   - `PlayerInfo` exports `allowFlying`, `isFlying`, `flySpeed`.
   - `set_flight` toggles `player.capabilities.isFlying` and dispatches vanilla `player.sendPlayerAbilities()` (zero custom network packets) with optional `liftTicks` on takeoff.
4. **EnderIO Staff of Traveling (`energyStored`, `maxEnergyStored`, `isTravelStaff`, `use_item.sneak`)**:
   - `ItemInfo` exports RF/EU energy (`IEnergyContainerItem` / NBT `Energy` / `GT.ItemCharge`) and `isTravelStaff` for `EnderIO:itemTravelStaff`.
   - `use_item` supports `sneak: boolean` so `sneak=true` triggers `doBlink` and `sneak=false` triggers Travel Anchor teleportation.
5. **Pure-Client AE2 & OpenComputers Inspection and Control (`guiMeta.ae2`, `guiMeta.oc`, `oc_input`)**:
   - `Ae2GuiInspector` reflectively reads ME Terminal / Crafting Terminal / Pattern Terminal (`repo.view`, `searchField`, `monitorableSlots`), `GuiCraftConfirm` (`storage`, `pending`, `missing` materials, CPU bytes/errors), and `GuiCraftingCPU` / `GuiCraftingStatus` entries, while `SlotOwnershipInspector` marks AE2 `SlotFake*` / `SlotPatternTerm` as `isPhantom=true`.
   - `OcGuiInspector` reads non-container `li.cil.oc.client.gui.Screen` `TextBuffer` lines and `Case` power status; `oc_input` injects clipboard text, Enter, Ctrl+C, or raw key codes via OC's client `TextBuffer` API and returns updated screen lines after `waitTicks`.
