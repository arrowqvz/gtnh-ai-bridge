package com.gtnh.aibridge.core;

import java.util.ArrayDeque;
import java.util.Deque;
import java.util.Iterator;
import java.util.concurrent.atomic.AtomicLong;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import org.lwjgl.input.Keyboard;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;

import cpw.mods.fml.common.FMLCommonHandler;
import cpw.mods.fml.common.eventhandler.SubscribeEvent;
import cpw.mods.fml.common.gameevent.TickEvent;
import cpw.mods.fml.common.network.FMLNetworkEvent;
import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiControls;
import net.minecraft.client.gui.GuiGameOver;
import net.minecraft.client.gui.GuiIngameMenu;
import net.minecraft.client.settings.KeyBinding;
import net.minecraft.entity.player.EntityPlayer;
import net.minecraft.world.World;
import net.minecraftforge.client.event.ClientChatReceivedEvent;
import net.minecraftforge.client.event.RenderGameOverlayEvent;
import net.minecraftforge.common.MinecraftForge;
import net.minecraftforge.event.world.WorldEvent;

/**
 * Safety controller of the AI takeover bridge.
 *
 * <p>
 * Responsibilities, as mandated by {@code protocol/ARCHITECTURE_CONTRACT.md} §2:
 * </p>
 * <ul>
 * <li>Starts in the safe {@link PauseReason#INITIAL_SAFE_DEFAULT} paused state.</li>
 * <li>Implements the global <strong>F8</strong> emergency takeover. Because 1.7.10 {@code InputEvent.KeyInputEvent}
 * never fires while a {@code GuiScreen}/{@code GuiContainer} is open (chest, crafting table, ...), the rising edge of
 * {@link Keyboard#isKeyDown(int)} is evaluated directly inside {@code TickEvent.ClientTickEvent} ({@code Phase.START}).
 * Only the {@link GuiControls} key binding screen is skipped, so F8 can still be re-bound.</li>
 * <li>Automatically pauses on player death, dimension change, world unload and disconnect; every transition clears the
 * task queue, aborts the running action, releases all simulated key bindings, resets block breaking and broadcasts
 * {@code SAFETY_AUTO_PAUSED} / {@code MANUAL_OVERRIDE_CHANGED} to every WebSocket client.</li>
 * <li>Owns the {@link MainThreadTaskQueue} that executes bridge requests on the client thread.</li>
 * <li>Draws the top-left status HUD on {@code RenderGameOverlayEvent.Text}.</li>
 * </ul>
 *
 * <p>
 * The instance is registered on <strong>both</strong> 1.7.10 event buses: {@code FMLCommonHandler.instance().bus()} for
 * the {@code cpw.mods.fml.*} game events and {@code MinecraftForge.EVENT_BUS} for the {@code net.minecraftforge.*}
 * events.
 * </p>
 */
@SideOnly(Side.CLIENT)
public final class AiStateController implements MainThreadTaskQueue.Context {

    /** Log4j logger shared with the mod entry point. */
    private static final Logger LOGGER = LogManager.getLogger("gtnhaibridge");

    /** Default emergency takeover key (F8). */
    public static final int DEFAULT_TOGGLE_KEY = Keyboard.KEY_F8;
    /** Translation key of the toggle key binding. */
    public static final String TOGGLE_KEY_DESCRIPTION = "key.gtnhaibridge.toggle";
    /** Category shown in the Minecraft controls screen. */
    public static final String TOGGLE_KEY_CATEGORY = "key.categories.gtnhaibridge";

    /** HUD line shown while the AI is allowed to act. */
    public static final String HUD_ACTIVE = "\u00a76[GTNH-AI] ACTIVE - Press F8 to Takeover";
    /** HUD line prefix shown while paused. */
    public static final String HUD_PAUSED_PREFIX = "\u00a7a[GTNH-AI] PAUSED (";
    /** HUD line suffix shown while paused. */
    public static final String HUD_PAUSED_SUFFIX = ") - Press F8";

