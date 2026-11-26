package com.gtnh.aibridge.action;

/**
 * Pure block geometry helpers shared by {@link MineBlockAction} and {@link InteractBlockAction}.
 *
 * <p>
 * Side numbering is the 1.7.10 {@code ForgeDirection} convention used by
 * {@code PlayerControllerMP.clickBlock / onPlayerRightClick}: {@code 0 = -Y (down)}, {@code 1 = +Y (up)},
 * {@code 2 = -Z (north)}, {@code 3 = +Z (south)}, {@code 4 = -X (west)}, {@code 5 = +X (east)}.
 * </p>
 */
public final class BlockGeometry {

    /** Down face. */
    public static final int SIDE_DOWN = 0;
    /** Up face. */
    public static final int SIDE_UP = 1;
    /** North face ({@code -Z}). */
    public static final int SIDE_NORTH = 2;
    /** South face ({@code +Z}). */
    public static final int SIDE_SOUTH = 3;
    /** West face ({@code -X}). */
    public static final int SIDE_WEST = 4;
    /** East face ({@code +X}). */
    public static final int SIDE_EAST = 5;

    /**
     * Tolerance added to {@code mc.playerController.getBlockReachDistance()} before a block counts as out of reach.
     *
     * <p>
     * 1.7.10 ray tracing measures the reach from the eye to the closest point of the block shape while the client also
     * applies a small {@code player.getEyeHeight()} slack, so a hard {@code distance > reach} comparison would reject
     * blocks the player can legitimately click at the very edge of the reach sphere. Shared by
     * {@link MineBlockAction} and {@link InteractBlockAction} so both report {@code OUT_OF_REACH} identically.
     * </p>
     */
    public static final double REACH_TOLERANCE = 0.5D;

    private BlockGeometry() {}

    /**
     * @param blockX block X
     * @param blockY block Y
     * @param blockZ block Z
     * @return the centre of the block
     */
    public static double[] centre(int blockX, int blockY, int blockZ) {
        return new double[] { blockX + 0.5D, blockY + 0.5D, blockZ + 0.5D };
    }

    /**
     * Picks the face of the block that points towards the given eye position: the axis with the largest offset wins,
     * which is how a player naturally aims at a block.
     *
     * @param eyeX eye X
     * @param eyeY eye Y
     * @param eyeZ eye Z
     * @param blockX block X
     * @param blockY block Y
     * @param blockZ block Z
     * @return the {@code 0..5} side facing the eye
     */
    public static int sideFacingEye(double eyeX, double eyeY, double eyeZ, int blockX, int blockY, int blockZ) {
        double deltaX = eyeX - (blockX + 0.5D);
        double deltaY = eyeY - (blockY + 0.5D);
        double deltaZ = eyeZ - (blockZ + 0.5D);
        double absX = Math.abs(deltaX);
        double absY = Math.abs(deltaY);
        double absZ = Math.abs(deltaZ);
        if (absX >= absY && absX >= absZ) {
            return deltaX >= 0.0D ? SIDE_WEST : SIDE_EAST;
        }
        if (absY >= absZ) {
            return deltaY >= 0.0D ? SIDE_UP : SIDE_DOWN;
        }
        return deltaZ >= 0.0D ? SIDE_NORTH : SIDE_SOUTH;
    }

    /**
     * @param blockX block X
     * @param blockY block Y
     * @param blockZ block Z
     * @param side {@code 0..5}
     * @return the exact hit point on the centre of that face
     */
    public static double[] faceCentre(int blockX, int blockY, int blockZ, int side) {
        double x = blockX + 0.5D;
        double y = blockY + 0.5D;
        double z = blockZ + 0.5D;
        switch (side) {
            case SIDE_DOWN:
                y = blockY;
                break;
            case SIDE_UP:
                y = blockY + 1.0D;
                break;
            case SIDE_NORTH:
                z = blockZ;
                break;
            case SIDE_SOUTH:
                z = blockZ + 1.0D;
                break;
            case SIDE_WEST:
                x = blockX;
                break;
            case SIDE_EAST:
                x = blockX + 1.0D;
                break;
            default:
                break;
        }
        return new double[] { x, y, z };
    }

    /**
     * Distance from the eye position to the <em>closest point</em> of the block's unit cube. This matches how
     * {@code 1.7.10} ray tracing decides whether a block is reachable (a corner block is closer than its centre
     * suggests).
     *
     * @param eyeX eye X
     * @param eyeY eye Y
     * @param eyeZ eye Z
     * @param blockX block X
     * @param blockY block Y
     * @param blockZ block Z
     * @return the non negative distance
     */
    public static double distanceToBlock(double eyeX, double eyeY, double eyeZ, int blockX, int blockY, int blockZ) {
        double closestX = clamp(eyeX, blockX, blockX + 1.0D);
        double closestY = clamp(eyeY, blockY, blockY + 1.0D);
        double closestZ = clamp(eyeZ, blockZ, blockZ + 1.0D);
        double deltaX = eyeX - closestX;
        double deltaY = eyeY - closestY;
        double deltaZ = eyeZ - closestZ;
        return Math.sqrt(deltaX * deltaX + deltaY * deltaY + deltaZ * deltaZ);
    }

    /**
     * @param value value to clamp
     * @param min lower bound
     * @param max upper bound
     * @return {@code value} clamped into {@code [min, max]}
     */
    public static double clamp(double value, double min, double max) {
        if (value < min) {
            return min;
        }
        if (value > max) {
            return max;
        }
        return value;
    }
}
