package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;

/**
 * Unit tests for {@code mine_block} (§5.4.4): crosshair / position resolution, {@code expectedBlock} validation, reach
 * checking, the per-tick {@code clickBlock} + {@code onPlayerDamageBlock} + {@code swingItem} loop and the
 * {@code ACTION_TIMEOUT} failure.
 */
public class MineBlockActionTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.eyeX = 0.5D;
        host.eyeY = 1.62D;
        host.eyeZ = 0.5D;
        host.reach = 4.5F;
        host.setBlock(2, 1, 0, "minecraft:stone");
    }

    // ------------------------------------------------------------------
    // target resolution
    // ------------------------------------------------------------------

    @Test
    public void missingPosAndCrosshairMissFailsWithExecutionError() {
        try {
            new MineBlockAction(host, new JsonObject());
            fail("a MISS crosshair must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("crosshair"));
        }
    }

    @Test
    public void crosshairIsUsedWhenPosIsAbsent() {
        host.setCrosshair(2, 1, 0, 3);
        MineBlockAction action = new MineBlockAction(host, new JsonObject());
        assertEquals(2, action.getTargetPos()[0]);
        assertEquals(1, action.getTargetPos()[1]);
        assertEquals(0, action.getTargetPos()[2]);
        assertEquals(3, action.getSide());
    }

    @Test
    public void explicitPosUsesTheCrosshairSideWhenItHitsTheSameBlock() {
        host.setCrosshair(2, 1, 0, 4);
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertEquals(4, action.getSide());
    }

    @Test
    public void airTargetFailsWithExecutionError() {
        try {
            new MineBlockAction(host, paramsWithPos(3, 1, 0));
            fail("an air target must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("air"));
        }
    }

    @Test
    public void outOfReachTargetFailsWithOutOfReach() {
        host.setBlock(9, 1, 0, "minecraft:stone");
        try {
            new MineBlockAction(host, paramsWithPos(9, 1, 0));
            fail("an out of reach target must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.OUT_OF_REACH, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("reach"));
        }
    }

    // ------------------------------------------------------------------
    // expectedBlock
    // ------------------------------------------------------------------

    @Test
    public void expectedBlockMismatchFailsFast() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("expectedBlock", "minecraft:dirt");
        try {
            new MineBlockAction(host, params);
            fail("the block id must match");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("expectedBlock"));
        }
    }

    @Test
    public void expectedBlockAcceptsTheModidShorthand() {
        JsonObject full = paramsWithPos(2, 1, 0);
        full.addProperty("expectedBlock", "minecraft:stone");
        assertEquals("minecraft:stone", host.blockId(2, 1, 0));
        new MineBlockAction(host, full);

        JsonObject shorthand = paramsWithPos(2, 1, 0);
        shorthand.addProperty("expectedBlock", "stone");
        new MineBlockAction(host, shorthand);
    }

    // ------------------------------------------------------------------
    // mining loop
    // ------------------------------------------------------------------

    @Test
    public void defaultMaxTicksIsTwoHundred() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertEquals(200, action.getMaxTicks());
    }

    @Test
    public void firstTickAimsThenClicksAndDamages() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertFalse(action.tick());
        assertEquals(1, host.countCalls("setRotation"));
        assertEquals(1, host.countCalls("clickBlock(2,1,0,"));
        assertEquals(1, host.countCalls("onPlayerDamageBlock(2,1,0,"));
        assertEquals(1, host.countCalls("swingItem"));
        assertTrue(host.indexOfCall("setRotation") < host.indexOfCall("clickBlock(2,1,0,"));
    }

    @Test
    public void clickBlockIsIssuedOnlyOnce() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        action.tick();
        action.tick();
        action.tick();
        assertEquals(1, host.countCalls("clickBlock("));
        assertEquals(3, host.countCalls("onPlayerDamageBlock("));
        assertEquals(3, host.countCalls("swingItem"));
    }

    @Test
    public void brokenBlockFinishesAndResetsBlockRemoving() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertFalse(action.tick());
        host.setAir(2, 1, 0);
        assertTrue(action.tick());
        assertTrue(action.resultData().get("broken").getAsBoolean());
        assertEquals(2, action.resultData().get("ticks").getAsInt());
        assertEquals(1, host.countCalls("resetBlockRemoving"));
    }

    @Test
    public void timeoutThrowsActionTimeoutAndResetsBlockRemoving() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("maxTicks", 3);
        MineBlockAction action = new MineBlockAction(host, params);
        assertEquals(3, action.getMaxTicks());

        assertFalse(action.tick());
        assertFalse(action.tick());
        try {
            action.tick();
            fail("the action must time out after maxTicks");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.ACTION_TIMEOUT, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("3 ticks"));
        }
        assertEquals(1, host.countCalls("resetBlockRemoving"));
    }

    @Test
    public void abortResetsBlockRemovingOnlyOnce() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        action.tick();
        action.abort("paused");
        action.abort("paused again");
        assertEquals(1, host.countCalls("resetBlockRemoving"));
    }

    @Test
    public void maxTicksOutsideBoundsIsRejected() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("maxTicks", 72001);
        try {
            new MineBlockAction(host, params);
            fail("maxTicks must stay within [1..72000]");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("maxTicks"));
        }
    }

    // ------------------------------------------------------------------
    // reach (OUT_OF_REACH) during the action
    // ------------------------------------------------------------------

    @Test
    public void tickOutOfReachThrowsOutOfReachAndCleansUp() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertFalse(action.tick());
        // the player walked away from the target
        host.eyeX = 40.0D;
        try {
            action.tick();
            fail("the action must fail once the target left the reach distance");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.OUT_OF_REACH, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("reach"));
        }
        assertEquals(1, host.countCalls("resetBlockRemoving"));
        assertFalse(host.isKeyPressed(ActionHost.Key.ATTACK));
        assertFalse(host.isKeyPressed(ActionHost.Key.USE_ITEM));
    }

    @Test
    public void aTargetAtTheEdgeOfTheReachSphereIsAcceptedBecauseOfTheTolerance() {
        // eye at x = 0.5, block at x = 5 spans [5..6]: the closest point distance is exactly 5.0, i.e. only inside the
        // budget because of the 0.5 tolerance on top of the 4.5 block reach
        host.setBlock(5, 1, 0, "minecraft:stone");
        host.reach = 4.5F;
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(5, 1, 0));
        assertEquals(5, action.getTargetPos()[0]);
    }

    // ------------------------------------------------------------------
    // 1.1.0 instant break detection (leaves / grass / instant break blocks)
    // ------------------------------------------------------------------

    @Test
    public void targetTurningIntoAirFinishesOnTheSameTick() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertFalse(action.tick());
        host.setAir(2, 1, 0);
        assertTrue(action.tick());
        assertTrue(action.resultData().get("broken").getAsBoolean());
    }

    @Test
    public void targetTurningReplaceableFinishesWithoutWaitingForTheTimeout() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertFalse("minecraft:stone is not replaceable", action.isInitialReplaceable());
        assertFalse(action.tick());
        // e.g. a leaf decayed / a flower was replaced by tall grass
        host.setBlock(2, 1, 0, "minecraft:tallgrass", true);
        assertTrue("a replaceable target must finish in this very tick", action.tick());
        assertTrue(action.resultData().get("broken").getAsBoolean());
        assertEquals(2, action.getTicks());
    }

    @Test
    public void replaceableTargetThatWasReplaceableInitiallyIsNotTreatedAsBroken() {
        host.setBlock(2, 1, 0, "minecraft:tallgrass", true);
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertTrue(action.isInitialReplaceable());
        // the block is replaceable, but it already was before the action started: only air / a block id change breaks it
        assertFalse(action.tick());
        assertEquals(1, action.getTicks());
        host.setAir(2, 1, 0);
        assertTrue(action.tick());
        assertTrue(action.resultData().get("broken").getAsBoolean());
    }

    @Test
    public void blockIdChangeFinishesImmediately() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertFalse(action.tick());
        // the block was replaced by something else (e.g. a server plugin / a falling block landed elsewhere)
        host.setBlock(2, 1, 0, "minecraft:gravel");
        assertTrue(action.tick());
        assertTrue(action.resultData().get("broken").getAsBoolean());
    }

    @Test
    public void redstoneOreLightingUpIsNotTreatedAsBroken() {
        host.setBlock(2, 1, 0, "minecraft:redstone_ore");
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        assertEquals("minecraft:redstone_ore", action.getInitialBlockId());
        assertFalse(action.tick());
        // punching a redstone ore switches it to the lit variant on the server: still the same block
        host.setBlock(2, 1, 0, "minecraft:lit_redstone_ore");
        assertFalse(action.tick());
        assertFalse(action.resultData().get("broken").getAsBoolean());
        host.setAir(2, 1, 0);
        assertTrue(action.tick());
        assertTrue(action.resultData().get("broken").getAsBoolean());
    }

    @Test
    public void redstoneOreTransitionsAreRecognisedInBothDirections() {
        assertTrue(MineBlockAction.sameBlockIdIgnoringRedstone("minecraft:redstone_ore", "minecraft:lit_redstone_ore"));
        assertTrue(MineBlockAction.sameBlockIdIgnoringRedstone("minecraft:lit_redstone_ore", "minecraft:redstone_ore"));
        assertTrue(MineBlockAction.sameBlockIdIgnoringRedstone("minecraft:stone", "minecraft:stone"));
        assertFalse(MineBlockAction.sameBlockIdIgnoringRedstone("minecraft:stone", "minecraft:gravel"));
        assertFalse(MineBlockAction.sameBlockIdIgnoringRedstone(null, "minecraft:stone"));
        assertTrue(MineBlockAction.sameBlockIdIgnoringRedstone(null, null));
        assertTrue(MineBlockAction.isRedstoneOreVariant("minecraft:lit_redstone_ore"));
        assertFalse(MineBlockAction.isRedstoneOreVariant("minecraft:stone"));
        assertFalse(MineBlockAction.isRedstoneOreVariant(null));
    }

    @Test
    public void theHeadIsReAimedOnEveryTick() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        action.tick();
        action.tick();
        action.tick();
        assertEquals(3, host.countCalls("setRotation"));
    }

    // ------------------------------------------------------------------
    // 1.1.0: every exit path releases the breaking state and the keys
    // ------------------------------------------------------------------

    @Test
    public void brokenTargetReleasesBlockRemovingAndSimulatedKeys() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        action.tick();
        host.setAir(2, 1, 0);
        assertTrue(action.tick());
        assertEquals(1, host.countCalls("resetBlockRemoving"));
        assertEquals(1, host.countCalls("setKeyState(ATTACK,false)"));
        assertEquals(1, host.countCalls("setKeyState(USE_ITEM,false)"));
        assertFalse(host.isKeyPressed(ActionHost.Key.ATTACK));
        assertFalse(host.isKeyPressed(ActionHost.Key.USE_ITEM));
    }

    @Test
    public void timeoutReleasesBlockRemovingAndSimulatedKeys() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("maxTicks", 1);
        MineBlockAction action = new MineBlockAction(host, params);
        try {
            action.tick();
            fail("the action must time out");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.ACTION_TIMEOUT, expected.getErrorCode());
        }
        assertEquals(1, host.countCalls("resetBlockRemoving"));
        assertFalse(host.isKeyPressed(ActionHost.Key.ATTACK));
        assertFalse(host.isKeyPressed(ActionHost.Key.USE_ITEM));
    }

    @Test
    public void abortReleasesTheSimulatedKeys() {
        MineBlockAction action = new MineBlockAction(host, paramsWithPos(2, 1, 0));
        action.tick();
        host.setKeyState(ActionHost.Key.ATTACK, true);
        host.setKeyState(ActionHost.Key.USE_ITEM, true);
        action.abort("paused");
        assertFalse(host.isKeyPressed(ActionHost.Key.ATTACK));
        assertFalse(host.isKeyPressed(ActionHost.Key.USE_ITEM));
        assertEquals(1, host.countCalls("resetBlockRemoving"));
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private static JsonObject paramsWithPos(int x, int y, int z) {
        JsonObject params = new JsonObject();
        com.google.gson.JsonArray pos = new com.google.gson.JsonArray();
        pos.add(new com.google.gson.JsonPrimitive(Integer.valueOf(x)));
        pos.add(new com.google.gson.JsonPrimitive(Integer.valueOf(y)));
        pos.add(new com.google.gson.JsonPrimitive(Integer.valueOf(z)));
        params.add("pos", pos);
        return params;
    }
}