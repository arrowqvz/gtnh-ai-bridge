package com.gtnh.aibridge.action;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code interact_block} — right-clicks the block under the crosshair or at an explicit position (§5.4.5).
 *
 * <p>
 * Wire defaults (aligned with Python {@code InteractBlockParams.to_params(exclude_defaults=True)}):
 * </p>
 * <ul>
 * <li>{@code pos}: optional {@code [x, y, z]}; defaults to the current {@code mc.objectMouseOver} block hit
 * ({@code EXECUTION_ERROR} when the crosshair does not hit a block).</li>
 * <li>{@code side}: optional {@code 0..5}; defaults to the crosshair side when the crosshair hits the same block,
 * otherwise to the face that points towards the player's eye.</li>
 * <li>{@code sneak}: default {@code false}. When {@code true} the action holds {@code keyBindSneak} for
 * <strong>one full tick before</strong> calling {@code onPlayerRightClick}, which is what GTNH wrench / cover /
 * workbench interactions require (a shift state that is only set in the same tick is not visible to
 * {@code ItemScrewdriver} style handlers). The key is released on completion and in {@link #abort(String)}.</li>
 * </ul>
 *
 * <p>
 * <strong>Directional machine safety:</strong> before {@code onPlayerRightClick} the head is rotated
 * ({@link ActionHost#setRotation(float, float)}) so the crosshair rays exactly through the centre of the requested
 * face. Without that the server would see the <em>previous</em> rotation of the packet and GT machines / furnaces
 * would be oriented the wrong way (or an anti-cheat would flag the teleporting rotation). When the click is accepted
 * ({@code true}) the action calls {@link ActionHost#swingItem()}, mirroring {@code Minecraft.clickMouse()} which swings
 * the arm only for an accepted right click.
 * </p>
 */
public final class InteractBlockAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "interact_block";
    /** §5.4.5 default of {@code sneak}. */
    public static final boolean DEFAULT_SNEAK = false;
    /** Number of ticks the sneak key is held before the right click when {@code sneak = true}. */
    public static final int SNEAK_PRESS_TICKS = 1;

    private final ActionHost host;
    private final int[] pos;
    private final int side;
    private final boolean sneak;

    private int ticks;
    private boolean sneakPressed;
    private boolean clicked;
    private boolean success;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when the parameters are malformed (§5.4.5)
     * @throws ActionFailureException when there is no target block ({@code EXECUTION_ERROR}) or it is out of reach
     *         ({@code OUT_OF_REACH})
     */
    public InteractBlockAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;

        ActionParams reader = ActionParams.of(params);
        int[] requestedPos = reader.optIntVec3("pos");
        Integer requestedSide = reader.optionalInt("side");
        if (requestedSide != null && (requestedSide.intValue() < 0 || requestedSide.intValue() > 5)) {
            throw new IllegalArgumentException("params.side must be within [0..5]");
        }
        this.sneak = reader.optBoolean("sneak", DEFAULT_SNEAK);

        if (requestedPos != null) {
            this.pos = requestedPos;
            if (requestedSide != null) {
                this.side = requestedSide.intValue();
            } else if (host.hasBlockCrosshair() && host.crosshairX() == requestedPos[0]
                    && host.crosshairY() == requestedPos[1]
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
                        "interact_block without 'pos' needs the crosshair to be aimed at a block (currently MISS)");
            }
            this.pos = new int[] { host.crosshairX(), host.crosshairY(), host.crosshairZ() };
            this.side = requestedSide != null ? requestedSide.intValue() : host.crosshairSide();
        }

        if (host.isAirBlock(this.pos[0], this.pos[1], this.pos[2])) {
            throw ActionFailureException.executionError(
                    "interact_block target is air at [" + this.pos[0] + ", " + this.pos[1] + ", " + this.pos[2] + "]");
        }
        double reach = host.blockReachDistance();
        double distance = BlockGeometry.distanceToBlock(
                host.eyeX(),
                host.eyeY(),
                host.eyeZ(),
                this.pos[0],
                this.pos[1],
                this.pos[2]);
        if (distance > reach + BlockGeometry.REACH_TOLERANCE) {
            throw ActionFailureException.outOfReach(
                    "interact_block target is out of reach (" + Math.round(distance * 100.0D) / 100.0D + " > "
                            + Math.round(reach * 100.0D) / 100.0D + " + " + BlockGeometry.REACH_TOLERANCE + ")");
        }
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;
        if (this.sneak && !this.sneakPressed) {
            // hold sneak for a full tick first so GTNH items see the shift state when they handle the click
            this.sneakPressed = true;
            this.host.setKeyState(ActionHost.Key.SNEAK, true);
            return false;
        }
        if (this.clicked) {
            return true;
        }
        double[] hit = BlockGeometry.faceCentre(this.pos[0], this.pos[1], this.pos[2], this.side);
        this.clicked = true;
        aimAtFaceCentre(hit);
        this.success = this.host.rightClickBlock(this.pos[0], this.pos[1], this.pos[2], this.side, hit[0], hit[1], hit[2]);
        if (this.success) {
            // 1.7.10 Minecraft.clickMouse() swings the arm for every accepted right click; without it the server sees
            // no animation and some GT / anti-cheat paths treat the interaction as forged.
            this.host.swingItem();
        }
        releaseSneak();
        return true;
    }

    /**
     * Rotates the head so the crosshair ray goes through the centre of the target face.
     *
     * <p>
     * Directional GTNH machines (furnaces, GT machine casings, ...) derive their facing from
     * {@code player.rotationYaw} evaluated on the <em>server</em> when the right click packet arrives. Without this
     * alignment the server would still see the previous rotation, so the machine would face the wrong way (or an
     * anti-cheat would flag the rotation jump). The pitch is clamped to {@code [-90, 90]} by {@link LookMath}.
     * </p>
     *
     * @param hit exact face centre hit vector
     */
    private void aimAtFaceCentre(double[] hit) {
        double deltaX = hit[0] - this.host.eyeX();
        double deltaY = hit[1] - this.host.eyeY();
        double deltaZ = hit[2] - this.host.eyeZ();
        float yaw = LookMath.yawTo(deltaX, deltaZ);
        if (Float.isNaN(yaw)) {
            // the eye sits exactly on the face centre: keep the current heading, only re-aim the pitch
            yaw = this.host.yaw();
        }
        this.host.setRotation(LookMath.wrapAngleTo180(yaw), LookMath.pitchTo(deltaX, deltaY, deltaZ));
    }

    private void releaseSneak() {
        if (this.sneakPressed) {
            this.sneakPressed = false;
            this.host.setKeyState(ActionHost.Key.SNEAK, false);
        }
    }

    @Override
    public void abort(String reason) {
        releaseSneak();
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        JsonArray position = BridgeJson.array();
        position.add(BridgeJson.primitive((long) this.pos[0]));
        position.add(BridgeJson.primitive((long) this.pos[1]));
        position.add(BridgeJson.primitive((long) this.pos[2]));
        data.add("pos", position);
        data.addProperty("side", this.side);
        data.addProperty("sneak", this.sneak);
        data.addProperty("ticks", this.ticks);
        data.addProperty("accepted", this.success);
        return data;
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
     * @return {@code true} when {@code sneak} was requested
     */
    public boolean isSneak() {
        return sneak;
    }

    /**
     * @return how many client ticks the action has been advanced
     */
    public int getTicks() {
        return ticks;
    }
}
