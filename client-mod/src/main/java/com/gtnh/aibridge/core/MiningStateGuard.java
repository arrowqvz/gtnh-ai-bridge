package com.gtnh.aibridge.core;

import java.lang.reflect.Field;

/**
 * Protects {@code PlayerControllerMP} block-breaking progress from being wiped out by vanilla
 * {@code Minecraft.runTick()} when {@code currentScreen == null} or {@code !inGameHasFocus} (1.2.0).
 *
 * <p>
 * Root cause in Minecraft 1.7.10: every client tick, {@code Minecraft.runTick()} invokes
 * {@code func_147115_a(currentScreen == null && keyBindAttack.getIsKeyPressed() && inGameHasFocus)}. Whenever the
 * physical mouse button is not held or the game window is in the background ({@code !inGameHasFocus}), vanilla passes
 * {@code false}, which unconditionally calls {@code playerController.resetBlockRemoving()} — sending
 * {@code C07PacketPlayerDigging(1, ...)} ({@code ABORT_DESTROY_BLOCK}) to the server and resetting
 * {@code curBlockDamageMP = 0.0F}. Opening {@code GuiChat} masked this bug because {@code runTick()} skips
 * {@code func_147115_a} while {@code currentScreen != null && !currentScreen.allowUserInput}.
 * </p>
 *
 * <p>
 * Fix without Mixins or Coremods:
 * </p>
 * <ol>
 * <li>In {@code ClientTickEvent (Phase.START)} (before {@code runTick()} reaches {@code func_147115_a}), while
 * {@code mine_block} is active, {@link #shieldBeforeVanillaTick(Object)} snapshots the breaking state of
 * {@code PlayerControllerMP} and sets {@code isHittingBlock = false}. When {@code func_147115_a(false)} subsequently
 * calls {@code resetBlockRemoving()}, {@code if (this.isHittingBlock)} evaluates to {@code false}, so <strong>no</strong>
 * {@code C07PacketPlayerDigging(1)} abort packet is sent to the server.</li>
 * <li>In {@code ClientTickEvent (Phase.END)} (after {@code runTick()} finishes),
 * {@link #restoreAfterVanillaTick(Object)} restores {@code isHittingBlock}, {@code curBlockDamageMP},
 * {@code stepSoundTickCounter}, {@code blockHitDelay}, {@code currentBlockX/Y/Z} and {@code currentItemHittingBlock},
 * right before {@code MainThreadTaskQueue.tick()} advances {@code MineBlockAction.tick()} ({@code onPlayerDamageBlock} +
 * {@code swingItem}).</li>
 * </ol>
 *
 * <p>
 * Both obfuscated SRG names ({@code field_78778_j}, ...) and deobfuscated MCP names ({@code isHittingBlock}, ...) are
 * supported so the guard works identically in {@code runClient}, reobfuscated GTNH 2.9.2 production jars and plain JUnit
 * tests.
 * </p>
 */
public final class MiningStateGuard {

    private static final String[] NAMES_IS_HITTING = { "field_78778_j", "isHittingBlock" };
    private static final String[] NAMES_CUR_DAMAGE = { "field_78770_f", "curBlockDamageMP" };
    private static final String[] NAMES_STEP_SOUND = { "field_78780_h", "stepSoundTickCounter" };
    private static final String[] NAMES_HIT_DELAY = { "field_78781_i", "blockHitDelay" };
    private static final String[] NAMES_BLOCK_X = { "field_78775_c", "currentBlockX" };
    private static final String[] NAMES_BLOCK_Y = { "field_78772_d", "currentBlockY" };
    private static final String[] NAMES_BLOCK_Z = { "field_78773_e", "currentblockZ", "currentBlockZ" };
    private static final String[] NAMES_HITTING_ITEM = { "field_85183_f", "currentItemHittingBlock" };

    private Class<?> cachedClass;
    private Accessors cachedAccessors;

    private Object shieldedController;
    private boolean hasSnapshot;
    private boolean savedIsHittingBlock;
    private float savedCurBlockDamageMP;
    private float savedStepSoundTickCounter;
    private int savedBlockHitDelay;
    private int savedBlockX;
    private int savedBlockY;
    private int savedBlockZ;
    private Object savedHittingItem;

    /**
     * Snapshots in-progress block breaking state and temporarily sets {@code isHittingBlock = false} so vanilla
     * {@code func_147115_a(false)} does not abort server-side digging.
     *
     * @param playerController {@code mc.playerController}, may be {@code null}
     * @return {@code true} when an active hitting state was shielded for this tick
     */
    public boolean shieldBeforeVanillaTick(Object playerController) {
        clear();
        if (playerController == null) {
            return false;
        }
        Accessors access = resolve(playerController.getClass());
        if (access == null) {
            return false;
        }
        try {
            boolean hitting = access.isHittingBlock.getBoolean(playerController);
            if (!hitting) {
                return false;
            }
            this.shieldedController = playerController;
            this.savedIsHittingBlock = true;
            this.savedCurBlockDamageMP = access.curBlockDamageMP.getFloat(playerController);
            this.savedStepSoundTickCounter = access.stepSoundTickCounter != null
                    ? access.stepSoundTickCounter.getFloat(playerController)
                    : 0.0F;
            this.savedBlockHitDelay = access.blockHitDelay != null
                    ? access.blockHitDelay.getInt(playerController)
                    : 0;
            this.savedBlockX = access.currentBlockX != null ? access.currentBlockX.getInt(playerController) : -1;
            this.savedBlockY = access.currentBlockY != null ? access.currentBlockY.getInt(playerController) : -1;
            this.savedBlockZ = access.currentBlockZ != null ? access.currentBlockZ.getInt(playerController) : -1;
            this.savedHittingItem = access.currentItemHittingBlock != null
                    ? access.currentItemHittingBlock.get(playerController)
                    : null;
            this.hasSnapshot = true;

            access.isHittingBlock.setBoolean(playerController, false);
            return true;
        } catch (Throwable ignored) {
            clear();
            return false;
        }
    }

