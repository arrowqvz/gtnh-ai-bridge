package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code oc_input} — injects text, Enter, Ctrl+C, or a key press into an open OpenComputers Screen (or generic text
 * GUI fallback) and waits {@code waitTicks} ticks to read back the updated OC screen {@code TextBuffer} (1.4.0).
 */
public final class OcInputAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "oc_input";
    /** Maximum single-call text payload length. */
    public static final int MAX_TEXT_LENGTH = 512;
    /** Default ticks to wait after sending input so OpenComputers can render fresh output. */
    public static final int DEFAULT_WAIT_TICKS = 5;
    /** Maximum allowed wait ticks. */
    public static final int MAX_WAIT_TICKS = 100;

    private final ActionHost host;
    private final String text;
    private final boolean enter;
    private final boolean ctrlC;
    private final Integer keyCode;
    private final int waitTicks;

    private boolean sent;
    private int waited;
    private JsonObject result;

    /**
     * @param host Minecraft facing host
     * @param params raw {@code params} object
     */
    public OcInputAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        this.text = reader.optString("text", null);
        this.ctrlC = reader.optBoolean("ctrlC", false);
        this.keyCode = reader.optionalInt("keyCode");
        boolean defaultEnter = this.text != null && !this.text.isEmpty();
        this.enter = reader.optBoolean("enter", defaultEnter);
        this.waitTicks = reader.optIntInRange("waitTicks", DEFAULT_WAIT_TICKS, 0, MAX_WAIT_TICKS);

        if ((this.text == null || this.text.isEmpty()) && !this.enter && !this.ctrlC && this.keyCode == null) {
            throw new IllegalArgumentException("oc_input requires at least one of 'text', 'enter', 'ctrlC', or 'keyCode'");
        }
        if (this.text != null && this.text.length() > MAX_TEXT_LENGTH) {
            throw new IllegalArgumentException("params.text length must be <= " + MAX_TEXT_LENGTH);
        }
        if (!host.isGuiOpen()) {
            throw ActionFailureException.executionError("oc_input requires an open OpenComputers or text GUI screen");
        }
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        if (!this.sent) {
            if (!this.host.isGuiOpen()) {
                throw ActionFailureException.executionError("GUI closed before oc_input executed");
            }
            this.sent = true;
            this.result = this.host.ocInput(this.text, this.enter, this.ctrlC, this.keyCode);
            if (this.result == null) {
                this.result = BridgeJson.object();
            }
            if (this.waitTicks <= 0) {
                attachScreenReadback();
                return true;
            }
            return false;
        }
        this.waited++;
        if (this.waited >= this.waitTicks) {
            attachScreenReadback();
            this.result.addProperty("waitedTicks", this.waited);
            return true;
        }
        return false;
    }

    private void attachScreenReadback() {
        if (this.result == null) {
            this.result = BridgeJson.object();
        }
        JsonObject screen = this.host.readOcScreen();
        if (screen != null) {
            this.result.add("oc", screen);
        }
    }

    @Override
    public void abort(String reason) {
        // nothing held down across ticks
    }

    @Override
    public JsonObject resultData() {
        return this.result == null ? BridgeJson.object() : this.result;
    }

    public String getText() {
        return text;
    }

    public boolean isEnter() {
        return enter;
    }

    public boolean isCtrlC() {
        return ctrlC;
    }

    public Integer getKeyCode() {
        return keyCode;
    }

    public int getWaitTicks() {
        return waitTicks;
    }
}
