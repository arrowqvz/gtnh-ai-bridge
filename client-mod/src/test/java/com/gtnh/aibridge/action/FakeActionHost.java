package com.gtnh.aibridge.action;

import java.util.ArrayList;
import java.util.EnumMap;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

import com.google.gson.JsonObject;

/**
 * Recording {@link ActionHost} used by the action unit tests.
 *
 * <p>
 * It models just enough of a 1.7.10 client: an eye origin (already including the 1.62 eye height, §5.2), a rotation, a
 * sparse world of non-air blocks, a crosshair ray, the simulated key states and a container GUI (window id, slot count,
 * cursor stack). Every call is appended to {@link #calls} so tests can assert both the effect and the ordering (e.g.
 * sneak one tick before the right click, or the aim rotation before the right click).
 * </p>
 *
 * <p>
 * Container clicks are simulated with the vanilla left click semantics (pick up / put down / swap), but a test can
 * install a {@link ClickHandler} to emulate GTNH specific recipes (e.g. a tool recipe that keeps the hammer in the
 * crafting grid).
 * </p>
 */
final class FakeActionHost implements ActionHost {

    /** Hooks one simulated container click. */
    interface ClickHandler {

        /**
         * @param host the fake host that received the click
         * @param slot clicked slot
         * @param button mouse button
         * @param mode click mode
         */
        void onClick(FakeActionHost host, int slot, int button, int mode);
    }

    /** Recorded calls in invocation order. */
    final List<String> calls = new ArrayList<String>();

    /** Key pressed state. */
    final Map<Key, Boolean> keyStates = new EnumMap<Key, Boolean>(Key.class);

    /** Non air blocks: {@code "x,y,z" -> registry id}. */
    private final Map<String, String> blocks = new HashMap<String, String>();

    /** Blocks whose material reports {@code isReplaceable()} (1.1.0). Air always counts as replaceable. */
    private final java.util.Set<String> replaceableBlocks = new java.util.HashSet<String>();

    boolean inWorld = true;
    boolean inWater;
    double eyeX = 0.5D;
    double eyeY = 1.62D;
    double eyeZ = 0.5D;
    float yaw;
    float pitch;
    float reach = 4.5F;
    int heldSlot;

    boolean blockHit;
    int hitX;
    int hitY;
    int hitZ;
    int hitSide = 1;

    boolean rightClickResult = true;

    // ------------------------------------------------------------------
    // Screenshot state (1.2.0)
    // ------------------------------------------------------------------

    int screenshotReadyAfterPolls = 1;
    int screenshotPolls;
    String activeScreenshotId;
    String requestedScreenshotPath;
    int requestedScreenshotMaxDim;
    RuntimeException screenshotFailure;

    // ------------------------------------------------------------------
    // 1.3.0 action fakes (gui_click, attack_entity, quest_action)
    // ------------------------------------------------------------------
    double lastGuiX;
    double lastGuiY;
    boolean lastGuiNormalized;
    int lastGuiButton;
    Integer lastGuiKeyCode;
    Integer lastAttackEntityId;
    double lastAttackMaxRange;
    String lastQuestOp;
    String lastQuestId;
    int lastQuestTaskIndex;
    String lastChatMessage;

    // ------------------------------------------------------------------
    // Container GUI state
    // ------------------------------------------------------------------

    boolean guiOpen;
    boolean guiContainerOpen;
    int windowId;
    int containerSlotCount;
    JsonObject cursorItem;
    final Map<String, JsonObject> slotItems = new HashMap<String, JsonObject>();
    ClickHandler clickHandler;
    int closeGuiCalls;

    // ------------------------------------------------------------------
    // Test helpers
    // ------------------------------------------------------------------

    void setBlock(int x, int y, int z, String id) {
        blocks.put(key(x, y, z), id);
        replaceableBlocks.remove(key(x, y, z));
    }

    /**
     * Places a block and records the {@code Material.isReplaceable()} state of the fake material.
     *
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @param id registry id
     * @param replaceable {@code true} when the block material is replaceable (tall grass, snow layer, torch, ...)
     */
    void setBlock(int x, int y, int z, String id, boolean replaceable) {
        blocks.put(key(x, y, z), id);
        if (replaceable) {
            replaceableBlocks.add(key(x, y, z));
        } else {
            replaceableBlocks.remove(key(x, y, z));
        }
    }

    /**
     * Marks an existing non air block as replaceable (e.g. after it turned into tall grass).
     *
     * @param x block X
     * @param y block Y
     * @param z block Z
     */
    void markReplaceable(int x, int y, int z) {
        replaceableBlocks.add(key(x, y, z));
    }

    void setAir(int x, int y, int z) {
        blocks.remove(key(x, y, z));
        replaceableBlocks.remove(key(x, y, z));
    }

