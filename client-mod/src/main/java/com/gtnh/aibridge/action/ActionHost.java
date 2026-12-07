package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;

/**
 * The thin Minecraft facing surface used by the atomic actions.
 *
 * <p>
 * Every action in {@code com.gtnh.aibridge.action} talks to the game exclusively through this interface. That keeps the
 * parameter parsing, the interpolation math and the multi tick state machines completely free of {@code net.minecraft.*}
 * references and therefore unit testable with a fake host ({@link MinecraftActionHost} is the only implementation that
 * touches the client).
 * </p>
 *
 * <p>
 * <strong>Coordinate contract (§5.2):</strong> {@link #eyeX()} / {@link #eyeY()} / {@link #eyeZ()} return the eye
 * origin exactly as {@code player.getPosition(1.0F)} does in 1.7.10. Never add {@code 1.62} on top: on the client
 * {@code player.posY} already includes the eye height.
 * </p>
 *
 * <p>
 * All methods must be invoked from the Minecraft client thread ({@link com.gtnh.aibridge.core.MainThreadTaskQueue}
 * guarantees that).
 * </p>
 */
public interface ActionHost {

    /** Simulated key bindings the actions are allowed to press. */
    enum Key {

        /** {@code gameSettings.keyBindForward}. */
        FORWARD,
        /** {@code gameSettings.keyBindBack}. */
        BACK,
        /** {@code gameSettings.keyBindLeft}. */
        LEFT,
        /** {@code gameSettings.keyBindRight}. */
        RIGHT,
        /** {@code gameSettings.keyBindJump}. */
        JUMP,
        /** {@code gameSettings.keyBindSneak}. */
        SNEAK,
        /** {@code gameSettings.keyBindSprint}. */
        SPRINT,
        /** {@code gameSettings.keyBindAttack}. */
        ATTACK,
        /** {@code gameSettings.keyBindUseItem}. */
        USE_ITEM
    }

    /**
     * @return {@code true} while a world and a client player are loaded
     */
    boolean isInWorld();

    /**
     * @return {@code true} when the client player is currently in water (or liquid) and should float while moving
     */
    default boolean isInWater() {
        return false;
    }

    // ------------------------------------------------------------------
    // Player pose (eye origin, §5.2)
    // ------------------------------------------------------------------

    /**
     * @return X of {@code player.getPosition(1.0F)}
     */
    double eyeX();

    /**
     * @return Y of {@code player.getPosition(1.0F)} (already includes the 1.62 eye height in 1.7.10)
     */
    double eyeY();

    /**
     * @return Z of {@code player.getPosition(1.0F)}
     */
    double eyeZ();

    /**
     * @return the current head yaw in degrees (MC convention: {@code 0} faces {@code +Z}, {@code -90} faces {@code +X})
     */
    float yaw();

    /**
     * @return the current pitch in degrees ({@code -90} looks straight up)
     */
    float pitch();

    /**
     * Applies a head rotation and refreshes {@code mc.objectMouseOver} so the crosshair immediately matches the new
     * orientation (§5.4.1).
     *
     * @param yaw yaw in degrees
     * @param pitch pitch in degrees (already clamped by the caller)
     */
    void setRotation(float yaw, float pitch);

    // ------------------------------------------------------------------
    // Hotbar
    // ------------------------------------------------------------------

    /**
     * @return {@code player.inventory.currentItem}
     */
    int heldSlot();

    /**
     * @param slot hotbar slot, {@code 0..8}
     */
    void selectHotbar(int slot);

    /**
     * Calls {@code mc.playerController.updateController()} so the new held item is sent to the server.
     */
    void updateController();

    /**
     * @return {@code mc.playerController.getBlockReachDistance()}
     */
    float blockReachDistance();

    // ------------------------------------------------------------------
    // World queries
    // ------------------------------------------------------------------

    /**
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @return {@code true} for air / unloaded chunks
     */
    boolean isAirBlock(int x, int y, int z);

    /**
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @return the {@code modid:name} registry id of the block
     */
    String blockId(int x, int y, int z);

    /**
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @return {@code true} when the block material is replaceable, i.e.
     *         {@code world.getBlock(x, y, z).getMaterial().isReplaceable()}
     */
    boolean isReplaceableBlock(int x, int y, int z);

    /**
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @return the block metadata
     */
    int blockMeta(int x, int y, int z);

    // ------------------------------------------------------------------
    // Crosshair
    // ------------------------------------------------------------------

