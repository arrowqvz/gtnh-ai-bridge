package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code window_click} — clicks one slot of the currently open container (§5.4.7).
 *
 * <p>
 * Wire defaults (aligned with Python {@code WindowClickParams.to_params(exclude_defaults=True)}):
 * </p>
 * <ul>
 * <li>{@code slot}: required; {@code -999} (click outside the GUI, e.g. to drop the cursor stack) or
 * {@code 0..containerSlots.size()-1}.</li>
 * <li>{@code button}: default {@code 0} ({@code 0..2}).</li>
 * <li>{@code mode}: default {@code 0} ({@code 0..6}).</li>
 * <li>{@code windowId}: optional; when present it must match the open {@code GuiContainer} window id, otherwise the
 * action fails with {@code EXECUTION_ERROR}.</li>
 * </ul>
 *
 * <p>
 * The click is executed through {@code mc.playerController.windowClick(windowId, slot, button, mode, mc.thePlayer)},
 * i.e. exactly once, in the first tick. A missing container GUI, a stale window id (the GUI was closed and another one
 * opened in between) and an out of range slot all fail with {@code EXECUTION_ERROR}. The result carries the post click
 * {@code cursorItem} and {@code slotItem} so the planner can verify a GTNH crafting step (e.g. an iron hammer that
 * stays in the crafting grid after a tool recipe).
 * </p>
 */
public final class WindowClickAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "window_click";
    /** §5.4.7 default of {@code button}. */
    public static final int DEFAULT_BUTTON = WindowClickSpec.DEFAULT_BUTTON;
    /** §5.4.7 default of {@code mode}. */
    public static final int DEFAULT_MODE = WindowClickSpec.DEFAULT_MODE;
    /** §5.4.7 sentinel slot: click outside the GUI. */
    public static final int DROP_SLOT = WindowClickSpec.DROP_SLOT;

    private final ActionHost host;
    private final WindowClickSpec click;
    private final int windowId;

    private int ticks;
    private boolean clicked;
    private JsonObject cursorItem;
    private JsonObject slotItem;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when {@code slot} is missing or {@code button} / {@code mode} is out of range
     * @throws ActionFailureException with {@code EXECUTION_ERROR} when no container GUI is open, the requested
     *         {@code windowId} does not match or the slot does not exist
     */
    public WindowClickAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        this.click = WindowClickSpec.parse(params);
        this.click.validateAgainst(host);
        this.windowId = this.click.resolveWindowId(host);
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;
        if (this.clicked) {
            return true;
        }
        this.clicked = true;
        ensureContainerStillValid();
        this.host.windowClick(this.windowId, this.click.slot, this.click.button, this.click.mode);
        this.cursorItem = this.host.cursorItemJson();
        this.slotItem = this.click.isDropClick() ? null : this.host.containerSlotItemJson(this.click.slot);
        return true;
    }

    /**
     * The container can be closed between the creation of the action (this tick) and its first tick, so the state is
     * re-checked right before the click.
     *
     * @throws ActionFailureException with {@code EXECUTION_ERROR} when the container disappeared or changed
     */
    private void ensureContainerStillValid() {
        if (!this.host.isGuiContainerOpen()) {
            throw ActionFailureException.executionError(
                    "window_click lost the container GUI before the click (was the screen closed?)");
        }
        int current = this.host.currentWindowId();
        if (current != this.windowId) {
            throw ActionFailureException.executionError(
                    "windowId changed before the click: expected " + this.windowId + " but found " + current);
        }
        this.click.validateSlotRange(this.host);
    }

    @Override
    public void abort(String reason) {
        // a container click has no pending input to release; the click either happened or it did not
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = this.click.toResultJson(this.windowId, this.cursorItem, this.slotItem);
        data.addProperty("clicked", this.clicked);
        data.addProperty("ticks", this.ticks);
        return data;
    }

    // ------------------------------------------------------------------
    // Test accessors
    // ------------------------------------------------------------------

    /**
     * @return the window id the click was (or will be) sent to
     */
    public int getWindowId() {
        return windowId;
    }

    /**
     * @return the slot that was clicked
     */
    public int getSlot() {
        return click.slot;
    }

    /**
     * @return the mouse button
     */
    public int getButton() {
        return click.button;
    }

    /**
     * @return the click mode
     */
    public int getMode() {
        return click.mode;
    }

    /**
     * @return {@code true} once the click was sent
     */
    public boolean isClicked() {
        return clicked;
    }

    /**
     * @return how many client ticks the action has been advanced
     */
    public int getTicks() {
        return ticks;
    }
}
