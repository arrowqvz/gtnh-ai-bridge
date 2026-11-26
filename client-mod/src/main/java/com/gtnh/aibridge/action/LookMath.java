package com.gtnh.aibridge.action;

/**
 * Pure 1.7.10 look math shared by the actions (no {@code net.minecraft.*} dependency, so it is unit testable).
 *
 * <p>
 * The formulas mirror what {@code EntityLivingBase} / {@code EntityLookHelper} use in 1.7.10:
 * {@code yaw = atan2(dz, dx) - 90°} and {@code pitch = -atan2(dy, sqrt(dx² + dz²))}, both in degrees. Minecraft yaw
 * {@code 0} faces {@code +Z}, {@code 90} faces {@code -X} and {@code -90} faces {@code +X}.
 * </p>
 */
public final class LookMath {

    /** Half turn in degrees. */
    public static final float HALF_TURN = 180.0F;
    /** Full turn in degrees. */
    public static final float FULL_TURN = 360.0F;
    /** Lowest pitch Minecraft accepts. */
    public static final float PITCH_MIN = -90.0F;
    /** Highest pitch Minecraft accepts. */
    public static final float PITCH_MAX = 90.0F;

    private static final double DEGREES_PER_RADIAN = 180.0D / Math.PI;

    private LookMath() {}

    /**
     * Wraps an angle into {@code (-180, 180]}, exactly like {@code MathHelper.wrapAngleTo180_float}.
     *
     * @param angle angle in degrees
     * @return the wrapped angle
     */
    public static float wrapAngleTo180(float angle) {
        float wrapped = angle % FULL_TURN;
        if (wrapped >= HALF_TURN) {
            wrapped -= FULL_TURN;
        }
        if (wrapped < -HALF_TURN) {
            wrapped += FULL_TURN;
        }
        return wrapped;
    }

    /**
     * @param pitch pitch in degrees
     * @return the pitch clamped to {@code [-90, 90]}
     */
    public static float clampPitch(float pitch) {
        if (pitch < PITCH_MIN) {
            return PITCH_MIN;
        }
        if (pitch > PITCH_MAX) {
            return PITCH_MAX;
        }
        return pitch;
    }

    /**
     * @param deltaX target X minus eye X
     * @param deltaZ target Z minus eye Z
     * @return the yaw that looks along {@code (deltaX, deltaZ)}; {@code NaN} when both are zero
     */
    public static float yawTo(double deltaX, double deltaZ) {
        if (Math.abs(deltaX) < 1.0E-9D && Math.abs(deltaZ) < 1.0E-9D) {
            return Float.NaN;
        }
        return (float) (Math.atan2(deltaZ, deltaX) * DEGREES_PER_RADIAN) - 90.0F;
    }

    /**
     * @param deltaX target X minus eye X
     * @param deltaY target Y minus eye Y
     * @param deltaZ target Z minus eye Z
     * @return the pitch that looks along the given delta, clamped to {@code [-90, 90]}
     */
    public static float pitchTo(double deltaX, double deltaY, double deltaZ) {
        double horizontal = Math.sqrt(deltaX * deltaX + deltaZ * deltaZ);
        float pitch = (float) (-(Math.atan2(deltaY, horizontal) * DEGREES_PER_RADIAN));
        return clampPitch(pitch);
    }

    /**
     * Moves {@code current} towards {@code target} by at most {@code maxStep} degrees, taking the short way around.
     *
     * @param current current angle in degrees
     * @param target target angle in degrees
     * @param maxStep maximum absolute step in degrees (must be {@code > 0})
     * @return the new angle, or {@code target} when it is within one step
     */
    public static float stepTowards(float current, float target, float maxStep) {
        float delta = wrapAngleTo180(target - current);
        if (Math.abs(delta) <= maxStep) {
            return target;
        }
        return wrapAngleTo180(current + Math.signum(delta) * maxStep);
    }

    /**
     * @param current current angle in degrees
     * @param target target angle in degrees
     * @param maxStep maximum absolute step in degrees
     * @return {@code true} when one more step reaches the target
     */
    public static boolean isWithinStep(float current, float target, float maxStep) {
        return Math.abs(wrapAngleTo180(target - current)) <= maxStep;
    }
}