    /**
     * @return {@code true} when {@code mc.objectMouseOver} hits a block
     */
    boolean hasBlockCrosshair();

    /**
     * @return the X of the block currently under the crosshair
     */
    int crosshairX();

    /**
     * @return the Y of the block currently under the crosshair
     */
    int crosshairY();

    /**
     * @return the Z of the block currently under the crosshair
     */
    int crosshairZ();

    /**
     * @return the side hit by the crosshair ray, {@code 0..5}
     */
    int crosshairSide();

    // ------------------------------------------------------------------
    // Block / item interaction
    // ------------------------------------------------------------------

    /**
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @param side hit face, {@code 0..5}
     */
    void clickBlock(int x, int y, int z, int side);

    /**
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @param side hit face, {@code 0..5}
     */
    void onPlayerDamageBlock(int x, int y, int z, int side);

    /**
     * Calls {@code mc.playerController.resetBlockRemoving()}.
     */
    void resetBlockRemoving();

    /**
     * Calls {@code mc.thePlayer.swingItem()}.
     */
    void swingItem();

    /**
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @param side hit face, {@code 0..5}
     * @param hitX exact hit X
     * @param hitY exact hit Y
     * @param hitZ exact hit Z
     * @return {@code mc.playerController.onPlayerRightClick(...)}
     */
    boolean rightClickBlock(int x, int y, int z, int side, double hitX, double hitY, double hitZ);

    /**
     * Calls {@code mc.playerController.sendUseItem(...)} for the currently held stack.
     */
    void sendUseItem();

    /**
     * Calls {@code mc.playerController.onStoppedUsingItem(mc.thePlayer)}.
     */
    void stopUsingItem();

    // ------------------------------------------------------------------
    // Container / GUI (§5.4.7 - §5.4.9)
    // ------------------------------------------------------------------

    /**
     * @return {@code true} while {@code mc.currentScreen != null} (any screen, not only containers)
     */
    boolean isGuiOpen();

    /**
     * @return {@code true} while {@code mc.currentScreen} is a {@code GuiContainer} with a live
     *         {@code inventorySlots} container
     */
    boolean isGuiContainerOpen();

    /**
     * @return the {@code windowId} of the open {@code GuiContainer}, or {@code -1} when no container GUI is open
     */
    int currentWindowId();

    /**
     * @return the number of slots of the open {@code GuiContainer}, or {@code 0} when no container GUI is open
     */
    int containerSlotCount();

    /**
     * Calls {@code mc.playerController.windowClick(windowId, slot, button, mode, mc.thePlayer)}.
     *
     * @param windowId container window id (must match the open container, see {@link #currentWindowId()})
     * @param slot slot number, or {@code -999} to click outside the GUI
     * @param button mouse button ({@code 0..2}) or hotbar swap index ({@code 0..8})
     * @param mode click mode, {@code 0..6} (shift / number key / drop / ...)
     */
    void windowClick(int windowId, int slot, int button, int mode);

    /**
     * @return the item currently held by the mouse cursor as a schema {@code ItemInfo} object, or {@code null} when the
     *         cursor is empty / no player is loaded
     */
    JsonObject cursorItemJson();

    /**
     * @param slot container slot number
     * @return the stack of that container slot as a schema {@code ItemInfo} object, or {@code null} when the slot is
     *         empty / out of range / no container GUI is open
     */
    JsonObject containerSlotItemJson(int slot);

    /**
     * Opens the player's survival inventory GUI ({@code GuiInventory}) so 2x2 crafting and hotbar transfers can be
     * performed through {@link #windowClick(int, int, int, int)}.
     */
    void openInventory();

    /**
     * Closes the currently open GUI: prefers {@code mc.thePlayer.closeScreen()} (which sends
     * {@code C0DPacketCloseWindow} and clears the cursor stack) and falls back to
     * {@code mc.displayGuiScreen(null)} when no player is available. Must be idempotent.
     */
    void closeGui();

    // ------------------------------------------------------------------
    // Simulated input
    // ------------------------------------------------------------------

    /**
     * Presses / releases a simulated key binding via {@code KeyBinding.setKeyBindState(keyCode, down)}.
     *
     * @param key key binding
     * @param down {@code true} to press
     */
    void setKeyState(Key key, boolean down);

    // ------------------------------------------------------------------
    // Framebuffer screenshot (1.2.0)
    // ------------------------------------------------------------------

