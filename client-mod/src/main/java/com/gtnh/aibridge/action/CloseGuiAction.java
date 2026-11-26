package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code close_gui} — closes the currently open GUI (§5.4.9).
 *
 * <p>
 * Wire defaults (aligned with Python {@code CloseGuiParams.to_params(exclude_defaults=True)}):
 * </p>
 * <ul>
 * <li>{@code windowId}: optional; when present it must match the open {@code GuiContainer} window id, otherwise the
 * action fails with {@code EXECUTION_ERROR} (a stale window id means the planner is acting on a screen that is no
 * longer there, which is never what it wants).</li>
 * </ul>
 *
 * <p>
 * The action is idempotent: when no GUI is open any more it simply succeeds without touching the game, so a
 * retry after a timeout can never fail. Closing goes through {@link ActionHost#closeGui()}, which prefers
 * {@code mc.thePlayer.closeScreen()} (sends {@code C0DPacketCloseWindow}, clears the cursor stack and resets
 * {@code openContainer}) and falls back to {@code mc.displayGuiScreen(null)}.
 * </p>
 */
public final class CloseGuiAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "close_gui";

    private final ActionHost host;
    private final Integer requestedWindowId;

    private int ticks;
    private boolean closed;
    private int closedWindowId = -1;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when {@code windowId} is present but not an integral number
     * @throws ActionFailureException with {@code EXECUTION_ERROR} when {@code windowId} does not match the open
     *         container
     */
    public CloseGuiAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        this.requestedWindowId = reader.optionalInt("windowId");
        if (this.requestedWindowId != null) {
            if (!host.isGuiContainerOpen()) {
                throw ActionFailureException.executionError(
                        "close_gui requested windowId " + this.requestedWindowId.intValue()
                                + " but no container GUI is open");
            }
            int current = host.currentWindowId();
            if (current != this.requestedWindowId.intValue()) {
                throw ActionFailureException.executionError(
                        "windowId mismatch: requested " + this.requestedWindowId.intValue()
                                + " but the open container is "
                                + current);
            }
        }
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;
        if (this.closed) {
            return true;
        }
        if (!this.host.isGuiOpen()) {
            // idempotent: nothing left to close
            return true;
        }
        this.closedWindowId = this.host.currentWindowId();
        this.host.closeGui();
        this.closed = true;
        return true;
    }

    @Override
    public void abort(String reason) {
        // closing a screen has no pending input to release
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        data.addProperty("closed", this.closed);
        if (this.requestedWindowId != null) {
            data.addProperty("requestedWindowId", this.requestedWindowId.intValue());
        }
        if (this.closedWindowId >= 0) {
            data.addProperty("windowId", this.closedWindowId);
        }
        data.addProperty("ticks", this.ticks);
        return data;
    }

    // ------------------------------------------------------------------
    // Test accessors
    // ------------------------------------------------------------------

    /**
     * @return the requested window id or {@code null} when the request did not pin one
     */
    public Integer getRequestedWindowId() {
        return requestedWindowId;
    }

    /**
     * @return {@code true} when a GUI was actually closed by this action
     */
    public boolean isClosed() {
        return closed;
    }

    /**
     * @return the window id of the GUI that was closed, {@code -1} when nothing was open
     */
    public int getClosedWindowId() {
        return closedWindowId;
    }

    /**
     * @return how many client ticks the action has been advanced
     */
    public int getTicks() {
        return ticks;
    }
}