    void setCrosshair(int x, int y, int z, int side) {
        this.blockHit = true;
        this.hitX = x;
        this.hitY = y;
        this.hitZ = z;
        this.hitSide = side;
    }

    void clearCrosshair() {
        this.blockHit = false;
    }

    /**
     * Opens a container GUI.
     *
     * @param windowId container window id
     * @param slots number of slots of the container
     */
    void openContainer(int windowId, int slots) {
        this.guiOpen = true;
        this.guiContainerOpen = true;
        this.windowId = windowId;
        this.containerSlotCount = slots;
    }

    /** Opens a plain (non container) screen, e.g. a chat or a main menu. */
    void openPlainGui() {
        this.guiOpen = true;
        this.guiContainerOpen = false;
    }

    /** Closes the GUI as the server would (screen and cursor are gone). */
    void serverCloseGui() {
        this.guiOpen = false;
        this.guiContainerOpen = false;
        this.cursorItem = null;
    }

    /**
     * Puts an item into a container slot.
     *
     * @param slot slot number
     * @param item item JSON (schema {@code ItemInfo} shape)
     */
    void setSlotItem(int slot, JsonObject item) {
        slotItems.put(slotKey(slot), item);
    }

    /**
     * Empties a container slot.
     *
     * @param slot slot number
     */
    void removeSlotItem(int slot) {
        slotItems.remove(slotKey(slot));
    }

    /**
     * @param slot slot number
     * @return the item currently in that container slot, may be {@code null}
     */
    JsonObject getSlotItem(int slot) {
        return slotItems.get(slotKey(slot));
    }

    /**
     * @param item item JSON
     * @param id registry id used for the {@code item} field
     * @param count stack size
     * @return the item JSON
     */
    static JsonObject item(String id, int count) {
        JsonObject item = new JsonObject();
        item.addProperty("item", id);
        item.addProperty("meta", 0);
        item.addProperty("count", count);
        item.addProperty("displayName", id);
        return item;
    }

    boolean isKeyPressed(Key key) {
        Boolean pressed = keyStates.get(key);
        return pressed != null && pressed.booleanValue();
    }

    int countCalls(String prefix) {
        int count = 0;
        for (String call : calls) {
            if (call.startsWith(prefix)) {
                count++;
            }
        }
        return count;
    }

    /**
     * @param prefix call prefix filter
     * @return every recorded call that starts with the prefix, in invocation order
     */
    List<String> callsStartingWith(String prefix) {
        List<String> matching = new ArrayList<String>();
        for (String call : calls) {
            if (call.startsWith(prefix)) {
                matching.add(call);
            }
        }
        return matching;
    }

    String lastCall() {
        return calls.isEmpty() ? null : calls.get(calls.size() - 1);
    }

    int indexOfCall(String prefix) {
        for (int index = 0; index < calls.size(); index++) {
            if (calls.get(index).startsWith(prefix)) {
                return index;
            }
        }
        return -1;
    }

    private static String key(int x, int y, int z) {
        return x + "," + y + "," + z;
    }

    private static String slotKey(int slot) {
        return "slot:" + slot;
    }

    // ------------------------------------------------------------------
    // ActionHost
    // ------------------------------------------------------------------

    @Override
    public boolean isInWorld() {
        return inWorld;
    }

    @Override
    public boolean isInWater() {
        return inWater;
    }

    @Override
    public double eyeX() {
        return eyeX;
    }

    @Override
    public double eyeY() {
        return eyeY;
    }

    @Override
    public double eyeZ() {
        return eyeZ;
    }

    @Override
    public float yaw() {
        return yaw;
    }

    @Override
    public float pitch() {
        return pitch;
    }

    @Override
    public void setRotation(float newYaw, float newPitch) {
        this.yaw = newYaw;
        this.pitch = newPitch;
        calls.add(String.format(Locale.ROOT, "setRotation(%.3f,%.3f)", Float.valueOf(newYaw), Float.valueOf(newPitch)));
    }

    @Override
    public int heldSlot() {
        return heldSlot;
    }

    @Override
    public void selectHotbar(int slot) {
        this.heldSlot = slot;
        calls.add("selectHotbar(" + slot + ")");
    }

    @Override
    public void updateController() {
        calls.add("updateController");
    }

    @Override
    public float blockReachDistance() {
        return reach;
    }

    @Override
    public boolean isAirBlock(int x, int y, int z) {
        return !blocks.containsKey(key(x, y, z));
    }

    @Override
    public String blockId(int x, int y, int z) {
        String id = blocks.get(key(x, y, z));
        return id == null ? "minecraft:air" : id;
    }

