package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code gui_click} — generic mouse click or key press on any currently open {@code GuiScreen} (including non-container
 * BetterQuesting or ModularUI screens) (1.3.0).
 */
public final class GuiClickAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "gui_click";
    /** Default mouse button (left click). */
    public static final int DEFAULT_BUTTON = 0;

    private final ActionHost host;
    private final Double x;
    private final Double y;
    private final boolean normalized;
    private final int button;
    private final Integer keyCode;
    private final Character keyChar;

    private boolean performed;
    private JsonObject result;

    /**
     * @param host Minecraft facing host
     * @param params raw {@code params} object
     */
    public GuiClickAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        this.x = reader.optionalDouble("x");
        this.y = reader.optionalDouble("y");
        this.normalized = reader.optBoolean("normalized", false);
        this.button = reader.optIntInRange("button", DEFAULT_BUTTON, 0, 2);
        this.keyCode = reader.optionalInt("keyCode");
        String rawChar = reader.optString("keyChar", null);
        this.keyChar = (rawChar != null && !rawChar.isEmpty()) ? Character.valueOf(rawChar.charAt(0)) : null;

        if (this.keyCode == null && (this.x == null || this.y == null)) {
            throw new IllegalArgumentException("gui_click requires 'x' and 'y', or 'keyCode'");
        }
        if (this.normalized && (this.x != null || this.y != null)) {
            if (this.x == null || this.y == null || this.x.doubleValue() < 0.0D || this.x.doubleValue() > 1.0D
                    || this.y.doubleValue() < 0.0D || this.y.doubleValue() > 1.0D) {
                throw new IllegalArgumentException("normalized 'x' and 'y' must be within [0.0..1.0]");
            }
        }
        if (!host.isGuiOpen()) {
            throw ActionFailureException.executionError("gui_click requires an open GUI screen");
        }
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        if (this.performed) {
            return true;
        }
        if (!this.host.isGuiOpen()) {
            throw ActionFailureException.executionError("GUI closed before gui_click executed");
        }
        this.performed = true;
        this.result = this.host.guiClick(
                this.x == null ? 0.0D : this.x.doubleValue(),
                this.y == null ? 0.0D : this.y.doubleValue(),
                this.normalized,
                this.button,
                this.keyCode,
                this.keyChar);
        if (this.result == null) {
            this.result = BridgeJson.object();
        }
        return true;
    }

    @Override
    public void abort(String reason) {
        // single-tick UI dispatch
    }

    @Override
    public JsonObject resultData() {
        return this.result == null ? BridgeJson.object() : this.result;
    }

    public Double getX() {
        return x;
    }

    public Double getY() {
        return y;
    }

    public boolean isNormalized() {
        return normalized;
    }

    public int getButton() {
        return button;
    }

    public Integer getKeyCode() {
        return keyCode;
    }
}
