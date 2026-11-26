package com.gtnh.aibridge.action;

import java.util.Locale;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code mine_block} — breaks the block under the crosshair or at an explicit position (§5.4.4).
 *
 * <p>
 * Wire defaults (aligned with Python {@code MineBlockParams.to_params(exclude_defaults=True)}):
 * </p>
 * <ul>
 * <li>{@code pos}: optional {@code [x, y, z]}; when absent the current {@code mc.objectMouseOver} block hit is used and
 * a {@code MISS} crosshair fails fast with {@code EXECUTION_ERROR}.</li>
 * <li>{@code maxTicks}: default {@code 200} ({@code 1..72000}).</li>
 * <li>{@code expectedBlock}: optional registry id; a mismatch fails fast with {@code EXECUTION_ERROR}.</li>
 * </ul>
 *
 * <p>
 * Each tick first makes sure the head actually looks at the block (a stale rotation would make
 * {@code clickBlock / onPlayerDamageBlock} hit the wrong target), then {@code clickBlock} once, followed by
 * {@code onPlayerDamageBlock} + {@code swingItem} until the block is gone.
 * </p>
 *
 * <p>
 * <strong>1.1.0 instant-break detection:</strong> the action remembers the initial registry id and the initial
 * {@code Material.isReplaceable()} state of the target. The target is re-validated at the <em>start</em> of every tick
 * <strong>and</strong> right after the {@code clickBlock / onPlayerDamageBlock} calls of the same tick (before the
 * {@code maxTicks} budget is evaluated). As soon as the block turned into air, into a replaceable block (only when it
 * was not replaceable initially) or into a different registry id (the {@code redstone_ore} /
 * {@code lit_redstone_ore} pair is explicitly tolerated, a redstone ore lights up when it is punched) the action
 * finishes with {@code broken = true} in that very tick. Without that, leaves / tall grass / flowers and any
 * server-side instant break would leave the action spinning until {@code maxTicks}, i.e. exactly the case that used to
 * pin the queue slot.
 * </p>
 *
 * <p>
 * The reach distance comes from {@code mc.playerController.getBlockReachDistance()} plus the documented
 * {@link #REACH_TOLERANCE}; a target outside that budget fails with {@code OUT_OF_REACH} in the constructor and on
 * every tick (the player can walk away while the action is running). <strong>Every</strong> exit path — broken, timeout,
 * out of reach, throwable and {@link #abort(String)} — synchronously resets the in-progress breaking state and releases
 * the simulated {@code ATTACK} / {@code USE_ITEM} keys, so no input state can ever leak into the next action. A
 * {@code maxTicks} exhaustion raises {@link ActionFailureException} with code {@code ACTION_TIMEOUT}; the queue
 * forwards that code to the Python layer (§5.1).
 * </p>
 */
public final class MineBlockAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "mine_block";
    /** §5.4.4 default of {@code maxTicks}. */
    public static final int DEFAULT_MAX_TICKS = 200;
    /** Lower bound of {@code maxTicks}. */
    public static final int MIN_MAX_TICKS = 1;
    /** Upper bound of {@code maxTicks}. */
    public static final int MAX_MAX_TICKS = 72000;
    /**
     * Extra tolerance on top of {@code mc.playerController.getBlockReachDistance()} before the action declares the
     * target {@code OUT_OF_REACH}. See {@link BlockGeometry#REACH_TOLERANCE}.
     */
    public static final double REACH_TOLERANCE = BlockGeometry.REACH_TOLERANCE;

    private final ActionHost host;
    private final int[] pos;
    private final int maxTicks;
    private final String expectedBlock;
    /** Registry id of the target observed when the action was created. */
    private final String initialBlockId;
    /** {@code Material.isReplaceable()} of the target observed when the action was created. */
    private final boolean initialReplaceable;

    private final int side;
    private int ticks;
    private boolean clicked;
    private boolean broken;
    private boolean resetDone;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when the parameters are malformed (§5.4.4)
     * @throws ActionFailureException when there is no target block ({@code EXECUTION_ERROR}), {@code expectedBlock}
     *         does not match ({@code EXECUTION_ERROR}) or the target is out of reach ({@code OUT_OF_REACH})
     */
    public MineBlockAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;

        ActionParams reader = ActionParams.of(params);
        int[] requestedPos = reader.optIntVec3("pos");
        this.maxTicks = reader.optIntInRange("maxTicks", DEFAULT_MAX_TICKS, MIN_MAX_TICKS, MAX_MAX_TICKS);
        this.expectedBlock = reader.optString("expectedBlock", null);

        if (requestedPos != null) {
            this.pos = requestedPos;
            if (host.hasBlockCrosshair() && host.crosshairX() == requestedPos[0] && host.crosshairY() == requestedPos[1]
                    && host.crosshairZ() == requestedPos[2]) {
                this.side = host.crosshairSide();
            } else {
                this.side = BlockGeometry.sideFacingEye(
                        host.eyeX(),
                        host.eyeY(),
                        host.eyeZ(),
                        requestedPos[0],
                        requestedPos[1],
                        requestedPos[2]);
            }
        } else {
            if (!host.hasBlockCrosshair()) {
                throw ActionFailureException.executionError(
                        "mine_block without 'pos' needs the crosshair to be aimed at a block (currently MISS)");
            }
            this.pos = new int[] { host.crosshairX(), host.crosshairY(), host.crosshairZ() };
            this.side = host.crosshairSide();
        }

        if (host.isAirBlock(this.pos[0], this.pos[1], this.pos[2])) {
            throw ActionFailureException.executionError(
                    "mine_block target is already air at [" + this.pos[0] + ", " + this.pos[1] + ", " + this.pos[2] + "]");
        }
        this.initialBlockId = host.blockId(this.pos[0], this.pos[1], this.pos[2]);
        this.initialReplaceable = host.isReplaceableBlock(this.pos[0], this.pos[1], this.pos[2]);

        if (this.expectedBlock != null) {
            if (!matchesBlockId(this.initialBlockId, this.expectedBlock)) {
                throw ActionFailureException.executionError(
                        "expectedBlock mismatch: expected '" + this.expectedBlock + "' but found '"
                                + this.initialBlockId
                                + "'");
            }
        }
        double reach = host.blockReachDistance();
        double distance = distanceToTarget();
        if (distance > reach + REACH_TOLERANCE) {
            throw ActionFailureException.outOfReach(
                    "mine_block target is out of reach ("
                            + round(distance)
                            + " > "
                            + round(reach)
                            + " + "
                            + round(REACH_TOLERANCE)
                            + ")");
        }
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;
        try {
            // 1) the target may already be gone before this tick does anything (instant break by another entity, a
            // leaf that decayed, the server confirming the break of the previous tick, ...)
            if (isTargetBroken()) {
                this.broken = true;
                cleanup();
                return true;
            }
            // 2) the player can walk / fall away from the target while the action runs
            double reach = this.host.blockReachDistance();
            double distance = distanceToTarget();
            if (distance > reach + REACH_TOLERANCE) {
                throw ActionFailureException.outOfReach(
                        "mine_block target left the reach distance ("
                                + round(distance)
                                + " > "
                                + round(reach)
                                + " + "
                                + round(REACH_TOLERANCE)
                                + ")");
            }
            // 3) keep the crosshair glued to the block centre: a stale rotation makes the damage calls hit the wrong
            // block (and the server rejects the packet)
            aimAtBlock();
            if (!this.clicked) {
                this.clicked = true;
                this.host.clickBlock(this.pos[0], this.pos[1], this.pos[2], this.side);
            }
            this.host.onPlayerDamageBlock(this.pos[0], this.pos[1], this.pos[2], this.side);
            this.host.swingItem();
            // 4) same tick, before the maxTicks budget is evaluated: leaves / tall grass / instant break blocks are
            // already gone, so finish immediately instead of waiting for the timeout
            if (isTargetBroken()) {
                this.broken = true;
                cleanup();
                return true;
            }
            if (this.ticks >= this.maxTicks) {
                cleanup();
                throw ActionFailureException.timeout(
                        "mine_block did not break "
                                + this.host.blockId(this.pos[0], this.pos[1], this.pos[2])
                                + " within "
                                + this.maxTicks
                                + " ticks");
            }
            return false;
        } catch (RuntimeException runtimeException) {
            // an arbitrary tick failure (including the OUT_OF_REACH / ACTION_TIMEOUT above) must never leave the
            // breaking state or a simulated key behind
            cleanup();
            throw runtimeException;
        }
    }

    /**
     * @return {@code true} as soon as the target no longer is the block this action started to break
     */
    private boolean isTargetBroken() {
        int x = this.pos[0];
        int y = this.pos[1];
        int z = this.pos[2];
        if (this.host.isAirBlock(x, y, z)) {
            return true;
        }
        if (!this.initialReplaceable && this.host.isReplaceableBlock(x, y, z)) {
            return true;
        }
        return !sameBlockIdIgnoringRedstone(this.initialBlockId, this.host.blockId(x, y, z));
    }

    private double distanceToTarget() {
        return BlockGeometry
                .distanceToBlock(this.host.eyeX(), this.host.eyeY(), this.host.eyeZ(), this.pos[0], this.pos[1], this.pos[2]);
    }

    private void aimAtBlock() {
        double[] centre = BlockGeometry.centre(this.pos[0], this.pos[1], this.pos[2]);
        double deltaX = centre[0] - this.host.eyeX();
        double deltaY = centre[1] - this.host.eyeY();
        double deltaZ = centre[2] - this.host.eyeZ();
        float yaw = LookMath.yawTo(deltaX, deltaZ);
        if (Float.isNaN(yaw)) {
            yaw = this.host.yaw();
        }
        this.host.setRotation(LookMath.wrapAngleTo180(yaw), LookMath.pitchTo(deltaX, deltaY, deltaZ));
    }

    /**
     * Synchronously resets the in-progress breaking state and releases the simulated keys. Guarded for
     * {@link ActionHost#resetBlockRemoving()} (calling it twice is unnecessary) while the key release is always
     * enforced, because a stuck {@code ATTACK} / {@code USE_ITEM} key would keep the player mining / eating.
     */
    private void cleanup() {
        if (!this.resetDone) {
            this.resetDone = true;
            try {
                this.host.resetBlockRemoving();
            } catch (Throwable ignored) {
                // never let the cleanup break the action result
            }
        }
        releaseKey(ActionHost.Key.ATTACK);
        releaseKey(ActionHost.Key.USE_ITEM);
    }

    private void releaseKey(ActionHost.Key key) {
        try {
            this.host.setKeyState(key, false);
        } catch (Throwable ignored) {
            // never let the cleanup break the action result
        }
    }

    @Override
    public void abort(String reason) {
        cleanup();
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        JsonArray position = BridgeJson.array();
        position.add(BridgeJson.primitive((long) this.pos[0]));
        position.add(BridgeJson.primitive((long) this.pos[1]));
        position.add(BridgeJson.primitive((long) this.pos[2]));
        data.add("pos", position);
        data.addProperty("broken", this.broken);
        data.addProperty("ticks", this.ticks);
        data.addProperty("maxTicks", this.maxTicks);
        if (this.initialBlockId != null) {
            data.addProperty("block", this.initialBlockId);
        }
        data.addProperty("replaceable", this.initialReplaceable);
        if (this.expectedBlock != null) {
            data.addProperty("expectedBlock", this.expectedBlock);
        }
        return data;
    }

    /**
     * @param actual registry id reported by the world
     * @param expected value from the request
     * @return {@code true} when the ids match, allowing a shorthand without the {@code modid:} prefix
     */
    static boolean matchesBlockId(String actual, String expected) {
        if (actual == null || expected == null) {
            return false;
        }
        String actualNormalized = actual.trim().toLowerCase(Locale.ROOT);
        String expectedNormalized = expected.trim().toLowerCase(Locale.ROOT);
        if (actualNormalized.equals(expectedNormalized)) {
            return true;
        }
        return actualNormalized.endsWith(":" + expectedNormalized);
    }

    /**
     * Compares the initial and the current registry id, tolerating the vanilla
     * {@code redstone_ore -> lit_redstone_ore} (and back) transition that happens when a redstone ore is punched.
     *
     * @param initial registry id recorded by the constructor, may be {@code null}
     * @param current registry id reported by the world, may be {@code null}
     * @return {@code true} when the block is still the same one
     */
    static boolean sameBlockIdIgnoringRedstone(String initial, String current) {
        if (initial == null) {
            return current == null;
        }
        if (current == null) {
            return false;
        }
        if (initial.equalsIgnoreCase(current)) {
            return true;
        }
        return isRedstoneOreVariant(initial) && isRedstoneOreVariant(current);
    }

    /**
     * @param blockId registry id, may be {@code null}
     * @return {@code true} for {@code minecraft:redstone_ore} and {@code minecraft:lit_redstone_ore}
     */
    static boolean isRedstoneOreVariant(String blockId) {
        if (blockId == null) {
            return false;
        }
        String normalized = blockId.trim().toLowerCase(Locale.ROOT);
        if (normalized.startsWith("minecraft:")) {
            normalized = normalized.substring("minecraft:".length());
        }
        return "redstone_ore".equals(normalized) || "lit_redstone_ore".equals(normalized);
    }

    private static double round(double value) {
        return Math.round(value * 100.0D) / 100.0D;
    }

    // ------------------------------------------------------------------
    // Test accessors
    // ------------------------------------------------------------------

    /**
     * @return a copy of the resolved target block position
     */
    public int[] getTargetPos() {
        return new int[] { pos[0], pos[1], pos[2] };
    }

    /**
     * @return the resolved hit side
     */
    public int getSide() {
        return side;
    }

    /**
     * @return the tick budget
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
     * @return the registry id of the target observed when the action was created
     */
    public String getInitialBlockId() {
        return initialBlockId;
    }

    /**
     * @return {@code true} when the target was replaceable when the action was created
     */
    public boolean isInitialReplaceable() {
        return initialReplaceable;
    }
}
