package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;

/**
 * Unit tests for {@code use_item} (§5.4.6): the {@code ticks = 1} / {@code release = true} wire defaults, multi tick
 * holding for GTNH food and the cleanup on abort.
 */
public class UseItemActionTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
    }

    @Test
    public void defaultsAreOneTickAndRelease() {
        UseItemAction action = new UseItemAction(host, new JsonObject());
        assertEquals(1, action.getTicks());
        assertTrue(action.isRelease());
    }

    @Test
    public void singleTickUsePressesSendsAndReleases() {
        UseItemAction action = new UseItemAction(host, new JsonObject());
        assertTrue(action.tick());
        assertFalse(host.isKeyPressed(ActionHost.Key.USE_ITEM));
        assertEquals(1, host.countCalls("setKeyState(USE_ITEM,true)"));
        assertEquals(1, host.countCalls("setKeyState(USE_ITEM,false)"));
        assertEquals(1, host.countCalls("sendUseItem"));
        assertEquals(1, host.countCalls("stopUsingItem"));
        assertEquals(1, action.getElapsed());
    }

    @Test
    public void multiTickUseHoldsTheKeyForEating() {
        JsonObject params = new JsonObject();
        params.addProperty("ticks", 32);
        UseItemAction action = new UseItemAction(host, params);

        assertFalse(action.tick());
        assertTrue(host.isKeyPressed(ActionHost.Key.USE_ITEM));
        assertEquals(0, host.countCalls("stopUsingItem"));

        for (int tick = 2; tick <= 31; tick++) {
            assertFalse("tick " + tick + " must not finish", action.tick());
            assertTrue(host.isKeyPressed(ActionHost.Key.USE_ITEM));
        }
        assertTrue(action.tick());
        assertFalse(host.isKeyPressed(ActionHost.Key.USE_ITEM));
        assertEquals(1, host.countCalls("stopUsingItem"));
        assertEquals(32, action.getElapsed());
    }

    @Test
    public void releaseFalseKeepsTheItemInUse() {
        JsonObject params = new JsonObject();
        params.addProperty("ticks", 2);
        params.addProperty("release", false);
        UseItemAction action = new UseItemAction(host, params);

        assertFalse(action.tick());
        assertTrue(action.tick());
        assertTrue(host.isKeyPressed(ActionHost.Key.USE_ITEM));
        assertEquals(0, host.countCalls("setKeyState(USE_ITEM,false)"));
        assertEquals(0, host.countCalls("stopUsingItem"));
    }

    @Test
    public void abortReleasesTheUseKeyWhenReleasing() {
        JsonObject params = new JsonObject();
        params.addProperty("ticks", 40);
        UseItemAction action = new UseItemAction(host, params);
        action.tick();
        assertTrue(host.isKeyPressed(ActionHost.Key.USE_ITEM));

        action.abort("paused");

        assertFalse(host.isKeyPressed(ActionHost.Key.USE_ITEM));
        assertEquals(1, host.countCalls("setKeyState(USE_ITEM,false)"));
        assertEquals(1, host.countCalls("stopUsingItem"));
    }

    @Test
    public void ticksOutsideOneToTwoHundredAreRejected() {
        JsonObject zero = new JsonObject();
        zero.addProperty("ticks", 0);
        try {
            new UseItemAction(host, zero);
            fail("ticks must be >= 1");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("ticks"));
        }

        JsonObject tooLong = new JsonObject();
        tooLong.addProperty("ticks", 201);
        try {
            new UseItemAction(host, tooLong);
            fail("ticks must be <= 200");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("ticks"));
        }
    }

    @Test
    public void resultDataReportsTheElapsedTicksAndReleaseFlag() {
        JsonObject params = new JsonObject();
        params.addProperty("ticks", 3);
        params.addProperty("release", false);
        UseItemAction action = new UseItemAction(host, params);
        action.tick();
        action.tick();
        action.tick();
        JsonObject data = action.resultData();
        assertEquals(3, data.get("ticks").getAsInt());
        assertFalse(data.get("release").getAsBoolean());
    }
}
