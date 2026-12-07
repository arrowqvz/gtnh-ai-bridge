package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code set_flight} — toggles player flight via vanilla {@code PlayerCapabilities.isFlying} +
 * {@code sendPlayerAbilities()} (1.4.0).
 *
 * <p>
 * Works cleanly with creative flight, Angel Ring, GraviSuite, Avaritia Infinity Armor, Draconic Armor, etc., without
 * any server-side mod or custom network packets. When taking off ({@code flying = true}), optionally holds
 * {@code JUMP} for {@code liftTicks} (default {@code 3}) so the player lifts cleanly off the ground.
 * </p>
 */
public final class SetFlightAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "set_flight";
    /** Default ticks to hold JUMP when taking off so ground contact does not immediately cancel flight. */
    public static final int DEFAULT_LIFT_TICKS = 3;
    /** Maximum allowed lift ticks. */
    public static final int MAX_LIFT_TICKS = 20;

    private final ActionHost host;
    private final boolean flying;
    private final int liftTicks;

    private boolean started;
    private int elapsedLift;
    private boolean holdingJump;
    private JsonObject result;

    /**
     * @param host Minecraft facing host
     * @param params raw {@code params} object ({@code flying}: required boolean, {@code liftTicks}: optional 0..20)
     */
    public SetFlightAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        if (!reader.has("flying")) {
            throw new IllegalArgumentException("params.flying (boolean) is required");
        }
        this.flying = reader.optBoolean("flying", false);
        int defaultLift = this.flying ? DEFAULT_LIFT_TICKS : 0;
        this.liftTicks = reader.optIntInRange("liftTicks", defaultLift, 0, MAX_LIFT_TICKS);
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        if (!this.started) {
            this.started = true;
            this.result = this.host.setFlight(this.flying);
            if (this.result == null) {
                this.result = BridgeJson.object();
            }
            if (this.flying && this.liftTicks > 0) {
                this.holdingJump = true;
                this.host.setKeyState(ActionHost.Key.JUMP, true);
                return false;
            }
            return true;
        }
        if (this.holdingJump) {
            this.elapsedLift++;
            if (this.elapsedLift >= this.liftTicks) {
                this.holdingJump = false;
                this.host.setKeyState(ActionHost.Key.JUMP, false);
                // Re-assert flight state after lift ticks in case ground contact cleared it on tick 1
                this.result = this.host.setFlight(true);
                if (this.result == null) {
                    this.result = BridgeJson.object();
                }
                this.result.addProperty("liftTicks", this.elapsedLift);
                return true;
            }
            return false;
        }
        return true;
    }

    @Override
    public void abort(String reason) {
        if (this.holdingJump) {
            this.holdingJump = false;
            this.host.setKeyState(ActionHost.Key.JUMP, false);
        }
    }

    @Override
    public JsonObject resultData() {
        return this.result == null ? BridgeJson.object() : this.result;
    }

    public boolean isFlyingWanted() {
        return flying;
    }

    public int getLiftTicks() {
        return liftTicks;
    }
}