    private final KeyBinding toggleKey;
    private final MainThreadTaskQueue taskQueue;
    private final PlayerStateScanner playerScanner = new PlayerStateScanner();
    private final WorldScanner worldScanner = new WorldScanner();
    private final InventoryScanner inventoryScanner = new InventoryScanner();
    private final QuestProgressScanner questScanner = new QuestProgressScanner();
    private final NeiRecipeScanner neiRecipeScanner = new NeiRecipeScanner();
    private final WakewordConfigStore wakewordConfig = new WakewordConfigStore();
    private final ChatHistoryBuffer chatBuffer = new ChatHistoryBuffer();
    private final MiningStateGuard miningGuard = new MiningStateGuard();

    private volatile boolean paused = true;
    private volatile PauseReason pauseReason = PauseReason.INITIAL_SAFE_DEFAULT;
    private volatile BridgeEventSink eventSink;
    private volatile ActionFactory actionFactory;

    private static final int MAX_PENDING_TRIGGERS = 32;
    private final Deque<JsonObject> pendingTriggers = new ArrayDeque<JsonObject>();
    private final AtomicLong triggerSequence = new AtomicLong();

    private boolean registered;
    private boolean toggleKeyDown;
    private boolean wasInWorld;
    private boolean wasDead;
    private Integer lastDimensionId;
    private Boolean savedPauseOnLostFocus;

    /**
     * @param toggleKey the F8 key binding previously registered through
     *        {@code ClientRegistry.registerKeyBinding(...)}
     */
    public AiStateController(KeyBinding toggleKey) {
        if (toggleKey == null) {
            throw new IllegalArgumentException("toggleKey must not be null");
        }
        this.toggleKey = toggleKey;
        this.taskQueue = new MainThreadTaskQueue(this);
    }

    // ------------------------------------------------------------------
    // Wiring
    // ------------------------------------------------------------------

    /**
     * Registers this controller on the two 1.7.10 event buses.
     */
    public void register() {
        if (registered) {
            return;
        }
        registered = true;
        // cpw.mods.fml.common.gameevent.* + cpw.mods.fml.common.network.* live on the FML bus in 1.7.10
        FMLCommonHandler.instance().bus().register(this);
        // net.minecraftforge.client.event.* + net.minecraftforge.event.world.* live on the Forge bus
        MinecraftForge.EVENT_BUS.register(this);
        LOGGER.info("[GTNH-AI] safety controller registered on both 1.7.10 event buses");
    }

    /**
     * @param eventSink sink used to broadcast protocol events to WebSocket clients
     */
    public void setEventSink(BridgeEventSink eventSink) {
        this.eventSink = eventSink;
    }

    /**
     * @param actionFactory factory used to materialise {@code action} requests; may be {@code null}
     */
    public void setActionFactory(ActionFactory actionFactory) {
        this.actionFactory = actionFactory;
    }

    /**
     * @return the queue that executes bridge requests on the client thread
     */
    public MainThreadTaskQueue getTaskQueue() {
        return taskQueue;
    }

    /**
     * @return the registered F8 key binding
     */
    public KeyBinding getToggleKey() {
        return toggleKey;
    }

    /**
     * @return client wakeword configuration store (1.4.0)
     */
    public WakewordConfigStore getWakewordConfig() {
        return wakewordConfig;
    }

    /**
     * @return client chat history ring buffer (1.4.0)
     */
    public ChatHistoryBuffer getChatBuffer() {
        return chatBuffer;
    }

    /**
     * @return {@code true} while the AI is not allowed to mutate the game
     */
    public boolean isPaused() {
        return paused;
    }

    /**
     * @return the reason of the current pause
     */
    public PauseReason getPauseReason() {
        return pauseReason;
    }

    // ------------------------------------------------------------------
    // Event handlers (FML bus)
    // ------------------------------------------------------------------

