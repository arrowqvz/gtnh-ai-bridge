package com.gtnh.aibridge.action;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code window_click_batch} — performs several container clicks as one atomic action (§5.4.8).
 *
 * <p>
 * Wire defaults (aligned with Python {@code WindowClickBatchParams.to_params(exclude_defaults=True)}):
 * </p>
 * <ul>
 * <li>{@code clicks}: required, non empty array of {@code window_click} objects ({@code slot} required,
 * {@code button = 0}, {@code mode = 0}, optional {@code windowId}).</li>
 * <li>{@code delayTicks}: default {@code 1} ({@code 0..20}) — the number of <em>idle</em> client ticks inserted
 * between two consecutive clicks. 1.7.10 applies a container transaction per click; clicking a GTNH crafting grid
 * without a tick in between makes the server drop the intermediate {@code S2FPacketSetSlot} updates, which loses items
 * and tool durability. {@code 0} clicks everything in one tick (vanilla speed), {@code 20} is the conservative
 * "one click per second".</li>
 * <li>{@code closeWhenDone}: default {@code false}; when {@code true} the screen is closed after the final click.</li>
 * </ul>
 *
 * <p>
 * If the container GUI disappears (or its window id changes) in the middle of the batch, the action fails with
 * {@code EXECUTION_ERROR} instead of clicking into a stale/foreign container.
 * </p>
 */
