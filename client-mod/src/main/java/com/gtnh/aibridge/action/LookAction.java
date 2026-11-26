package com.gtnh.aibridge.action;

import com.gtnh.aibridge.core.ITickAction;
import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;

/**
 * {@code look_at} — turns the head towards a world point or an explicit {@code yaw}/{@code pitch} (§5.4.1).
 *
 * <p>
 * Wire defaults (aligned with Python {@code LookAtParams.to_params(exclude_defaults=True)}):
 * </p>
 * <ul>
 * <li>{@code pos}: optional {@code [x, y, z]}. When <strong>all three</strong> numbers are integral, they are block
 * coordinates and the target becomes the block centre {@code (x + 0.5, y + 0.5, z + 0.5)}; fractional values are used
 * verbatim.</li>
 * <li>{@code yaw} + {@code pitch}: required together when {@code pos} is absent. {@code pitch} is clamped to
 * {@code [-90, 90]}.</li>
 * <li>{@code exact}: default {@code false}. When {@code true} the rotation is applied in one tick; otherwise it is
 * interpolated by {@code speedDegPerTick}.</li>
 * <li>{@code speedDegPerTick}: default {@code 25.0}.</li>
 * </ul>
 *
 * <p>
 * <strong>§5.2:</strong> the eye origin always comes from {@link ActionHost#eyeX()} / {@link ActionHost#eyeY()} /
 * {@link ActionHost#eyeZ()} (implemented with {@code player.getPosition(1.0F)}); {@code 1.62} is never added by hand
 * because the 1.7.10 client already stores the eye height in {@code posY}.
 * </p>
 */
public final class LookAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "look_at";
    /** §5.4.1 default of {@code exact}. */
    public static final boolean DEFAULT_EXACT = false;
    /** §5.4.1 default of {@code speedDegPerTick}. */
    public static final float DEFAULT_SPEED_DEG_PER_TICK = 25.0F;
    /** Largest accepted {@code speedDegPerTick}, keeps the interpolation terminating in one or two ticks. */
    public static final float MAX_SPEED_DEG_PER_TICK = 360.0F;

    private final ActionHost host;
    private final boolean exact;
    private final float speedDegPerTick;
    private final double[] target;
    private final float fixedYaw;
    private final float fixedPitch;
    private final int maxTicks;

    private int ticks;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when the parameters are malformed (§5.4.1)
     */
    public LookAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;

        ActionParams reader = ActionParams.of(params);
        double[] pos = reader.optVec3("pos");
        Double yawValue = reader.optionalDouble("yaw");
        Double pitchValue = reader.optionalDouble("pitch");
        if (pos == null && (yawValue == null || pitchValue == null)) {
            throw new IllegalArgumentException("look_at requires 'pos' or both 'yaw' and 'pitch'");
        }

        this.exact = reader.optBoolean("exact", DEFAULT_EXACT);
        double requestedSpeed = reader.optDouble("speedDegPerTick", DEFAULT_SPEED_DEG_PER_TICK);
        if (!(requestedSpeed > 0.0D) || Double.isInfinite(requestedSpeed)) {
            throw new IllegalArgumentException("params.speedDegPerTick must be a positive number");
        }
        this.speedDegPerTick = (float) Math.min(requestedSpeed, MAX_SPEED_DEG_PER_TICK);

        if (pos != null) {
            // integral coordinates are block coordinates: aim at the block centre (§5.4.1)
            this.target = ActionParams.isIntegralVec3(pos) ? new double[] { pos[0] + 0.5D, pos[1] + 0.5D, pos[2] + 0.5D }
                    : pos;
            this.fixedYaw = 0.0F;
            this.fixedPitch = 0.0F;
        } else {
            this.target = null;
            this.fixedYaw = (float) yawValue.doubleValue();
            this.fixedPitch = LookMath.clampPitch((float) pitchValue.doubleValue());
        }

        // worst case is a half turn on yaw plus a half turn on pitch
        this.maxTicks = this.exact ? 1 : (int) Math.ceil(LookMath.HALF_TURN / this.speedDegPerTick) + 4;
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;

        float targetYaw;
        float targetPitch;
        if (this.target == null) {
            targetYaw = this.fixedYaw;
            targetPitch = this.fixedPitch;
        } else {
            double deltaX = this.target[0] - this.host.eyeX();
            double deltaY = this.target[1] - this.host.eyeY();
            double deltaZ = this.target[2] - this.host.eyeZ();
            float computedYaw = LookMath.yawTo(deltaX, deltaZ);
            // a target straight above / below keeps the current heading
            targetYaw = Float.isNaN(computedYaw) ? this.host.yaw() : computedYaw;
            targetPitch = LookMath.pitchTo(deltaX, deltaY, deltaZ);
        }

        if (this.exact) {
            this.host.setRotation(LookMath.wrapAngleTo180(targetYaw), LookMath.clampPitch(targetPitch));
            return true;
        }

        float currentYaw = this.host.yaw();
        float currentPitch = this.host.pitch();
        boolean yawDone = LookMath.isWithinStep(currentYaw, targetYaw, this.speedDegPerTick);
        boolean pitchDone = Math.abs(targetPitch - currentPitch) <= this.speedDegPerTick;

        float newYaw = yawDone ? targetYaw : LookMath.stepTowards(currentYaw, targetYaw, this.speedDegPerTick);
        float newPitch;
        if (pitchDone) {
            newPitch = targetPitch;
        } else {
            newPitch = currentPitch + Math.signum(targetPitch - currentPitch) * this.speedDegPerTick;
            newPitch = LookMath.clampPitch(newPitch);
        }
        this.host.setRotation(LookMath.wrapAngleTo180(newYaw), newPitch);

        boolean done = yawDone && pitchDone;
        if (!done && this.ticks >= this.maxTicks) {
            // safety net: never spin forever if a host reports a rotation it does not keep
            this.host.setRotation(LookMath.wrapAngleTo180(targetYaw), LookMath.clampPitch(targetPitch));
            done = true;
        }
        return done;
    }

    @Override
    public void abort(String reason) {
        // rotation is not a simulated key: nothing to release
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        data.addProperty("yaw", this.host.yaw());
        data.addProperty("pitch", this.host.pitch());
        data.addProperty("ticks", this.ticks);
        data.addProperty("exact", this.exact);
        data.addProperty("speedDegPerTick", this.speedDegPerTick);
        return data;
    }

    // ------------------------------------------------------------------
    // Test accessors
    // ------------------------------------------------------------------

    /**
     * @return {@code true} when the rotation is applied in a single tick
     */
    public boolean isExact() {
        return exact;
    }

    /**
     * @return the interpolation step in degrees per tick
     */
    public float getSpeedDegPerTick() {
        return speedDegPerTick;
    }

    /**
     * @return the tick budget after which the rotation is snapped
     */
    public int getMaxTicks() {
        return maxTicks;
    }

    /**
     * @return how many client ticks the action has been advanced
     */
    public int getTicks() {
        return ticks;
    }

    /**
     * @return a copy of the world space target or {@code null} when yaw / pitch mode is used
     */
    public double[] getTarget() {
        return target == null ? null : new double[] { target[0], target[1], target[2] };
    }
}