    /**
     * Client tick hook (1.2.0 dual-phase):
     * <ul>
     * <li>{@code Phase.START}: evaluates F8 emergency hotkey, safety guards, background focus override, and shields
     * {@code PlayerControllerMP} from vanilla {@code func_147115_a(false)} while {@code mine_block} is active.</li>
     * <li>{@code Phase.END}: restores {@code PlayerControllerMP} breaking progress after {@code runTick()} finished and
     * advances {@link MainThreadTaskQueue#tick()} so block breaking works reliably with {@code currentScreen == null}
     * and in unfocused windows.</li>
     * </ul>
     *
     * @param event the client tick event
     */
    @SubscribeEvent
    public void onClientTick(TickEvent.ClientTickEvent event) {
        Minecraft mc = Minecraft.getMinecraft();
        if (mc == null) {
            return;
        }
        if (event.phase == TickEvent.Phase.START) {
            handleToggleKey(mc);
            handleSafetyGuards(mc);
            syncBackgroundFocusPolicy(mc);
            if (!paused && "mine_block".equals(taskQueue.getActiveActionName()) && mc.playerController != null) {
                miningGuard.shieldBeforeVanillaTick(mc.playerController);
            } else {
                miningGuard.clear();
            }
            return;
        }
        if (event.phase == TickEvent.Phase.END) {
            if (mc.playerController != null) {
                miningGuard.restoreAfterVanillaTick(mc.playerController);
            }
            taskQueue.tick();
        }
    }

    /**
     * Render tick hook (1.2.0): fulfills pending OpenGL framebuffer screenshot requests right after world + GUI
     * rendering into {@code mc.getFramebuffer()}.
     *
     * @param event the render tick event
     */
    @SubscribeEvent
    public void onRenderTick(TickEvent.RenderTickEvent event) {
        if (event.phase != TickEvent.Phase.END) {
            return;
        }
        FramebufferCapturer.INSTANCE.onRenderTickEnd(Minecraft.getMinecraft());
    }

    /**
     * Disconnect guard: pause immediately, before the world is torn down.
     *
     * @param event the FML disconnection event
     */
    @SubscribeEvent
    public void onClientDisconnectionFromServer(FMLNetworkEvent.ClientDisconnectionFromServerEvent event) {
        triggerPause(PauseReason.DISCONNECTED, "Disconnected from world/server", BridgeJson.EVENT_SAFETY_AUTO_PAUSED);
        wasInWorld = false;
        wasDead = false;
        lastDimensionId = null;
    }

    // ------------------------------------------------------------------
    // Event handlers (Forge bus)
    // ------------------------------------------------------------------

    /**
     * World unload guard.
     *
     * @param event the Forge world unload event
     */
    @SubscribeEvent
    public void onWorldUnload(WorldEvent.Unload event) {
        Minecraft mc = Minecraft.getMinecraft();
        if (mc == null) {
            return;
        }
        if (event.world == null || mc.theWorld == null || mc.theWorld == event.world) {
            triggerPause(PauseReason.WORLD_UNLOADED, "World unloaded", BridgeJson.EVENT_SAFETY_AUTO_PAUSED);
            wasInWorld = false;
            wasDead = false;
            lastDimensionId = null;
        }
    }

    /**
     * Captures incoming client chat/system messages into the ring buffer, pushes real-time {@code CHAT_MESSAGE}
     * WebSocket events, and emits {@code WAKEWORD_TRIGGERED} + queues a wakeup trigger when any configured client
     * wakeword matches (1.4.0). Does NOT auto-resume AI control; the external agent decides whether to take over.
     *
     * @param event Forge client chat event
     */
    @SubscribeEvent
    public void onClientChatReceived(ClientChatReceivedEvent event) {
        if (event == null || event.message == null) {
            return;
        }
        String raw;
        try {
            raw = event.message.getUnformattedText();
        } catch (Throwable ignored) {
            return;
        }
        recordIncomingChat(raw);
    }

    /**
     * Records a raw chat message into {@link #chatBuffer} and emits corresponding WebSocket events.
     *
     * @param rawText unformatted text received by the client
     * @return stored entry or {@code null} when blank
     */
    public ChatHistoryBuffer.Entry recordIncomingChat(String rawText) {
        ChatHistoryBuffer.Entry entry = chatBuffer.record(rawText, wakewordConfig);
        if (entry == null) {
            return null;
        }
        broadcastWithData(BridgeJson.EVENT_CHAT_MESSAGE, entry.text, entry.toJson());
        if (entry.hasWakewordMatch()) {
            JsonObject wakeData = entry.toJson();
            wakeData.addProperty("chatId", entry.id);
            recordWakewordTrigger(entry);
            broadcastWithData(BridgeJson.EVENT_WAKEWORD_TRIGGERED, entry.text, wakeData);
            LOGGER.info("[GTNH-AI] wakeword matched in chat #{}: {} (words={})",
                    Long.valueOf(entry.id), entry.text, entry.matchedWakewords);
        }
        return entry;
    }