    @Override
    public boolean isReplaceableBlock(int x, int y, int z) {
        String key = key(x, y, z);
        return !blocks.containsKey(key) || replaceableBlocks.contains(key);
    }

    @Override
    public int blockMeta(int x, int y, int z) {
        return 0;
    }

    @Override
    public boolean hasBlockCrosshair() {
        return blockHit;
    }

    @Override
    public int crosshairX() {
        return hitX;
    }

    @Override
    public int crosshairY() {
        return hitY;
    }

    @Override
    public int crosshairZ() {
        return hitZ;
    }

    @Override
    public int crosshairSide() {
        return hitSide;
    }

    @Override
    public void clickBlock(int x, int y, int z, int side) {
        calls.add("clickBlock(" + x + "," + y + "," + z + "," + side + ")");
    }

    @Override
    public void onPlayerDamageBlock(int x, int y, int z, int side) {
        calls.add("onPlayerDamageBlock(" + x + "," + y + "," + z + "," + side + ")");
    }

    @Override
    public void resetBlockRemoving() {
        calls.add("resetBlockRemoving");
    }

    @Override
    public void swingItem() {
        calls.add("swingItem");
    }

    @Override
    public boolean rightClickBlock(int x, int y, int z, int side, double hitX, double hitY, double hitZ) {
        calls.add(String.format(
                Locale.ROOT,
                "rightClickBlock(%d,%d,%d,%d,%.1f,%.1f,%.1f)",
                Integer.valueOf(x),
                Integer.valueOf(y),
                Integer.valueOf(z),
                Integer.valueOf(side),
                Double.valueOf(hitX),
                Double.valueOf(hitY),
                Double.valueOf(hitZ)));
        return rightClickResult;
    }

    @Override
    public void sendUseItem() {
        calls.add("sendUseItem");
    }

    @Override
    public void stopUsingItem() {
        calls.add("stopUsingItem");
    }

    @Override
    public boolean isGuiOpen() {
        return guiOpen;
    }

    @Override
    public boolean isGuiContainerOpen() {
        return guiOpen && guiContainerOpen;
    }

    @Override
    public int currentWindowId() {
        return isGuiContainerOpen() ? windowId : -1;
    }

    @Override
    public int containerSlotCount() {
        return isGuiContainerOpen() ? containerSlotCount : 0;
    }

    @Override
    public void windowClick(int clickedWindowId, int slot, int button, int mode) {
        calls.add("windowClick(" + clickedWindowId + "," + slot + "," + button + "," + mode + ")");
        if (clickHandler != null) {
            clickHandler.onClick(this, slot, button, mode);
            return;
        }
        applyVanillaLeftClick(slot, button, mode);
    }

    /**
     * Simulates the vanilla left click container transaction (pick up / put down / swap).
     *
     * @param slot clicked slot
     * @param button mouse button
     * @param mode click mode
     */
    private void applyVanillaLeftClick(int slot, int button, int mode) {
        if (button != 0 || mode != 0) {
            return;
        }
        if (slot == WindowClickSpec.DROP_SLOT) {
            cursorItem = null;
            return;
        }
        JsonObject inSlot = slotItems.get(slotKey(slot));
        if (cursorItem == null && inSlot != null) {
            cursorItem = inSlot;
            slotItems.remove(slotKey(slot));
        } else if (cursorItem != null && inSlot == null) {
            slotItems.put(slotKey(slot), cursorItem);
            cursorItem = null;
        } else if (cursorItem != null) {
            slotItems.put(slotKey(slot), cursorItem);
            cursorItem = inSlot;
        }
    }

    @Override
    public JsonObject cursorItemJson() {
        return cursorItem;
    }

    @Override
    public JsonObject containerSlotItemJson(int slot) {
        if (!isGuiContainerOpen() || slot < 0 || slot >= containerSlotCount) {
            return null;
        }
        return slotItems.get(slotKey(slot));
    }

    @Override
    public void openInventory() {
        calls.add("openInventory");
        openContainer(0, 45);
    }

    @Override
    public void closeGui() {
        closeGuiCalls++;
        calls.add("closeGui");
        guiOpen = false;
        guiContainerOpen = false;
        cursorItem = null;
    }

    @Override
    public void setKeyState(Key key, boolean down) {
        keyStates.put(key, Boolean.valueOf(down));
        calls.add("setKeyState(" + key.name() + "," + down + ")");
    }

    @Override
    public String requestScreenshot(String outputPath, int maxDimension) {
        this.activeScreenshotId = "fake-shot-1";
        this.requestedScreenshotPath = outputPath;
        this.requestedScreenshotMaxDim = maxDimension;
        this.screenshotPolls = 0;
        calls.add("requestScreenshot(" + outputPath + "," + maxDimension + ")");
        return this.activeScreenshotId;
    }

