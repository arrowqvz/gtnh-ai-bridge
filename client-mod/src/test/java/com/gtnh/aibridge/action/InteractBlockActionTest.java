package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.gtnh.aibridge.core.ActionFailureException;

/**
 * Unit tests for {@code interact_block} (§5.4.5): target / side resolution, the one tick sneak lead required by GTNH
 * wrench style interactions, and the guaranteed sneak release.
 */
public class InteractBlockActionTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.eyeX = 0.5D;
        host.eyeY = 1.62D;
        host.eyeZ = 0.5D;
        host.reach = 4.5F;
        host.setBlock(2, 1, 0, "minecraft:crafting_table");
        host.setBlock(2, 1, 2, "gregtech:gt.blockmachines");
    }

    // ------------------------------------------------------------------
    // target / side resolution
    // ------------------------------------------------------------------

    @Test
    public void missingPosAndCrosshairMissFailsWithExecutionError() {
        try {
            new InteractBlockAction(host, new JsonObject());
            fail("a MISS crosshair must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("crosshair"));
        }
    }

    @Test
    public void crosshairProvidesPosAndSide() {
        host.setCrosshair(2, 1, 0, 3);
        InteractBlockAction action = new InteractBlockAction(host, new JsonObject());
        assertEquals(3, action.getSide());
        assertEquals(2, action.getTargetPos()[0]);
    }

    @Test
    public void missingSideIsDerivedFromTheEyePosition() {
        InteractBlockAction action = new InteractBlockAction(host, paramsWithPos(2, 1, 0));
        // the eye is west of the block centre, so the west face towards the player is hit
        assertEquals(BlockGeometry.SIDE_EAST, action.getSide());
    }

    @Test
    public void explicitSideIsHonoured() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("side", 0);
        assertEquals(0, new InteractBlockAction(host, params).getSide());
    }

    @Test
    public void sideOutsideZeroToFiveIsRejected() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("side", 6);
        try {
            new InteractBlockAction(host, params);
            fail("side must stay within [0..5]");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("side"));
        }
    }

    @Test
    public void airTargetFailsWithExecutionError() {
        try {
            new InteractBlockAction(host, paramsWithPos(3, 1, 0));
            fail("an air target must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
        }
    }

    @Test
    public void outOfReachTargetFailsWithOutOfReach() {
        host.setBlock(9, 1, 0, "minecraft:chest");
        try {
            new InteractBlockAction(host, paramsWithPos(9, 1, 0));
            fail("an out of reach target must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.OUT_OF_REACH, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("reach"));
        }
    }

    // ------------------------------------------------------------------
    // sneaking GTNH interactions
    // ------------------------------------------------------------------

    @Test
    public void withoutSneakTheClickHappensOnTheFirstTick() {
        InteractBlockAction action = new InteractBlockAction(host, paramsWithPos(2, 1, 0));
        assertTrue(action.tick());
        assertEquals(1, host.countCalls("rightClickBlock("));
        assertEquals(0, host.countCalls("setKeyState(SNEAK,true)"));
        assertFalse(host.isKeyPressed(ActionHost.Key.SNEAK));
    }

    @Test
    public void sneakIsHeldOneFullTickBeforeTheRightClick() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("sneak", true);
        InteractBlockAction action = new InteractBlockAction(host, params);

        assertFalse("the first tick only presses sneak", action.tick());
        assertTrue(host.isKeyPressed(ActionHost.Key.SNEAK));
        assertEquals(0, host.countCalls("rightClickBlock("));

        assertTrue(action.tick());
        assertEquals(1, host.countCalls("rightClickBlock("));
        assertFalse(host.isKeyPressed(ActionHost.Key.SNEAK));
        assertTrue(host.indexOfCall("setKeyState(SNEAK,true)") < host.indexOfCall("rightClickBlock("));
        assertEquals(2, action.getTicks());
    }

    @Test
    public void abortReleasesTheSneakKey() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("sneak", true);
        InteractBlockAction action = new InteractBlockAction(host, params);
        action.tick();
        assertTrue(host.isKeyPressed(ActionHost.Key.SNEAK));
        action.abort("paused");
        assertFalse(host.isKeyPressed(ActionHost.Key.SNEAK));
        assertEquals(1, host.countCalls("setKeyState(SNEAK,false)"));
    }

    @Test
    public void hitVectorPointsAtTheCentreOfTheRequestedFace() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("side", BlockGeometry.SIDE_UP);
        InteractBlockAction action = new InteractBlockAction(host, params);
        assertTrue(action.tick());
        assertTrue(host.calls.contains("rightClickBlock(2,1,0,1,2.5,2.0,0.5)"));
    }

    // ------------------------------------------------------------------
    // directional machine safety: aim before the right click
    // ------------------------------------------------------------------

    @Test
    public void headIsAimedAtTheFaceCentreBeforeTheRightClick() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("side", BlockGeometry.SIDE_UP);
        InteractBlockAction action = new InteractBlockAction(host, params);
        assertEquals(0.0F, host.yaw, 0.001F);
        assertEquals(0.0F, host.pitch, 0.001F);

        assertTrue(action.tick());

        int rotation = host.indexOfCall("setRotation(");
        int click = host.indexOfCall("rightClickBlock(");
        assertTrue("the action must rotate the head", rotation >= 0);
        assertEquals("the rotation happens before the click", 0, rotation);
        assertTrue("the rotation happens before the click", rotation < click);

        // face centre (2.5, 2.0, 0.5) seen from the eye (0.5, 1.62, 0.5): due -X, slightly up
        assertEquals(-90.0F, host.yaw, 0.001F);
        assertEquals(LookMath.pitchTo(2.0D, 0.38D, 0.0D), host.pitch, 0.001F);
        assertTrue(host.pitch < 0.0F);
    }

    @Test
    public void swingItemIsCalledOnlyWhenTheRightClickWasAccepted() {
        InteractBlockAction accepted = new InteractBlockAction(host, paramsWithPos(2, 1, 0));
        assertTrue(accepted.tick());
        assertEquals(1, host.countCalls("swingItem"));
        assertTrue(host.indexOfCall("rightClickBlock(") < host.indexOfCall("swingItem"));

        FakeActionHost rejectedHost = new FakeActionHost();
        rejectedHost.setBlock(2, 1, 0, "minecraft:crafting_table");
        rejectedHost.rightClickResult = false;
        InteractBlockAction rejected = new InteractBlockAction(rejectedHost, paramsWithPos(2, 1, 0));
        assertTrue(rejected.tick());
        assertEquals(1, rejectedHost.countCalls("rightClickBlock("));
        assertEquals(0, rejectedHost.countCalls("swingItem"));
        assertFalse(rejected.resultData().get("accepted").getAsBoolean());
    }

    @Test
    public void sneakLeadStillRotatesRightBeforeTheClick() {
        JsonObject params = paramsWithPos(2, 1, 0);
        params.addProperty("sneak", true);
        InteractBlockAction action = new InteractBlockAction(host, params);

        assertFalse(action.tick());
        assertEquals("no rotation while only sneak is pressed", -1, host.indexOfCall("setRotation("));

        assertTrue(action.tick());
        int sneakPress = host.indexOfCall("setKeyState(SNEAK,true)");
        int rotation = host.indexOfCall("setRotation(");
        int click = host.indexOfCall("rightClickBlock(");
        assertTrue(sneakPress >= 0);
        assertTrue(sneakPress < rotation);
        assertTrue(rotation < click);
        assertFalse(host.isKeyPressed(ActionHost.Key.SNEAK));
    }

    @Test
    public void resultDataDescribesTheInteraction() {
        InteractBlockAction action = new InteractBlockAction(host, paramsWithPos(2, 1, 0));
        host.rightClickResult = false;
        action.tick();
        JsonObject data = action.resultData();
        assertEquals(5, data.get("side").getAsInt());
        assertFalse(data.get("accepted").getAsBoolean());
        assertFalse(data.get("sneak").getAsBoolean());
        assertEquals(1, data.get("ticks").getAsInt());
    }

    private static JsonObject paramsWithPos(int x, int y, int z) {
        JsonObject params = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(new JsonPrimitive(Integer.valueOf(x)));
        pos.add(new JsonPrimitive(Integer.valueOf(y)));
        pos.add(new JsonPrimitive(Integer.valueOf(z)));
        params.add("pos", pos);
        return params;
    }
}