    private void recordWakewordTrigger(ChatHistoryBuffer.Entry entry) {
        long id = triggerSequence.incrementAndGet();
        JsonObject trigger = BridgeJson.object();
        trigger.addProperty("id", id);
        trigger.addProperty("timestampMillis", entry.timestampMillis);
        trigger.addProperty("command", "wakeword");
        trigger.addProperty("chatId", entry.id);
        if (entry.sender != null) {
            trigger.addProperty("sender", entry.sender);
        }
        trigger.addProperty("text", entry.text);
        JsonArray words = BridgeJson.array();
        for (String w : entry.matchedWakewords) {
            words.add(BridgeJson.primitive(w));
        }
        trigger.add("matchedWakewords", words);
        synchronized (pendingTriggers) {
            while (pendingTriggers.size() >= MAX_PENDING_TRIGGERS) {
                pendingTriggers.removeFirst();
            }
            pendingTriggers.addLast(trigger);
        }
    }

    /**
     * Draws the top-left bridge status line (skipped while the F3 debug screen is open).
     *
     * @param event the text overlay event
     */
    @SubscribeEvent
    public void onRenderGameOverlayText(RenderGameOverlayEvent.Text event) {
        Minecraft mc = Minecraft.getMinecraft();
        if (mc == null || mc.gameSettings == null || mc.gameSettings.showDebugInfo) {
            return;
        }
        if (event.left == null) {
            return;
        }
        event.left.add(statusLine());
    }

    // ------------------------------------------------------------------
    // Emergency hotkey
    // ------------------------------------------------------------------

    /**
     * Rising edge detection of the toggle key, evaluated every client tick so it also works while a
     * {@code GuiContainer} is open.
     *
     * @param mc the Minecraft client
     */
    private void handleToggleKey(Minecraft mc) {
        int keyCode = toggleKey.getKeyCode();
        if (keyCode == 0) {
            return;
        }
        boolean down;
        try {
            down = Keyboard.isKeyDown(keyCode);
        } catch (Throwable throwable) {
            // LWJGL keyboard not initialised (e.g. during early loading): simply ignore this tick
            return;
        }
        if (mc.currentScreen instanceof GuiControls) {
            // keep the edge state in sync but never toggle while the player is re-binding keys
            toggleKeyDown = down;
            return;
        }
        if (down && !toggleKeyDown) {
            onTogglePressed(mc);
        }
        toggleKeyDown = down;
    }

    private void onTogglePressed(Minecraft mc) {
        if (paused) {
            if (mc.thePlayer == null || mc.theWorld == null) {
                LOGGER.debug("[GTNH-AI] F8 pressed outside a world, ignoring");
                return;
            }
            if (mc.thePlayer.isDead || mc.thePlayer.getHealth() <= 0.0F) {
                LOGGER.debug("[GTNH-AI] F8 pressed while dead, refusing to resume");
                return;
            }
            resume("Manual F8 resume");
        } else {
            triggerPause(
                    PauseReason.USER_HOTKEY_F8,
                    "Manual F8 emergency takeover",
                    BridgeJson.EVENT_MANUAL_OVERRIDE_CHANGED);
        }
    }

    // ------------------------------------------------------------------
    // Automatic safety guards
    // ------------------------------------------------------------------

