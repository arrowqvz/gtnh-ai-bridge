package com.gtnh.aibridge.action;

import java.util.EnumSet;
import java.util.Locale;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code move_step} — takes a bounded walking step (§5.4.2).
 *
 * <p>
 * Wire defaults (aligned with Python {@code MoveStepParams.to_params(exclude_defaults=True)}):
 * {@code ticks = 10} ({@code 1..200}), {@code sprint = false}, {@code sneak = false}. Either {@code direction}
 * ({@code forward}, {@code back}, {@code left}, {@code right}, {@code jump}, {@code sneak}, {@code sprint}) or a
 * world space {@code dx} / {@code dz} vector ({@code [-10..10]}) must be present.
 * </p>
 *
 * <p>
 * Every pressed key binding is released when the action finishes <strong>and</strong> in {@link #abort(String)}: a
 * stranded {@code keyBindForward} would make the player walk away on its own after an F8 takeover.
 * </p>
 */
public final class MoveAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "move_step";
    /** §5.4.2 default of {@code ticks}. */
    public static final int DEFAULT_TICKS = 10;
    /** Lower bound of {@code ticks}. */
    public static final int MIN_TICKS = 1;
    /** Upper bound of {@code ticks}. */
    public static final int MAX_TICKS = 200;
    /** Lower bound of the {@code dx} / {@code dz} vector components. */
    public static final double MIN_VECTOR = -10.0D;
    /** Upper bound of the {@code dx} / {@code dz} vector components. */
    public static final double MAX_VECTOR = 10.0D;

    /** Relative walking direction understood by {@code move_step}. */
    public enum Direction {

        /** Walk forwards. */
        FORWARD,
        /** Walk backwards. */
        BACK,
        /** Strafe left. */
        LEFT,
        /** Strafe right. */
        RIGHT,
        /** Jump. */
        JUMP,
        /** Sneak in place. */
        SNEAK,
        /** Sprint forwards. */
        SPRINT;

        /**
         * @param value wire value (case insensitive)
         * @return the matching direction
         * @throws IllegalArgumentException when the value is unknown
         */
        public static Direction fromWire(String value) {
            if (value != null) {
                String normalized = value.trim().toUpperCase(Locale.ROOT);
                for (Direction direction : values()) {
                    if (direction.name().equals(normalized)) {
                        return direction;
                    }
                }
            }
            throw new IllegalArgumentException(
                    "params.direction must be one of forward, back, left, right, jump, sneak, sprint");
        }
    }

    private final ActionHost host;
    private final Direction direction;
    private final Double deltaX;
    private final Double deltaZ;
    private final int ticks;
    private final boolean sprint;
    private final boolean sneak;
    private final boolean jump;
    private final EnumSet<ActionHost.Key> pressed = EnumSet.noneOf(ActionHost.Key.class);

    private boolean started;
    private int elapsed;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when the parameters are malformed (§5.4.2)
     */
    public MoveAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;

        ActionParams reader = ActionParams.of(params);
        String directionValue = reader.optString("direction", null);
        this.deltaX = reader.optionalDouble("dx");
        this.deltaZ = reader.optionalDouble("dz");

        if (directionValue == null && this.deltaX == null && this.deltaZ == null) {
            throw new IllegalArgumentException("move_step requires 'direction' or a 'dx'/'dz' vector");
        }
        this.direction = directionValue == null ? null : Direction.fromWire(directionValue);
        if (this.deltaX != null && (this.deltaX.doubleValue() < MIN_VECTOR || this.deltaX.doubleValue() > MAX_VECTOR)) {
            throw new IllegalArgumentException("params.dx must be within [-10..10]");
        }
        if (this.deltaZ != null && (this.deltaZ.doubleValue() < MIN_VECTOR || this.deltaZ.doubleValue() > MAX_VECTOR)) {
            throw new IllegalArgumentException("params.dz must be within [-10..10]");
        }
        this.ticks = reader.optIntInRange("ticks", DEFAULT_TICKS, MIN_TICKS, MAX_TICKS);
        this.sprint = reader.optBoolean("sprint", false);
        this.sneak = reader.optBoolean("sneak", false);
        this.jump = reader.optBoolean("jump", false);
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        if (!this.started) {
            this.started = true;
            pressInitialKeys();
        }
        // Auto-swim: hold JUMP whenever the player is in water (unless explicitly sneaking) so
        // walking forward in water keeps the player buoyant and able to climb 1-block shore banks.
        if (!this.sneak && this.direction != Direction.SNEAK && this.host.isInWater()) {
            press(ActionHost.Key.JUMP);
        }
        this.elapsed++;
        if (this.elapsed >= this.ticks) {
            releaseKeys();
            return true;
        }
        return false;
    }

    private void pressInitialKeys() {
        if (this.direction != null) {
            switch (this.direction) {
                case FORWARD:
                    press(ActionHost.Key.FORWARD);
                    break;
                case BACK:
                    press(ActionHost.Key.BACK);
                    break;
                case LEFT:
                    press(ActionHost.Key.LEFT);
                    break;
                case RIGHT:
                    press(ActionHost.Key.RIGHT);
                    break;
                case JUMP:
                    press(ActionHost.Key.JUMP);
                    break;
                case SNEAK:
                    press(ActionHost.Key.SNEAK);
                    break;
                case SPRINT:
                    press(ActionHost.Key.FORWARD);
                    press(ActionHost.Key.SPRINT);
                    break;
                default:
                    break;
            }
        } else if (this.deltaX != null || this.deltaZ != null) {
            double x = this.deltaX == null ? 0.0D : this.deltaX.doubleValue();
            double z = this.deltaZ == null ? 0.0D : this.deltaZ.doubleValue();
            float yaw = LookMath.yawTo(x, z);
            if (!Float.isNaN(yaw)) {
                // face the requested world space vector, then walk forwards
                this.host.setRotation(LookMath.wrapAngleTo180(yaw), this.host.pitch());
                press(ActionHost.Key.FORWARD);
            }
        }
        if (this.sprint) {
            press(ActionHost.Key.SPRINT);
        }
        if (this.sneak) {
            press(ActionHost.Key.SNEAK);
        }
        if (this.jump) {
            press(ActionHost.Key.JUMP);
        }
    }

    private void press(ActionHost.Key key) {
        if (this.pressed.add(key)) {
            this.host.setKeyState(key, true);
        }
    }

    /**
     * Releases every key binding this action pressed.
     */
    private void releaseKeys() {
        for (ActionHost.Key key : ActionHost.Key.values()) {
            if (this.pressed.remove(key)) {
                this.host.setKeyState(key, false);
            }
        }
    }

    @Override
    public void abort(String reason) {
        this.started = true;
        releaseKeys();
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        if (this.direction != null) {
            data.addProperty("direction", this.direction.name().toLowerCase(Locale.ROOT));
        }
        if (this.deltaX != null) {
            data.addProperty("dx", this.deltaX.doubleValue());
        }
        if (this.deltaZ != null) {
            data.addProperty("dz", this.deltaZ.doubleValue());
        }
        data.addProperty("ticks", this.elapsed);
        data.addProperty("sprint", this.sprint);
        data.addProperty("sneak", this.sneak);
        data.addProperty("jump", this.jump);
        return data;
    }

    // ------------------------------------------------------------------
    // Test accessors
    // ------------------------------------------------------------------

    /**
     * @return the parsed direction or {@code null} when a {@code dx} / {@code dz} vector is used
     */
    public Direction getDirection() {
        return direction;
    }

    /**
     * @return the parsed {@code ticks} budget
     */
    public int getTicks() {
        return ticks;
    }

    /**
     * @return {@code true} when {@code sprint} was requested
     */
    public boolean isSprint() {
        return sprint;
    }

    /**
     * @return {@code true} when {@code sneak} was requested
     */
    public boolean isSneak() {
        return sneak;
    }

    /**
     * @return {@code true} when {@code jump} was requested alongside movement
     */
    public boolean isJump() {
        return jump;
    }

    /**
     * @return the keys currently held down by this action
     */
    public EnumSet<ActionHost.Key> getPressedKeys() {
        return this.pressed.isEmpty() ? EnumSet.noneOf(ActionHost.Key.class) : EnumSet.copyOf(this.pressed);
    }
}
