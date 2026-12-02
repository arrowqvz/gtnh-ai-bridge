package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;

/**
 * Unit tests for {@code move_step} (§5.4.2): wire defaults, direction / vector handling, multi tick holding and the
 * guaranteed key release on finish and on abort.
 */
public class MoveActionTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
    }

    // ------------------------------------------------------------------
    // parameter parsing
    // ------------------------------------------------------------------

    @Test
    public void missingDirectionAndVectorIsRejected() {
        try {
            new MoveAction(host, new JsonObject());
            fail("move_step needs direction or dx/dz");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("move_step"));
        }
    }

    @Test
    public void defaultsAreTenTicksWithoutSprintOrSneak() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "forward");
        MoveAction action = new MoveAction(host, params);
        assertEquals(10, action.getTicks());
        assertFalse(action.isSprint());
        assertFalse(action.isSneak());
        assertEquals(MoveAction.Direction.FORWARD, action.getDirection());
    }

    @Test
    public void directionIsCaseInsensitive() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "BACK");
        assertEquals(MoveAction.Direction.BACK, new MoveAction(host, params).getDirection());
    }

    @Test
    public void unknownDirectionIsRejected() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "sideways");
        try {
            new MoveAction(host, params);
            fail("unknown direction must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("direction"));
        }
    }

    @Test
    public void ticksOutsideOneToTwoHundredAreRejected() {
        JsonObject zero = new JsonObject();
        zero.addProperty("direction", "forward");
        zero.addProperty("ticks", 0);
        try {
            new MoveAction(host, zero);
            fail("ticks must be >= 1");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("ticks"));
        }

        JsonObject tooLong = new JsonObject();
        tooLong.addProperty("direction", "forward");
        tooLong.addProperty("ticks", 201);
        try {
            new MoveAction(host, tooLong);
            fail("ticks must be <= 200");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("ticks"));
        }
    }

    @Test
    public void vectorOutsideTheAllowedRangeIsRejected() {
        JsonObject params = new JsonObject();
        params.addProperty("dx", 11.0D);
        try {
            new MoveAction(host, params);
            fail("dx must stay within [-10..10]");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("dx"));
        }

        JsonObject dz = new JsonObject();
        dz.addProperty("dz", -10.5D);
        try {
            new MoveAction(host, dz);
            fail("dz must stay within [-10..10]");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("dz"));
        }
    }

    // ------------------------------------------------------------------
    // multi tick behaviour
    // ------------------------------------------------------------------

    @Test
    public void forwardIsHeldForTheRequestedTicksAndReleased() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "forward");
        params.addProperty("ticks", 3);
        MoveAction action = new MoveAction(host, params);

        assertFalse(action.tick());
        assertEquals(1, host.countCalls("setKeyState(FORWARD,true)"));
        assertTrue(host.isKeyPressed(ActionHost.Key.FORWARD));

        assertFalse(action.tick());
        assertTrue(action.tick());

        assertFalse(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertEquals(1, host.countCalls("setKeyState(FORWARD,false)"));
        assertEquals(3, action.resultData().get("ticks").getAsInt());
    }

    @Test
    public void abortReleasesEveryPressedKey() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "sprint");
        params.addProperty("ticks", 50);
        params.addProperty("sprint", true);
        MoveAction action = new MoveAction(host, params);

        action.tick();
        assertTrue(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertTrue(host.isKeyPressed(ActionHost.Key.SPRINT));

        action.abort("paused");

        assertFalse(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertFalse(host.isKeyPressed(ActionHost.Key.SPRINT));
        assertTrue(action.getPressedKeys().isEmpty());
    }

    @Test
    public void sprintFlagPressesTheSprintKey() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "forward");
        params.addProperty("sprint", true);
        MoveAction action = new MoveAction(host, params);
        action.tick();
        assertTrue(host.isKeyPressed(ActionHost.Key.SPRINT));
        assertTrue(host.isKeyPressed(ActionHost.Key.FORWARD));
    }

    @Test
    public void sneakFlagPressesTheSneakKey() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "forward");
        params.addProperty("sneak", true);
        MoveAction action = new MoveAction(host, params);
        action.tick();
        assertTrue(host.isKeyPressed(ActionHost.Key.SNEAK));
    }

    @Test
    public void jumpDirectionOnlyPressesJump() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "jump");
        params.addProperty("ticks", 2);
        MoveAction action = new MoveAction(host, params);
        action.tick();
        assertTrue(host.isKeyPressed(ActionHost.Key.JUMP));
        assertFalse(host.isKeyPressed(ActionHost.Key.FORWARD));
        action.tick();
        assertFalse(host.isKeyPressed(ActionHost.Key.JUMP));
    }

    @Test
    public void vectorTurnsTowardsTheTargetThenWalksForward() {
        JsonObject params = new JsonObject();
        params.addProperty("dx", 5.0D);
        params.addProperty("dz", 0.0D);
        params.addProperty("ticks", 2);
        MoveAction action = new MoveAction(host, params);

        action.tick();
        assertEquals(-90.0F, host.yaw(), 0.0001F);
        assertTrue(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertTrue(action.getDirection() == null);

        action.tick();
        assertFalse(host.isKeyPressed(ActionHost.Key.FORWARD));
    }

    @Test
    public void zeroVectorDoesNotPressAnyMovementKey() {
        JsonObject params = new JsonObject();
        params.addProperty("dx", 0.0D);
        params.addProperty("dz", 0.0D);
        params.addProperty("ticks", 2);
        MoveAction action = new MoveAction(host, params);
        action.tick();
        assertTrue(action.getPressedKeys().isEmpty());
        assertEquals(0, host.countCalls("setRotation"));
    }

    @Test
    public void resultDataDescribesTheWireRequest() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "left");
        params.addProperty("ticks", 2);
        params.addProperty("sneak", true);
        MoveAction action = new MoveAction(host, params);
        action.tick();
        action.tick();
        JsonObject data = action.resultData();
        assertEquals("left", data.get("direction").getAsString());
        assertEquals(2, data.get("ticks").getAsInt());
        assertTrue(data.get("sneak").getAsBoolean());
        assertFalse(data.get("sprint").getAsBoolean());
        assertFalse(data.get("jump").getAsBoolean());
    }

    @Test
    public void jumpFlagHoldsJumpSimultaneouslyWithForwardAndReleases() {
        JsonObject params = new JsonObject();
        params.addProperty("direction", "forward");
        params.addProperty("jump", true);
        params.addProperty("ticks", 3);
        MoveAction action = new MoveAction(host, params);
        assertTrue(action.isJump());

        assertFalse(action.tick());
        assertTrue(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertTrue(host.isKeyPressed(ActionHost.Key.JUMP));

        assertFalse(action.tick());
        assertTrue(action.tick());
        assertFalse(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertFalse(host.isKeyPressed(ActionHost.Key.JUMP));
        assertTrue(action.resultData().get("jump").getAsBoolean());
    }

    @Test
    public void autoSwimsInWaterAndReleasesJumpOnAbort() {
        host.inWater = true;
        JsonObject params = new JsonObject();
        params.addProperty("direction", "forward");
        params.addProperty("ticks", 20);
        MoveAction action = new MoveAction(host, params);

        assertFalse(action.tick());
        assertTrue(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertTrue(host.isKeyPressed(ActionHost.Key.JUMP));

        action.abort("paused");
        assertFalse(host.isKeyPressed(ActionHost.Key.FORWARD));
        assertFalse(host.isKeyPressed(ActionHost.Key.JUMP));
        assertTrue(action.getPressedKeys().isEmpty());
    }

    @Test
    public void sneakInWaterDoesNotAutoJump() {
        host.inWater = true;
        JsonObject params = new JsonObject();
        params.addProperty("direction", "forward");
        params.addProperty("sneak", true);
        params.addProperty("ticks", 2);
        MoveAction action = new MoveAction(host, params);

        assertFalse(action.tick());
        assertTrue(host.isKeyPressed(ActionHost.Key.SNEAK));
        assertFalse(host.isKeyPressed(ActionHost.Key.JUMP));
    }
}