    /**
     * Schedules an asynchronous OpenGL framebuffer capture for the next {@code RenderTickEvent (Phase.END)}.
     *
     * @param outputPath optional target PNG path, or {@code null} for the default {@code ai-brain/runtime/latest_view.png}
     * @param maxDimension maximum width/height after bilinear downscaling
     * @return opaque capture request identifier
     */
    default String requestScreenshot(String outputPath, int maxDimension) {
        throw com.gtnh.aibridge.core.ActionFailureException.executionError("screenshot is not supported by this host");
    }

    /**
     * Polls a previously requested screenshot capture.
     *
     * @param captureId identifier returned by {@link #requestScreenshot(String, int)}
     * @return the screenshot metadata object once written to disk, or {@code null} while waiting for a render frame
     */
    default JsonObject pollScreenshot(String captureId) {
        return null;
    }

    /**
     * Cancels a pending screenshot request.
     *
     * @param captureId identifier returned by {@link #requestScreenshot(String, int)}
     */
    default void cancelScreenshot(String captureId) {
        // default no-op
    }

    // ------------------------------------------------------------------
    // Generic GUI click, entity combat & BetterQuesting actions (1.3.0)
    // ------------------------------------------------------------------

    /**
     * Dispatches a generic mouse click or key press to the open {@code GuiScreen}.
     *
     * @param x X coordinate (pixel or normalized {@code 0..1})
     * @param y Y coordinate (pixel or normalized {@code 0..1})
     * @param normalized whether {@code x}/{@code y} are normalized fractions of scaled screen size
     * @param button mouse button ({@code 0..2})
     * @param keyCode optional LWJGL key code
     * @param keyChar optional typed character
     * @return metadata payload describing the dispatched input
     */
    default JsonObject guiClick(
            double x,
            double y,
            boolean normalized,
            int button,
            Integer keyCode,
            Character keyChar) {
        throw com.gtnh.aibridge.core.ActionFailureException.executionError("gui_click is not supported by this host");
    }

    /**
     * Aims at and attacks an entity within {@code maxRange}.
     *
     * @param entityId optional entity id; {@code null} picks crosshair entity or nearest hostile
     * @param maxRange maximum attack range
     * @return combat metadata payload
     */
    default JsonObject attackEntity(Integer entityId, double maxRange) {
        throw com.gtnh.aibridge.core.ActionFailureException
                .executionError("attack_entity is not supported by this host");
    }

    /**
     * Dispatches a BetterQuesting {@code checkbox}, {@code claim} or {@code detect} packet.
     *
     * @param op operation ({@code checkbox}, {@code claim}, {@code detect})
     * @param questId quest UUID string
     * @param taskIndex task index for {@code checkbox}
     * @return quest action metadata payload
     */
    default JsonObject questAction(String op, String questId, int taskIndex) {
        throw com.gtnh.aibridge.core.ActionFailureException
                .executionError("quest_action is not supported by this host");
    }

    /**
     * Dispatches a controlled chat message or slash command on the client thread (1.3.2).
     *
     * @param message validated non-empty chat line or slash command
     * @return dispatch metadata payload
     */
    default JsonObject sendChatMessage(String message) {
        throw com.gtnh.aibridge.core.ActionFailureException
                .executionError("send_chat is not supported by this host");
    }

    /**
     * Toggles player flight via vanilla {@code PlayerCapabilities.isFlying} and {@code sendPlayerAbilities()} (1.4.0).
     *
     * @param flying {@code true} to fly, {@code false} to land
     * @return flight status metadata payload
     */
    default JsonObject setFlight(boolean flying) {
        throw com.gtnh.aibridge.core.ActionFailureException
                .executionError("set_flight is not supported by this host");
    }

    /**
     * Sends text, Enter, Ctrl+C, or a key code to an open OpenComputers Screen (or generic text GUI fallback) (1.4.0).
     *
     * @param text optional text to paste/type
     * @param enter whether to send Enter
     * @param ctrlC whether to send Ctrl+C interrupt
     * @param keyCode optional extra LWJGL key code
     * @return dispatch metadata payload
     */
    default JsonObject ocInput(String text, boolean enter, boolean ctrlC, Integer keyCode) {
        throw com.gtnh.aibridge.core.ActionFailureException
                .executionError("oc_input is not supported by this host");
    }

    /**
     * Reads the current OpenComputers Screen text buffer / Case state if an OC GUI is open (1.4.0).
     *
     * @return OC inspection JSON or {@code null} when no OC GUI is open
     */
    default JsonObject readOcScreen() {
        return null;
    }
}
