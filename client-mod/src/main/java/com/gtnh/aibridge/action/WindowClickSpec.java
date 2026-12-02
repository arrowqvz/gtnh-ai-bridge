package com.gtnh.aibridge.action;

import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;

/**
 * One parsed and validated {@code window_click} payload, shared by {@link WindowClickAction} and
 * {@link WindowClickBatchAction} (§5.4.7 / §5.4.8).
 *
 * <p>
 * Wire defaults (aligned with Python {@code WindowClickParams.to_params(exclude_defaults=True)}):
 * </p>
 * <ul>
 * <li>{@code slot}: required; {@code -999} (click outside the GUI) or {@code 0..containerSlotCount-1}.</li>
 * <li>{@code button}: default {@code 0} ({@code 0..8}; {@code 0..2} mouse buttons, {@code 0..8} hotbar swap index when
 * {@code mode == 2}).</li>
 * <li>{@code mode}: default {@code 0} ({@code 0..6}, {@code 0} = left click, {@code 1} = right click,
 * {@code 2} = number key, {@code 3} = pick block, {@code 4} = drop, {@code 5}/{@code 6} = drag).</li>
 * <li>{@code windowId}: optional; when present it must match the open {@code GuiContainer} window id.</li>
 * </ul>
 *
 * <p>
 * Parsing errors (a missing field, a value outside the documented range) are reported as
 * {@link IllegalArgumentException}, which {@link com.gtnh.aibridge.core.MainThreadTaskQueue} maps to
 * {@code INVALID_REQUEST} (§5.1). State problems (no container GUI, stale window id, slot that does not exist in the
 * open container) are reported as {@link ActionFailureException} with {@code EXECUTION_ERROR}, exactly like §5.4.7
 * asks.
 * </p>
 */
final class WindowClickSpec {

    /** §5.4.7 default of {@code button}. */
    static final int DEFAULT_BUTTON = 0;
    /** §5.4.7 lower bound of {@code button}. */
    static final int MIN_BUTTON = 0;
    /** §5.4.7 upper bound of {@code button} ({@code 0..2} mouse buttons, {@code 0..8} hotbar swap slots). */
    static final int MAX_BUTTON = 8;
    /** §5.4.7 default of {@code mode}. */
    static final int DEFAULT_MODE = 0;
    /** §5.4.7 lower bound of {@code mode}. */
    static final int MIN_MODE = 0;
    /** §5.4.7 upper bound of {@code mode}. */
    static final int MAX_MODE = 6;
    /** Sentinel slot that clicks outside the GUI (1.7.10 {@code -999}). */
    static final int DROP_SLOT = -999;

    /** Optional requested window id, {@code null} when the field was absent. */
    final Integer windowId;
    /** Slot to click, {@link #DROP_SLOT} or {@code >= 0}. */
    final int slot;
    /** Mouse button ({@code 0..2}) or hotbar swap index ({@code 0..8}). */
    final int button;
    /** Click mode, {@code 0..6}. */
    final int mode;

    private WindowClickSpec(Integer windowId, int slot, int button, int mode) {
        this.windowId = windowId;
        this.slot = slot;
        this.button = button;
        this.mode = mode;
    }

    /**
     * Parses one {@code window_click} object. Only the JSON shape and the documented ranges are validated here; the
     * runtime state (open GUI, window id, slot count) is validated by {@link #validateAgainst(ActionHost)}.
     *
     * @param params raw {@code window_click} params object, may be {@code null} (then {@code slot} is missing and the
     *        call fails)
     * @return the parsed click
     * @throws IllegalArgumentException when {@code slot} is missing or a field is malformed / out of range
     */
    static WindowClickSpec parse(JsonObject params) {
        ActionParams reader = ActionParams.of(params);
        int slot = reader.requiredInt("slot");
        if (slot != DROP_SLOT && slot < 0) {
            throw new IllegalArgumentException("params.slot must be -999 or a slot number >= 0");
        }
        int button = reader.optIntInRange("button", DEFAULT_BUTTON, MIN_BUTTON, MAX_BUTTON);
        int mode = reader.optIntInRange("mode", DEFAULT_MODE, MIN_MODE, MAX_MODE);
        Integer windowId = reader.optionalInt("windowId");
        return new WindowClickSpec(windowId, slot, button, mode);
    }

    /**
     * @param params raw click object, must not be {@code null}
     * @return the parsed click
     * @throws IllegalArgumentException when the element is not a JSON object
     */
    static WindowClickSpec parse(JsonElement params) {
        if (params == null || !params.isJsonObject()) {
            throw new IllegalArgumentException("params.clicks entries must be window_click objects");
        }
        return parse(params.getAsJsonObject());
    }

    /**
     * Validates this click against the current client state (§5.4.7): the container GUI must be open, an explicit
     * {@code windowId} must match and the slot must exist.
     *
     * @param host Minecraft facing host
     * @throws ActionFailureException with {@code EXECUTION_ERROR} when the state does not allow the click
     */
    void validateAgainst(ActionHost host) {
        if (!host.isGuiContainerOpen()) {
            throw ActionFailureException.executionError(
                    "window_click requires an open container GUI, but no GuiContainer is open");
        }
        int current = host.currentWindowId();
        if (this.windowId != null && this.windowId.intValue() != current) {
            throw ActionFailureException.executionError(
                    "windowId mismatch: requested " + this.windowId.intValue() + " but the open container is " + current);
        }
        validateSlotRange(host);
    }

    /**
     * @param host Minecraft facing host
     * @throws ActionFailureException with {@code EXECUTION_ERROR} when the slot does not exist in the open container
     */
    void validateSlotRange(ActionHost host) {
        if (this.slot == DROP_SLOT) {
            return;
        }
        int count = host.containerSlotCount();
        if (this.slot < 0 || this.slot >= count) {
            throw ActionFailureException.executionError(
                    "slot " + this.slot + " is outside the open container (0.." + Math.max(count - 1, 0) + ")");
        }
    }

    /**
     * @param host Minecraft facing host
     * @return the effective window id to click: the requested one, or the window id of the open container
     */
    int resolveWindowId(ActionHost host) {
        return this.windowId == null ? host.currentWindowId() : this.windowId.intValue();
    }

    /**
     * @return {@code true} when this click clicks outside the GUI ({@code slot = -999})
     */
    boolean isDropClick() {
        return this.slot == DROP_SLOT;
    }

    /**
     * Builds the {@code resultData} entry of one executed click (§5.4.7).
     *
     * @param windowId window id the click was sent to
     * @param cursorItem item on the cursor after the click, may be {@code null}
     * @param slotItem item in the clicked slot after the click, may be {@code null}
     * @return the result object
     */
    JsonObject toResultJson(int windowId, JsonObject cursorItem, JsonObject slotItem) {
        JsonObject result = BridgeJson.object();
        result.addProperty("windowId", windowId);
        result.addProperty("slot", this.slot);
        result.addProperty("button", this.button);
        result.addProperty("mode", this.mode);
        result.add("cursorItem", cursorItem == null ? JsonNull.INSTANCE : cursorItem);
        result.add("slotItem", slotItem == null ? JsonNull.INSTANCE : slotItem);
        return result;
    }
}