    /**
     * Restores the snapshotted block breaking state after {@code Minecraft.runTick()} finished its mouse check.
     *
     * @param playerController {@code mc.playerController}, may be {@code null}
     * @return {@code true} when a shielded snapshot was restored
     */
    public boolean restoreAfterVanillaTick(Object playerController) {
        if (!this.hasSnapshot || playerController == null || playerController != this.shieldedController) {
            clear();
            return false;
        }
        Accessors access = resolve(playerController.getClass());
        if (access == null) {
            clear();
            return false;
        }
        try {
            if (access.currentBlockX != null) {
                access.currentBlockX.setInt(playerController, this.savedBlockX);
            }
            if (access.currentBlockY != null) {
                access.currentBlockY.setInt(playerController, this.savedBlockY);
            }
            if (access.currentBlockZ != null) {
                access.currentBlockZ.setInt(playerController, this.savedBlockZ);
            }
            if (access.currentItemHittingBlock != null) {
                access.currentItemHittingBlock.set(playerController, this.savedHittingItem);
            }
            if (access.stepSoundTickCounter != null) {
                access.stepSoundTickCounter.setFloat(playerController, this.savedStepSoundTickCounter);
            }
            if (access.blockHitDelay != null) {
                access.blockHitDelay.setInt(playerController, this.savedBlockHitDelay);
            }
            access.curBlockDamageMP.setFloat(playerController, this.savedCurBlockDamageMP);
            access.isHittingBlock.setBoolean(playerController, this.savedIsHittingBlock);
            clear();
            return true;
        } catch (Throwable ignored) {
            clear();
            return false;
        }
    }

    /**
     * Clears any saved snapshot without writing to the controller.
     */
    public void clear() {
        this.hasSnapshot = false;
        this.shieldedController = null;
        this.savedHittingItem = null;
    }

    /**
     * @return {@code true} while a snapshot is waiting to be restored at {@code Phase.END}
     */
    public boolean hasSnapshot() {
        return this.hasSnapshot;
    }

    /**
     * Clears {@code blockHitDelay} ({@code field_78781_i}) before initiating a fresh {@code clickBlock} so a leftover
     * 5-tick cooldown from the previous block does not stall client damage accumulation after {@code START_DESTROY_BLOCK}
     * has already been sent.
     *
     * @param playerController {@code mc.playerController}, may be {@code null}
     * @return {@code true} when the field was cleared
     */
    public static boolean clearBlockHitDelay(Object playerController) {
        if (playerController == null) {
            return false;
        }
        Field hitDelay = findField(playerController.getClass(), NAMES_HIT_DELAY);
        if (hitDelay == null) {
            return false;
        }
        try {
            hitDelay.setInt(playerController, 0);
            return true;
        } catch (Throwable ignored) {
            return false;
        }
    }

    private Accessors resolve(Class<?> controllerClass) {
        if (controllerClass == this.cachedClass) {
            return this.cachedAccessors;
        }
        Field isHitting = findField(controllerClass, NAMES_IS_HITTING);
        Field curDamage = findField(controllerClass, NAMES_CUR_DAMAGE);
        Accessors resolved = null;
        if (isHitting != null && curDamage != null) {
            resolved = new Accessors(
                    isHitting,
                    curDamage,
                    findField(controllerClass, NAMES_STEP_SOUND),
                    findField(controllerClass, NAMES_HIT_DELAY),
                    findField(controllerClass, NAMES_BLOCK_X),
                    findField(controllerClass, NAMES_BLOCK_Y),
                    findField(controllerClass, NAMES_BLOCK_Z),
                    findField(controllerClass, NAMES_HITTING_ITEM));
        }
        this.cachedClass = controllerClass;
        this.cachedAccessors = resolved;
        return resolved;
    }

    private static Field findField(Class<?> type, String[] candidates) {
        for (Class<?> cursor = type; cursor != null && cursor != Object.class; cursor = cursor.getSuperclass()) {
            for (String name : candidates) {
                try {
                    Field field = cursor.getDeclaredField(name);
                    field.setAccessible(true);
                    return field;
                } catch (NoSuchFieldException ignored) {
                    // try next candidate / superclass
                } catch (SecurityException ignored) {
                    return null;
                }
            }
        }
        return null;
    }

    private static final class Accessors {

        final Field isHittingBlock;
        final Field curBlockDamageMP;
        final Field stepSoundTickCounter;
        final Field blockHitDelay;
        final Field currentBlockX;
        final Field currentBlockY;
        final Field currentBlockZ;
        final Field currentItemHittingBlock;

        Accessors(
                Field isHittingBlock,
                Field curBlockDamageMP,
                Field stepSoundTickCounter,
                Field blockHitDelay,
                Field currentBlockX,
                Field currentBlockY,
                Field currentBlockZ,
                Field currentItemHittingBlock) {
            this.isHittingBlock = isHittingBlock;
            this.curBlockDamageMP = curBlockDamageMP;
            this.stepSoundTickCounter = stepSoundTickCounter;
            this.blockHitDelay = blockHitDelay;
            this.currentBlockX = currentBlockX;
            this.currentBlockY = currentBlockY;
            this.currentBlockZ = currentBlockZ;
            this.currentItemHittingBlock = currentItemHittingBlock;
        }
    }
}
