package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code use_item} — uses / holds the currently selected item (§5.4.6).
 *
 * <p>
 * Wire defaults (aligned with Python {@code UseItemParams.to_params(exclude_defaults=True)}): {@code ticks = 1}
 * ({@code 1..200}) and {@code release = true}.
 * </p>
 *
 * <p>
 * GTNH food is eaten over several ticks, so the action presses {@code keyBindUseItem} on the first tick, calls
 * {@code playerController.sendUseItem(...)} once and then keeps the key held for {@code ticks} client ticks. When the
 * budget is exhausted and {@code release} is {@code true}, the key is released and
 * {@code playerController.onStoppedUsingItem(...)} is called so the server stops the use action (eating / drinking /
 * charging) cleanly.
 * </p>
 */
public final class UseItemAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "use_item";
    /** §5.4.6 default of {@code ticks}. */
    public static final int DEFAULT_TICKS = 1;
    /** Lower bound of {@code ticks}. */
    public static final int MIN_TICKS = 1;
    /** Upper bound of {@code ticks}. */
    public static final int MAX_TICKS = 200;
    /** §5.4.6 default of {@code release}. */
    public static final boolean DEFAULT_RELEASE = true;

    private final ActionHost host;
    private final int ticks;
    private final boolean release;
    private final boolean sneak;

    private boolean started;
    private int elapsed;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when {@code ticks} is outside {@code 1..200}
     */
    public UseItemAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        this.ticks = reader.optIntInRange("ticks", DEFAULT_TICKS, MIN_TICKS, MAX_TICKS);
        this.release = reader.optBoolean("release", DEFAULT_RELEASE);
        this.sneak = reader.optBoolean("sneak", false);
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        if (!this.started) {
            this.started = true;
            if (this.sneak) {
                this.host.setKeyState(ActionHost.Key.SNEAK, true);
            }
            this.host.setKeyState(ActionHost.Key.USE_ITEM, true);
            this.host.sendUseItem();
        }
        this.elapsed++;
        if (this.elapsed < this.ticks) {
            return false;
        }
        if (this.release) {
            this.host.setKeyState(ActionHost.Key.USE_ITEM, false);
            this.host.stopUsingItem();
        }
        if (this.sneak) {
            this.host.setKeyState(ActionHost.Key.SNEAK, false);
        }
        return true;
    }

    @Override
    public void abort(String reason) {
        this.started = true;
        if (this.release) {
            this.host.setKeyState(ActionHost.Key.USE_ITEM, false);
            this.host.stopUsingItem();
        }
        if (this.sneak) {
            this.host.setKeyState(ActionHost.Key.SNEAK, false);
        }
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        data.addProperty("ticks", this.elapsed);
        data.addProperty("release", this.release);
        data.addProperty("sneak", this.sneak);
        return data;
    }

    /**
     * @return {@code true} when sneak is held while using the item (e.g. EnderIO Travel Staff blink)
     */
    public boolean isSneak() {
        return sneak;
    }

    /**
     * @return the requested hold duration in client ticks
     */
    public int getTicks() {
        return ticks;
    }

    /**
     * @return {@code true} when the use key is released at the end
     */
    public boolean isRelease() {
        return release;
    }

    /**
     * @return how many client ticks the action has been advanced
     */
    public int getElapsed() {
        return elapsed;
    }
}