    private void handleSafetyGuards(Minecraft mc) {
        EntityPlayer player = mc.thePlayer;
        World world = mc.theWorld;

        if (player != null) {
            boolean dead = player.isDead || player.getHealth() <= 0.0F || mc.currentScreen instanceof GuiGameOver;
            if (dead) {
                if (!wasDead || !paused) {
                    triggerPause(PauseReason.PLAYER_DIED, "Player died", BridgeJson.EVENT_SAFETY_AUTO_PAUSED);
                }
                wasDead = true;
            } else if (wasDead) {
                wasDead = false;
            }
        }

        if (player == null || world == null) {
            if (wasInWorld) {
                triggerPause(
                        PauseReason.DISCONNECTED,
                        "Disconnected from world/server",
                        BridgeJson.EVENT_SAFETY_AUTO_PAUSED);
                wasInWorld = false;
            }
            lastDimensionId = null;
            return;
        }

        if (lastDimensionId != null && player.dimension != lastDimensionId.intValue()) {
            triggerPause(
                    PauseReason.DIMENSION_CHANGED,
                    "Dimension changed: " + lastDimensionId + " -> " + player.dimension,
                    BridgeJson.EVENT_SAFETY_AUTO_PAUSED);
        }
        lastDimensionId = Integer.valueOf(player.dimension);
        wasInWorld = true;
    }

    // ------------------------------------------------------------------
    // State transitions
    // ------------------------------------------------------------------

    /**
     * Atomically pauses the bridge: updates the state, clears the task queue, aborts the running action, releases every
     * simulated key binding, resets block breaking and broadcasts the transition.
     *
     * @param reason new pause reason
     * @param detail human readable detail forwarded to the AI client
     * @param eventName protocol event name ({@code SAFETY_AUTO_PAUSED} or {@code MANUAL_OVERRIDE_CHANGED})
     */
    public void triggerPause(PauseReason reason, String detail, String eventName) {
        this.paused = true;
        this.pauseReason = reason == null ? PauseReason.INITIAL_SAFE_DEFAULT : reason;

        miningGuard.clear();
        taskQueue.clearPending(detail);
        taskQueue.abortActiveAction(detail);
        releaseSimulatedKeys();
        resetBlockRemoving();
        restorePauseOnLostFocus(Minecraft.getMinecraft());
        broadcast(eventName, detail);
        LOGGER.info("[GTNH-AI] paused ({}): {}", this.pauseReason.name(), detail);
    }

    private void resume(String detail) {
        this.paused = false;
        this.pauseReason = PauseReason.NONE;
        this.wasDead = false;
        Minecraft mc = Minecraft.getMinecraft();
        syncBackgroundFocusPolicy(mc);
        if (mc != null && mc.currentScreen instanceof GuiIngameMenu) {
            try {
                mc.displayGuiScreen(null);
            } catch (Throwable ignored) {
                // ignore
            }
        }
        broadcast(BridgeJson.EVENT_MANUAL_OVERRIDE_CHANGED, detail);
        LOGGER.info("[GTNH-AI] active again: {}", detail);
    }

    private void syncBackgroundFocusPolicy(Minecraft mc) {
        if (mc == null || mc.gameSettings == null) {
            return;
        }
        if (!paused) {
            if (savedPauseOnLostFocus == null) {
                savedPauseOnLostFocus = Boolean.valueOf(mc.gameSettings.pauseOnLostFocus);
            }
            mc.gameSettings.pauseOnLostFocus = false;
        } else {
            restorePauseOnLostFocus(mc);
        }
    }

    private void restorePauseOnLostFocus(Minecraft mc) {
        Boolean saved = this.savedPauseOnLostFocus;
        this.savedPauseOnLostFocus = null;
        if (saved != null && mc != null && mc.gameSettings != null) {
            mc.gameSettings.pauseOnLostFocus = saved.booleanValue();
        }
    }

    private void broadcast(String eventName, String detail) {
        broadcastWithData(eventName, detail, null);
    }

    private void broadcastWithData(String eventName, String detail, JsonObject data) {
        BridgeEventSink sink = this.eventSink;
        if (sink == null) {
            return;
        }
        try {
            sink.broadcastEvent(
                    BridgeJson.eventWithData(eventName, paused, pauseReason, detail, taskQueue.getTick(), data));
        } catch (Throwable throwable) {
            LOGGER.warn("[GTNH-AI] failed to broadcast '{}': {}", eventName, throwable.toString());
        }
    }