public final class WindowClickBatchAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "window_click_batch";
    /** §5.4.8 default of {@code delayTicks}. */
    public static final int DEFAULT_DELAY_TICKS = 1;
    /** Lower bound of {@code delayTicks}. */
    public static final int MIN_DELAY_TICKS = 0;
    /** Upper bound of {@code delayTicks}. */
    public static final int MAX_DELAY_TICKS = 20;
    /** §5.4.8 default of {@code closeWhenDone}. */
    public static final boolean DEFAULT_CLOSE_WHEN_DONE = false;

    private final ActionHost host;
    private final List<WindowClickSpec> clicks;
    private final int[] windowIds;
    private final int delayTicks;
    private final boolean closeWhenDone;

    private final List<JsonObject> clickResults = new ArrayList<JsonObject>();

    private int nextIndex;
    private int waitRemaining;
    private int ticks;
    private boolean guiClosed;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when {@code clicks} is missing / empty / malformed, or when an entry has a
     *         missing {@code slot} or an out of range {@code button} / {@code mode} / {@code delayTicks}
     * @throws ActionFailureException with {@code EXECUTION_ERROR} when no container GUI is open, a {@code windowId}
     *         does not match or a slot does not exist
     */
    public WindowClickBatchAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;

        ActionParams reader = ActionParams.of(params);
        JsonElement clicksElement = reader.get("clicks");
        if (clicksElement == null) {
            throw new IllegalArgumentException("params.clicks is required");
        }
        if (!clicksElement.isJsonArray()) {
            throw new IllegalArgumentException("params.clicks must be an array of window_click objects");
        }
        JsonArray array = clicksElement.getAsJsonArray();
        if (array.size() == 0) {
            throw new IllegalArgumentException("params.clicks must not be empty");
        }

        List<WindowClickSpec> parsed = new ArrayList<WindowClickSpec>(array.size());
        for (int index = 0; index < array.size(); index++) {
            parsed.add(WindowClickSpec.parse(array.get(index)));
        }
        this.clicks = Collections.unmodifiableList(parsed);

        this.delayTicks = reader.optIntInRange(
                "delayTicks",
                DEFAULT_DELAY_TICKS,
                MIN_DELAY_TICKS,
                MAX_DELAY_TICKS);
        this.closeWhenDone = reader.optBoolean("closeWhenDone", DEFAULT_CLOSE_WHEN_DONE);

        // Runtime state is validated only after the whole payload parsed, so a malformed request is always reported
        // as INVALID_REQUEST instead of depending on which container happens to be open.
        this.windowIds = new int[this.clicks.size()];
        for (int index = 0; index < this.clicks.size(); index++) {
            WindowClickSpec click = this.clicks.get(index);
            try {
                click.validateAgainst(host);
            } catch (ActionFailureException failure) {
                throw ActionFailureException.executionError(
                        "window_click_batch click #" + index + " cannot run: " + failure.getMessage());
            }
            this.windowIds[index] = click.resolveWindowId(host);
        }
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;
        if (this.waitRemaining > 0) {
            // idle tick: gives the server the time to answer the previous click transaction
            this.waitRemaining--;
            return false;
        }
        while (this.nextIndex < this.clicks.size()) {
            int index = this.nextIndex;
            ensureContainerStillValid(index);
            WindowClickSpec click = this.clicks.get(index);
            int windowId = this.windowIds[index];
            this.host.windowClick(windowId, click.slot, click.button, click.mode);
            this.clickResults.add(
                    click.toResultJson(
                            windowId,
                            this.host.cursorItemJson(),
                            click.isDropClick() ? null : this.host.containerSlotItemJson(click.slot)));
            this.nextIndex++;
            if (this.nextIndex >= this.clicks.size()) {
                break;
            }
            if (this.delayTicks > 0) {
                this.waitRemaining = this.delayTicks;
                return false;
            }
        }
        if (this.closeWhenDone && this.host.isGuiOpen()) {
            this.host.closeGui();
            this.guiClosed = true;
        }
        return true;
    }

    /**
     * @param index index of the click about to be executed
     * @throws ActionFailureException with {@code EXECUTION_ERROR} when the container GUI vanished / changed
     */
    private void ensureContainerStillValid(int index) {
        if (!this.host.isGuiContainerOpen()) {
            throw ActionFailureException.executionError(
                    "window_click_batch lost the container GUI before click #" + index + " (was the screen closed?)");
        }
        int current = this.host.currentWindowId();
        if (current != this.windowIds[index]) {
            throw ActionFailureException.executionError(
                    "window_click_batch window id changed before click #" + index + ": expected "
                            + this.windowIds[index]
                            + " but found "
                            + current);
        }
        this.clicks.get(index).validateSlotRange(this.host);
    }

    @Override
    public void abort(String reason) {
        // no simulated input is held by a container click; the already executed clicks stay executed
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        data.addProperty("windowId", this.windowIds.length == 0 ? -1 : this.windowIds[0]);
        data.addProperty("requestedClicks", this.clicks.size());
        data.addProperty("clicksPerformed", this.nextIndex);
        data.addProperty("delayTicks", this.delayTicks);
        data.addProperty("closeWhenDone", this.closeWhenDone);
        data.addProperty("guiClosed", this.guiClosed);
        data.addProperty("ticks", this.ticks);
        JsonArray results = BridgeJson.array();
        for (JsonObject clickResult : this.clickResults) {
            results.add(clickResult);
        }
        data.add("clicks", results);
        return data;
    }

    // ------------------------------------------------------------------
    // Test accessors
    // ------------------------------------------------------------------

    /**
     * @return the parsed clicks in execution order
     */
    public List<WindowClickSpec> getClicks() {
        return clicks;
    }

    /**
     * @return the requested inter click idle tick count
     */
    public int getDelayTicks() {
        return delayTicks;
    }

    /**
     * @return {@code true} when the GUI is closed after the final click
     */
    public boolean isCloseWhenDone() {
        return closeWhenDone;
    }

    /**
     * @return how many clicks have been executed so far
     */
    public int getClicksPerformed() {
        return nextIndex;
    }

    /**
     * @return the idle ticks still to wait before the next click
     */
    public int getWaitRemaining() {
        return waitRemaining;
    }

    /**
     * @return {@code true} when the action already closed the GUI
     */
    public boolean isGuiClosed() {
        return guiClosed;
    }

    /**
     * @return how many client ticks the action has been advanced
     */
    public int getTicks() {
        return ticks;
    }
}
