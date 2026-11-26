# Building `client-mod`

Pure client-side Minecraft 1.7.10 / Forge mod built with the GTNH
[RetroFuturaGradle](https://github.com/GTNewHorizons/RetroFuturaGradle) plugin (`1.4.9`).

| Component | Version |
| --- | --- |
| Gradle (wrapper) | 8.0 (`gradle/wrapper/gradle-wrapper.properties`) |
| Gradle daemon JVM | local Java 17 (`JAVA_HOME` / `PATH`) |
| Compile / run toolchain | Java 8, auto-resolved by `foojay-resolver-convention` (`Azul Zulu 8`) |
| Minecraft / Forge | `1.7.10` / `10.13.4.1614` |
| Bytecode target | Java 8 — class file major version `52` |

## Build

```bat
:: from this directory
gradlew.bat build
```

The resulting mod jar is `build/libs/gtnh-ai-bridge-client-1.1.0.jar`
(the `-dev.jar` is the same classes without reobfuscation).

### Sandboxed / restricted environments

When `%USERPROFILE%\.gradle` is not writable (e.g. inside the agent sandbox), point
`GRADLE_USER_HOME` at a directory inside the workspace **before** calling the wrapper:

```bat
set GRADLE_USER_HOME=<workspace>\.gradle-home
gradlew.bat build
```

`.gradle-home/` is git-ignored and caches the Gradle 8.0 distribution, the dependency
cache and the auto-provisioned Azul Zulu JDK 8/17 toolchains. Its
`.gradle-home/gradle.properties` only contains the machine-local proxy settings that
Gradle does not read from `HTTP_PROXY` / `HTTPS_PROXY`.

## Verify the Java 8 bytecode

```powershell
Add-Type -AssemblyName System.IO.Compression.FileSystem
$z = [System.IO.Compression.ZipFile]::OpenRead("build\libs\gtnh-ai-bridge-client-1.1.0.jar")
$e = $z.Entries | Where-Object { $_.FullName -like "*.class" } | Select-Object -First 1
$ms = New-Object System.IO.MemoryStream; $e.Open().CopyTo($ms); $b = $ms.ToArray()
"major = " + (([int]$b[6] * 256) + [int]$b[7])   # 52 == Java 8
$z.Dispose()
```

## Client-side only notes

The contract asks for `@Mod(clientSideOnly = true, acceptableRemoteVersions = "*")`.
FML for **Minecraft 1.7.10 has no `clientSideOnly` attribute** (it only exists from FML
1.8 onwards — see `javap cpw.mods.fml.common.Mod` on the 1.7.10 Forge jar), so the
attribute cannot be compiled against here. The equivalent 1.7.10 guarantees are:

* `acceptableRemoteVersions = "*"` — a server without the mod never rejects the client;
* every lifecycle handler returns immediately when the side is not `Side.CLIENT`;
* **no** `SimpleNetworkWrapper` / `C17PacketCustomPayload` channel is ever registered —
  the bridge only ever talks to `127.0.0.1:17710` over plain loopback HTTP/WebSocket.

## Phase 2 action layer (`com.gtnh.aibridge.action`)

The nine atomic actions of `ARCHITECTURE_CONTRACT.md` §5.4.1 – §5.4.9 are implemented
and registered in `ActionRegistry` (`ClientBootstrap.init()` installs it as the
`ActionFactory` of the `AiStateController`):

| Wire name | Class | Notes |
| --- | --- | --- |
| `look_at` | `LookAction` | `exact = false`, `speedDegPerTick = 25.0`; integral `pos` means the block centre |
| `move_step` | `MoveAction` | `ticks = 10`, `sprint = false`, `sneak = false`; releases every key on finish/abort |
| `select_hotbar` | `SelectHotbarAction` | `slot` 0..8 + `updateController()` |
| `mine_block` | `MineBlockAction` | `maxTicks = 200`; `ACTION_TIMEOUT` + `resetBlockRemoving()` on exhaustion |
| `interact_block` | `InteractBlockAction` | `sneak = false`; one tick of sneak lead, aim at the face centre before `onPlayerRightClick`, `swingItem()` on an accepted click |
| `use_item` | `UseItemAction` | `ticks = 1`, `release = true`; multi tick food eating |
| `window_click` | `WindowClickAction` | `slot` required (`-999` or `0..slotCount-1`), `button = 0`, `mode = 0`, optional `windowId` |
| `window_click_batch` | `WindowClickBatchAction` | `clicks` non-empty, `delayTicks = 1` (`0..20` idle ticks between clicks), `closeWhenDone = false` |
| `close_gui` | `CloseGuiAction` | optional `windowId`, idempotent close |

The actions never import `net.minecraft.*`; they talk to `ActionHost`, whose only
implementation is `MinecraftActionHost` (1.7.10 eye origin via
`player.getPosition(1.0F)`, see §5.2). `ActionHost` also exposes the container surface
used by §5.4.7 – §5.4.9: `isGuiOpen()`, `isGuiContainerOpen()`, `currentWindowId()`,
`containerSlotCount()`, `windowClick(...)`, `cursorItemJson()`, `containerSlotItemJson(slot)`
and `closeGui()` (all reusable, null safe, built on `InventoryScanner.itemToJson`). That
keeps the parsing rules, the error code mapping and the multi tick state machines unit
testable:

```bat
gradlew.bat test
```

The test suite covers every action, the full `ActionRegistry` routing (all nine names,
unknown names return `null` → `EXECUTION_ERROR`) and a GTNH multi step crafting sequence in
which an iron hammer stays in the crafting grid and is finally recovered.

`ActionParams` mirrors the Python `to_params(exclude_defaults=True)` semantics, i.e.
every absent field resolves to the documented default, and an invalid value raises
`IllegalArgumentException` → `error.code = "INVALID_REQUEST"`. Failures raised by an
action itself use `ActionFailureException` (codes `INVALID_REQUEST`,
`ACTION_TIMEOUT`, `OUT_OF_REACH`, `EXECUTION_ERROR`, `NOT_IN_WORLD`, …), which
`MainThreadTaskQueue` forwards verbatim (§5.1).

## 1.1.0 hardening (`OUT_OF_REACH`, instant break, perception, quests)

* **Timeout budget / no more "timeout occupies the slot" deadlock.**
  `ClientBootstrap.REQUEST_TIMEOUT_MILLIS` is `65000`, `AiRequestRouter.DEFAULT_TIMEOUT_MILLIS`
  is `30000` (the `timeoutMillis` constructor is kept for compatibility).
  `MainThreadTaskQueue` observes a cancelled `activeRequest` at the start of
  `tick()`, inside `advanceActiveAction()` and inside `handleAction()` and then
  synchronously clears the slot, calls `action.abort()` and `Context.stopAll()`
  (reset block removing + release every simulated key). A request with
  `params.preempt = true` may additionally take the slot over from a running action.
* **`OUT_OF_REACH`.** `ActionFailureException.outOfReach(...)` and
  `MainThreadTaskQueue.ERROR_OUT_OF_REACH` live in the `schema.json` error enum;
  `mine_block` (constructor + per tick, `> reach + 0.5`) and `interact_block` report it.
* **Instant break detection.** `mine_block` remembers the initial block id and
  `Material.isReplaceable()` state, re-aims every tick and finishes with
  `broken = true` in the very tick the target turns into air / a replaceable block /
  a different block id (the `redstone_ore` ↔ `lit_redstone_ore` pair is tolerated).
  Every exit path (broken, `maxTicks`, `OUT_OF_REACH`, throwable, `abort`) calls
  `resetBlockRemoving()` and releases `ATTACK` / `USE_ITEM`.
* **Perception.** `WorldScanner` defaults are `radius = 8` (`MAX_RADIUS = 32`) and
  `maxBlocks = 64` (`MAX_BLOCKS = 256`), driven by `get_state` `params.radius` /
  `params.maxBlocks`; every block entry carries `isWood` / `solid`; wood and logs are
  `TIER_OTHER` in `BlockClassifier`; `nearbyDrops` (`EntityItem`) and `nearbyHostiles`
  (`IMob`) cover 16 blocks. `PlayerStateScanner` adds `hurtTime` / `worldTime`,
  `InventoryScanner` adds `isFood` / `foodHeal`.
* **Quests.** `QuestProgressScanner` reads BetterQuesting purely by reflection
  (`QuestingAPI.getQuestingUUID`, `QuestDatabase.INSTANCE`, `IQuest.isComplete /
  isUnlocked / canClaim`, `UuidConverter.encodeUuid`) and degrades to
  `available = false`. Wire surface: read only command `get_quests` (answered while
  paused) and `GET /quests`.

### Tests

```bat
gradlew.bat --offline clean test build
```

`MainThreadTaskQueueRecoveryTest` covers the cancelled-request recovery and the
`preempt` path, `MineBlockActionTest` / `InteractBlockActionTest` cover `OUT_OF_REACH`
and the instant break rules, `BlockClassifierTest` the wood tiering,
`WorldScannerLimitsTest` the new scan limits, `QuestProgressScannerTest` the reflection
scanner (against `betterquesting.*` test-only stubs in `src/test/java`) and
`TimeoutBudgetTest` the raised timeout budget.