    @Override
    public JsonObject pollScreenshot(String captureId) {
        this.screenshotPolls++;
        calls.add("pollScreenshot(" + captureId + ")");
        if (this.screenshotFailure != null) {
            throw this.screenshotFailure;
        }
        if (this.screenshotPolls < this.screenshotReadyAfterPolls) {
            return null;
        }
        JsonObject data = new JsonObject();
        data.addProperty("path", requestedScreenshotPath == null ? "ai-brain/runtime/latest_view.png" : requestedScreenshotPath);
        data.addProperty("width", 1280);
        data.addProperty("height", 720);
        data.addProperty("bytes", 4096L);
        data.addProperty("inWorld", inWorld);
        data.addProperty("guiOpen", guiOpen);
        return data;
    }

    @Override
    public void cancelScreenshot(String captureId) {
        if (captureId != null && captureId.equals(this.activeScreenshotId)) {
            this.activeScreenshotId = null;
        }
        calls.add("cancelScreenshot(" + captureId + ")");
    }

    @Override
    public JsonObject guiClick(
            double x,
            double y,
            boolean normalized,
            int button,
            Integer keyCode,
            Character keyChar) {
        this.lastGuiX = x;
        this.lastGuiY = y;
        this.lastGuiNormalized = normalized;
        this.lastGuiButton = button;
        this.lastGuiKeyCode = keyCode;
        calls.add("guiClick(" + x + "," + y + "," + normalized + "," + button + "," + keyCode + ")");
        JsonObject out = new JsonObject();
        out.addProperty("mode", keyCode != null || keyChar != null ? "key" : "mouse");
        out.addProperty("x", x);
        out.addProperty("y", y);
        out.addProperty("button", button);
        return out;
    }

    @Override
    public JsonObject attackEntity(Integer entityId, double maxRange) {
        this.lastAttackEntityId = entityId;
        this.lastAttackMaxRange = maxRange;
        calls.add("attackEntity(" + entityId + "," + maxRange + ")");
        JsonObject out = new JsonObject();
        out.addProperty("entityId", entityId == null ? 99 : entityId.intValue());
        out.addProperty("entityName", "Zombie");
        out.addProperty("distance", 2.5D);
        return out;
    }

    @Override
    public JsonObject questAction(String op, String questId, int taskIndex) {
        this.lastQuestOp = op;
        this.lastQuestId = questId;
        this.lastQuestTaskIndex = taskIndex;
        calls.add("questAction(" + op + "," + questId + "," + taskIndex + ")");
        JsonObject out = new JsonObject();
        out.addProperty("op", op);
        out.addProperty("questId", questId);
        out.addProperty("taskIndex", taskIndex);
        out.addProperty("dispatched", true);
        return out;
    }

    @Override
    public JsonObject sendChatMessage(String message) {
        this.lastChatMessage = message;
        calls.add("sendChatMessage(" + message + ")");
        JsonObject out = new JsonObject();
        out.addProperty("sent", true);
        out.addProperty("message", message);
        out.addProperty("isCommand", message != null && message.startsWith("/"));
        out.addProperty("clientHandled", false);
        return out;
    }

    public boolean allowFlying = true;
    public boolean isFlying = false;
    public String lastOcText;
    public boolean lastOcEnter;
    public boolean lastOcCtrlC;
    public Integer lastOcKeyCode;
    public JsonObject ocScreenSnapshot;

    @Override
    public JsonObject setFlight(boolean flying) {
        if (flying && !allowFlying) {
            throw com.gtnh.aibridge.core.ActionFailureException.executionError("cannot fly");
        }
        boolean was = this.isFlying;
        this.isFlying = flying;
        calls.add("setFlight(" + flying + ")");
        JsonObject out = new JsonObject();
        out.addProperty("allowFlying", allowFlying);
        out.addProperty("wasFlying", was);
        out.addProperty("isFlying", this.isFlying);
        out.addProperty("onGround", !this.isFlying);
        return out;
    }

    @Override
    public JsonObject ocInput(String text, boolean enter, boolean ctrlC, Integer keyCode) {
        this.lastOcText = text;
        this.lastOcEnter = enter;
        this.lastOcCtrlC = ctrlC;
        this.lastOcKeyCode = keyCode;
        calls.add("ocInput(" + text + "," + enter + "," + ctrlC + "," + keyCode + ")");
        JsonObject out = new JsonObject();
        out.addProperty("sent", true);
        out.addProperty("usedOcBuffer", true);
        if (text != null) {
            out.addProperty("text", text);
        }
        out.addProperty("enter", enter);
        out.addProperty("ctrlC", ctrlC);
        return out;
    }

    @Override
    public JsonObject readOcScreen() {
        return ocScreenSnapshot;
    }
}