    /**
     * Releases every key binding the AI simulation may have pressed.
     *
     * <p>
     * {@code keyBindSprint} is part of the set (§5.3.1): {@code move_step} with {@code sprint = true} presses it, and a
     * stuck sprint key would keep the player sprinting after an emergency takeover.
     * </p>
     */
    public void releaseSimulatedKeys() {
        Minecraft mc = Minecraft.getMinecraft();
        if (mc == null || mc.gameSettings == null) {
            return;
        }
        release(mc.gameSettings.keyBindForward);
        release(mc.gameSettings.keyBindBack);
        release(mc.gameSettings.keyBindLeft);
        release(mc.gameSettings.keyBindRight);
        release(mc.gameSettings.keyBindJump);
        release(mc.gameSettings.keyBindSneak);
        release(mc.gameSettings.keyBindSprint);
        release(mc.gameSettings.keyBindAttack);
        release(mc.gameSettings.keyBindUseItem);
        release(mc.gameSettings.keyBindDrop);
    }

    private static void release(KeyBinding keyBinding) {
        if (keyBinding == null) {
            return;
        }
        int keyCode = keyBinding.getKeyCode();
        if (keyCode == 0) {
            return;
        }
        try {
            KeyBinding.setKeyBindState(keyCode, false);
        } catch (Throwable ignored) {
            // ignore
        }
    }

    private void resetBlockRemoving() {
        Minecraft mc = Minecraft.getMinecraft();
        if (mc == null || mc.playerController == null) {
            return;
        }
        try {
            mc.playerController.resetBlockRemoving();
        } catch (Throwable throwable) {
            LOGGER.warn("[GTNH-AI] resetBlockRemoving failed: {}", throwable.toString());
        }
    }

    // ------------------------------------------------------------------
    // HUD
    // ------------------------------------------------------------------

    /**
     * @return the HUD line describing the current bridge state
     */
    public String statusLine() {
        if (paused) {
            return HUD_PAUSED_PREFIX + pauseReason.name() + HUD_PAUSED_SUFFIX;
        }
        return HUD_ACTIVE;
    }

    // ------------------------------------------------------------------
    // MainThreadTaskQueue.Context
    // ------------------------------------------------------------------

    @Override
    public boolean isInWorld() {
        Minecraft mc = Minecraft.getMinecraft();
        return mc != null && mc.thePlayer != null && mc.theWorld != null;
    }

    @Override
    public JsonObject buildStateSnapshot(long tick) {
        return buildStateSnapshot(tick, null);
    }

