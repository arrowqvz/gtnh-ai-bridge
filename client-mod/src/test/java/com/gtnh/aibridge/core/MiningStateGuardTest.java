package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/**
 * Verifies {@link MiningStateGuard} against both MCP-named and SRG-obfuscated {@code PlayerControllerMP} models across
 * simulated {@code Minecraft.runTick()} cycles where {@code currentScreen == null} causes {@code func_147115_a(false)}
 * to call {@code resetBlockRemoving()} every tick.
 */
public class MiningStateGuardTest {

    @Test
    public void mcpControllerBreaksBlockWithoutChatOpenAndSendsZeroAbortPackets() {
        FakeMcpPlayerController controller = new FakeMcpPlayerController();
        MiningStateGuard guard = new MiningStateGuard();

        // Tick 1 Phase.END: initiate clickBlock + first damage tick (0.30)
        MiningStateGuard.clearBlockHitDelay(controller);
        controller.clickBlock(10, 64, -5);
        controller.onPlayerDamageBlock(10, 64, -5, 0.30F);
        assertTrue(controller.isHittingBlock);
        assertEquals(0.30F, controller.curBlockDamageMP, 0.0001F);

        // Ticks 2..4: Phase.START shields -> vanilla func_147115_a(false) calls resetBlockRemoving() -> Phase.END
        // restores & adds 0.30 hardness until >= 1.0F
        for (int tick = 2; tick <= 4; tick++) {
            assertTrue(guard.shieldBeforeVanillaTick(controller));
            assertFalse("isHittingBlock must be hidden during vanilla mouse check", controller.isHittingBlock);

            // Vanilla Minecraft.runTick() with currentScreen == null && !physicalLeftClick:
            controller.resetBlockRemoving();
            assertEquals("no C07(1) abort packet may be sent while shielded", 0, controller.abortPacketsSent);

            assertTrue(guard.restoreAfterVanillaTick(controller));
            assertTrue(controller.isHittingBlock);
            controller.onPlayerDamageBlock(10, 64, -5, 0.30F);
        }

        assertEquals("block must be destroyed on tick 4 (4 * 0.30 >= 1.0)", 1, controller.destroyPacketsSent);
        assertEquals(0, controller.abortPacketsSent);
        assertFalse(controller.isHittingBlock);
    }

    @Test
    public void srgObfuscatedControllerFieldsAreShieldedAndRestored() {
        FakeSrgPlayerController controller = new FakeSrgPlayerController();
        controller.field_78781_i = 5; // leftover blockHitDelay from previous log
        assertTrue(MiningStateGuard.clearBlockHitDelay(controller));
        assertEquals(0, controller.field_78781_i);

        controller.field_78778_j = true;
        controller.field_78770_f = 0.65F;
        controller.field_78780_h = 3.0F;
        controller.field_78775_c = -216;
        controller.field_78772_d = 64;
        controller.field_78773_e = -144;
        controller.field_85183_f = "diamond_axe";

        MiningStateGuard guard = new MiningStateGuard();
        assertTrue(guard.shieldBeforeVanillaTick(controller));
        assertFalse(controller.field_78778_j);

        // Simulate vanilla resetBlockRemoving()
        controller.resetBlockRemoving();
        assertEquals(0, controller.abortPackets);
        assertEquals(0.0F, controller.field_78770_f, 0.0001F);

        assertTrue(guard.restoreAfterVanillaTick(controller));
        assertTrue(controller.field_78778_j);
        assertEquals(0.65F, controller.field_78770_f, 0.0001F);
        assertEquals(3.0F, controller.field_78780_h, 0.0001F);
        assertEquals(-216, controller.field_78775_c);
        assertEquals(64, controller.field_78772_d);
        assertEquals(-144, controller.field_78773_e);
        assertEquals("diamond_axe", controller.field_85183_f);
    }

    @Test
    public void clearAllowsRealAbortPacketWhenEmergencyPaused() {
        FakeMcpPlayerController controller = new FakeMcpPlayerController();
        controller.clickBlock(1, 64, 1);
        controller.onPlayerDamageBlock(1, 64, 1, 0.25F);

        MiningStateGuard guard = new MiningStateGuard();
        guard.clear();
        controller.resetBlockRemoving();
        assertEquals("an unshielded abort must notify the server with C07(1)", 1, controller.abortPacketsSent);
    }

    @SuppressWarnings("unused")
    private static final class FakeMcpPlayerController {

        private int currentBlockX = -1;
        private int currentBlockY = -1;
        private int currentblockZ = -1;
        private Object currentItemHittingBlock;
        private float curBlockDamageMP;
        private float stepSoundTickCounter;
        private int blockHitDelay = 5;
        private boolean isHittingBlock;

        int startPacketsSent;
        int abortPacketsSent;
        int destroyPacketsSent;

        void clickBlock(int x, int y, int z) {
            startPacketsSent++;
            isHittingBlock = true;
            currentBlockX = x;
            currentBlockY = y;
            currentblockZ = z;
            curBlockDamageMP = 0.0F;
        }

        void resetBlockRemoving() {
            if (isHittingBlock) {
                abortPacketsSent++;
            }
            isHittingBlock = false;
            curBlockDamageMP = 0.0F;
        }

        void onPlayerDamageBlock(int x, int y, int z, float hardness) {
            if (blockHitDelay > 0) {
                blockHitDelay--;
                return;
            }
            if (!isHittingBlock || x != currentBlockX || y != currentBlockY || z != currentblockZ) {
                clickBlock(x, y, z);
                return;
            }
            curBlockDamageMP += hardness;
            stepSoundTickCounter += 1.0F;
            if (curBlockDamageMP >= 1.0F) {
                isHittingBlock = false;
                destroyPacketsSent++;
                curBlockDamageMP = 0.0F;
                blockHitDelay = 5;
            }
        }
    }

    @SuppressWarnings("unused")
    private static final class FakeSrgPlayerController {

        private int field_78775_c = -1;
        private int field_78772_d = -1;
        private int field_78773_e = -1;
        private Object field_85183_f;
        private float field_78770_f;
        private float field_78780_h;
        private int field_78781_i;
        private boolean field_78778_j;
        int abortPackets;

        void resetBlockRemoving() {
            if (field_78778_j) {
                abortPackets++;
            }
            field_78778_j = false;
            field_78770_f = 0.0F;
        }
    }
}
