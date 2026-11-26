package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.FramebufferCapturer;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code screenshot} — captures the OpenGL framebuffer to a compressed PNG file without requiring the game window to
 * be focused or topmost (1.2.0).
 *
 * <p>
 * Wire defaults:
 * </p>
 * <ul>
 * <li>{@code outputPath}: optional string; when omitted defaults to {@code ai-brain/runtime/latest_view.png}.</li>
 * <li>{@code maxDimension}: default {@code 1280} ({@code 160..4096}).</li>
 * <li>{@code maxTicks}: default {@code 60} ({@code 1..200}) — maximum client ticks to wait for the next
 * {@code RenderTickEvent (Phase.END)} frame.</li>
 * </ul>
 */
public final class ScreenshotAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "screenshot";
    /** Default maximum dimension of the saved PNG. */
    public static final int DEFAULT_MAX_DIMENSION = FramebufferCapturer.DEFAULT_MAX_DIMENSION;
    /** Default client tick budget while waiting for a render frame. */
    public static final int DEFAULT_MAX_TICKS = 60;
    /** Minimum allowed {@code maxTicks}. */
    public static final int MIN_MAX_TICKS = 1;
    /** Maximum allowed {@code maxTicks}. */
    public static final int MAX_MAX_TICKS = 200;

    private final ActionHost host;
    private final String outputPath;
    private final int maxDimension;
    private final int maxTicks;

    private String captureId;
    private int ticks;
    private JsonObject result;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     */
    public ScreenshotAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        String rawPath = reader.optString("outputPath", null);
        this.outputPath = rawPath != null && !rawPath.trim().isEmpty() ? rawPath.trim() : null;
        this.maxDimension = reader.optIntInRange(
                "maxDimension",
                DEFAULT_MAX_DIMENSION,
                FramebufferCapturer.MIN_MAX_DIMENSION,
                FramebufferCapturer.MAX_MAX_DIMENSION);
        this.maxTicks = reader.optIntInRange("maxTicks", DEFAULT_MAX_TICKS, MIN_MAX_TICKS, MAX_MAX_TICKS);
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;
        if (this.captureId == null) {
            this.captureId = this.host.requestScreenshot(this.outputPath, this.maxDimension);
        }
        JsonObject ready = this.host.pollScreenshot(this.captureId);
        if (ready != null) {
            ready.addProperty("ticksWaited", this.ticks);
            this.result = ready;
            this.captureId = null;
            return true;
        }
        if (this.ticks >= this.maxTicks) {
            cleanup();
            throw ActionFailureException.timeout(
                    "screenshot timed out after " + this.maxTicks
                            + " ticks waiting for a render frame (ensure the game window is not minimized)");
        }
        return false;
    }

    @Override
    public void abort(String reason) {
        cleanup();
    }

    private void cleanup() {
        String id = this.captureId;
        this.captureId = null;
        if (id != null) {
            try {
                this.host.cancelScreenshot(id);
            } catch (Throwable ignored) {
                // best effort
            }
        }
    }

    @Override
    public JsonObject resultData() {
        return this.result == null ? BridgeJson.object() : this.result;
    }

    public String getOutputPath() {
        return outputPath;
    }

    public int getMaxDimension() {
        return maxDimension;
    }

    public int getMaxTicks() {
        return maxTicks;
    }

    public int getTicks() {
        return ticks;
    }
}