    /**
     * Builds the {@code StateSnapshot} with the optional {@code get_state} parameters (1.1.0).
     *
     * <p>
     * {@code params.radius} widens / narrows the nearby block cube and {@code params.maxBlocks} the number of reported
     * blocks. Both are clamped by {@link WorldScanner#clampRadius(int)} / {@link WorldScanner#clampMaxBlocks(int)} so a
     * hostile caller can never make the client walk a 1 million block cube. The 1.1.0 snapshot additionally contains
     * {@code nearbyDrops}, {@code nearbyHostiles}, the player's {@code hurtTime} / {@code worldTime} and the
     * {@code isFood} / {@code foodHeal} inventory flags.
     * </p>
     *
     * @param tick current monotonic client tick
     * @param params optional request {@code params} object, may be {@code null}
     * @return the snapshot document
     */
    @Override
    public JsonObject buildStateSnapshot(long tick, JsonObject params) {
        Minecraft mc = Minecraft.getMinecraft();
        boolean inWorld = mc != null && mc.thePlayer != null && mc.theWorld != null;

        JsonObject snapshot = BridgeJson.object();
        snapshot.addProperty("inWorld", inWorld);
        snapshot.addProperty("tick", tick);
        snapshot.addProperty("paused", paused);
        snapshot.addProperty("pauseReason", pauseReason.name());
        String activeAction = taskQueue.getActiveActionName();
        if (activeAction == null) {
            snapshot.add("activeAction", JsonNull.INSTANCE);
        } else {
            snapshot.addProperty("activeAction", activeAction);
        }

        if (inWorld) {
            int radius = WorldScanner.DEFAULT_RADIUS;
            int yRadius = -1;
            int maxBlocks = WorldScanner.DEFAULT_MAX_BLOCKS;
            boolean onlyWood = false;
            String blockFilter = null;
            int oreQuota = WorldScanner.DEFAULT_ORE_QUOTA;
            if (params != null) {
                radius = BridgeJson.getInt(params, "radius", radius);
                yRadius = BridgeJson.getInt(params, "yRadius", radius);
                maxBlocks = BridgeJson.getInt(params, "maxBlocks", maxBlocks);
                onlyWood = BridgeJson.getBoolean(params, "onlyWood", false);
                blockFilter = BridgeJson.getString(params, "blockFilter", null);
                oreQuota = BridgeJson.getInt(params, "oreQuota", oreQuota);
            }
            radius = WorldScanner.clampRadius(radius);
            if (yRadius <= 0) {
                yRadius = radius;
            }
            maxBlocks = WorldScanner.clampMaxBlocks(maxBlocks);

            EntityPlayer player = mc.thePlayer;
            JsonObject playerInfo = playerScanner.scan(player);
            if (playerInfo != null) {
                snapshot.add("player", playerInfo);
            }
            snapshot.add("crosshair", worldScanner.scanCrosshair(mc));
            WorldScanner.ScanReport report = worldScanner.scanNearbyBlocksReport(
                    mc,
                    radius,
                    yRadius,
                    maxBlocks,
                    onlyWood,
                    blockFilter,
                    oreQuota);
            snapshot.add("nearbyBlocks", report.blocks);
            snapshot.addProperty("nearbyBlocksTruncated", report.truncated);
            snapshot.addProperty("nearbyBlocksTotalFound", report.totalFound);
            snapshot.add("nearbyDrops", worldScanner.scanNearbyDrops(mc));
            snapshot.add("nearbyHostiles", worldScanner.scanNearbyHostiles(mc));
            snapshot.add("inventory", inventoryScanner.scanInventory(player));
        }

        snapshot.add("openGui", inventoryScanner.scanOpenGui(mc));
        synchronized (pendingTriggers) {
            snapshot.addProperty("pendingTriggerCount", pendingTriggers.size());
            if (pendingTriggers.isEmpty()) {
                snapshot.add("latestTrigger", JsonNull.INSTANCE);
            } else {
                snapshot.add("latestTrigger", BridgeJson.parseObject(pendingTriggers.peekLast().toString()));
            }
        }
        return snapshot;
    }

    /**
     * Records an in-game {@code /ai <instruction>} wakeup trigger and broadcasts {@code IN_GAME_TRIGGER} (1.3.0).
     *
     * @param command trigger kind
     * @param text player instruction text
     * @return monotonic trigger id
     */
    public long recordInGameTrigger(String command, String text) {
        long id = triggerSequence.incrementAndGet();
        JsonObject trigger = BridgeJson.object();
        trigger.addProperty("id", id);
        trigger.addProperty("timestampMillis", System.currentTimeMillis());
        trigger.addProperty("command", command == null ? "task" : command);
        trigger.addProperty("text", text == null ? "" : text);
        Minecraft mc = Minecraft.getMinecraft();
        if (mc != null && mc.thePlayer != null) {
            trigger.addProperty("dimension", mc.thePlayer.dimension);
            JsonArray pos = BridgeJson.array();
            pos.add(BridgeJson.primitive(mc.thePlayer.posX));
            pos.add(BridgeJson.primitive(mc.thePlayer.posY));
            pos.add(BridgeJson.primitive(mc.thePlayer.posZ));
            trigger.add("pos", pos);
        }
        synchronized (pendingTriggers) {
            while (pendingTriggers.size() >= MAX_PENDING_TRIGGERS) {
                pendingTriggers.removeFirst();
            }
            pendingTriggers.addLast(trigger);
        }
        broadcast(BridgeJson.EVENT_IN_GAME_TRIGGER, text);
        LOGGER.info("[GTNH-AI] queued in-game trigger #{}: {}", Long.valueOf(id), text);
        return id;
    }

    /**
     * @return current queued trigger count
     */
    public int getPendingTriggerCount() {
        synchronized (pendingTriggers) {
            return pendingTriggers.size();
        }
    }

    @Override
    public JsonObject getTriggersJson() {
        JsonObject doc = BridgeJson.object();
        JsonArray list = BridgeJson.array();
        synchronized (pendingTriggers) {
            for (JsonObject entry : pendingTriggers) {
                list.add(BridgeJson.parseObject(entry.toString()));
            }
            doc.addProperty("count", pendingTriggers.size());
        }
        doc.add("triggers", list);
        return doc;
    }

    @Override
    public JsonObject ackTriggersJson(Long upToId) {
        synchronized (pendingTriggers) {
            if (upToId == null) {
                pendingTriggers.clear();
            } else {
                long cap = upToId.longValue();
                Iterator<JsonObject> iterator = pendingTriggers.iterator();
                while (iterator.hasNext()) {
                    JsonObject entry = iterator.next();
                    if (BridgeJson.getLong(entry, "id", 0L) <= cap) {
                        iterator.remove();
                    }
                }
            }
        }
        return getTriggersJson();
    }

    @Override
    public JsonObject buildQuestProgress() {
        Minecraft mc = Minecraft.getMinecraft();
        return questScanner.scan(mc == null ? null : mc.thePlayer);
    }

    @Override
    public JsonObject queryRecipes(JsonObject params) {
        return neiRecipeScanner.query(params);
    }

    @Override
    public JsonObject buildIntroDocument() {
        return BridgeIntroDocument.buildIntroJson(
                com.gtnh.aibridge.server.LocalNettyServer.resolvePort(),
                wakewordConfig.list());
    }

    @Override
    public JsonObject getChatHistoryJson(JsonObject params) {
        Long sinceId = null;
        int limit = ChatHistoryBuffer.DEFAULT_QUERY_LIMIT;
        boolean wakewordsOnly = false;
        if (params != null) {
            if (params.has("sinceId") && !params.get("sinceId").isJsonNull()) {
                sinceId = Long.valueOf(BridgeJson.getLong(params, "sinceId", 0L));
            }
            limit = BridgeJson.getInt(params, "limit", limit);
            wakewordsOnly = BridgeJson.getBoolean(params, "wakewordsOnly", false);
        }
        return chatBuffer.queryJson(sinceId, limit, wakewordsOnly, wakewordConfig);
    }

    @Override
    public JsonObject getWakewordsJson() {
        return wakewordConfig.toJson();
    }

    @Override
    public JsonObject manageWakewordsJson(JsonObject params) {
        String op = BridgeJson.getString(params, "op", "list").trim().toLowerCase(java.util.Locale.ROOT);
        String word = BridgeJson.getString(params, "word", null);
        boolean changed = false;
        if ("add".equals(op)) {
            changed = wakewordConfig.add(word);
        } else if ("remove".equals(op) || "del".equals(op) || "rm".equals(op)) {
            changed = wakewordConfig.remove(word);
        } else if (!"list".equals(op)) {
            throw new IllegalArgumentException("params.op must be one of add, remove, list");
        }
        JsonObject out = wakewordConfig.toJson();
        out.addProperty("op", op);
        out.addProperty("changed", changed);
        if (word != null) {
            out.addProperty("word", word.trim());
        }
        return out;
    }

    @Override
    public String applyPauseRequest(boolean wanted) {
        if (wanted) {
            triggerPause(
                    PauseReason.API_PAUSED,
                    "Pause requested through the bridge API",
                    BridgeJson.EVENT_MANUAL_OVERRIDE_CHANGED);
            return null;
        }
        Minecraft mc = Minecraft.getMinecraft();
        if (mc == null || mc.thePlayer == null || mc.theWorld == null) {
            return "cannot resume: no world / player is loaded";
        }
        if (mc.thePlayer.isDead || mc.thePlayer.getHealth() <= 0.0F) {
            return "cannot resume: the player is dead";
        }
        resume("Resumed through the bridge API");
        return null;
    }

    @Override
    public void stopAll() {
        miningGuard.clear();
        taskQueue.clearPending("stop_all");
        releaseSimulatedKeys();
        resetBlockRemoving();
    }

    @Override
    public ITickAction createAction(String actionName, JsonObject params) {
        ActionFactory factory = this.actionFactory;
        if (factory == null) {
            return null;
        }
        return factory.create(actionName, params);
    }
}
