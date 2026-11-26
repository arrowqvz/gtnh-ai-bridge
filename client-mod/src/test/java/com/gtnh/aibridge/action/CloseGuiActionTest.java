package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.gtnh.aibridge.core.ActionFailureException;

/**
 * Unit tests for {@code close_gui} (§5.4.9): the optional {@code windowId} check and the idempotent close.
 */
public class CloseGuiActionTest {

    private static final int WINDOW_ID = 11;

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.openContainer(WINDOW_ID, 46);
    }

    @Test
    public void closesTheOpenContainerOnce() {
        CloseGuiAction action = new CloseGuiAction(host, new JsonObject());
        assertNull(action.getRequestedWindowId());

        assertTrue(action.tick());
        assertEquals(1, host.closeGuiCalls);
        assertFalse(host.isGuiOpen());
        assertTrue(action.isClosed());
        assertEquals(WINDOW_ID, action.getClosedWindowId());

        JsonObject data = action.resultData();
        assertTrue(data.get("closed").getAsBoolean());
        assertEquals(WINDOW_ID, data.get("windowId").getAsInt());
        assertEquals(1, data.get("ticks").getAsInt());
        assertFalse(data.has("requestedWindowId"));
    }

    @Test
    public void isIdempotentWhenTheGuiIsAlreadyClosed() {
        host.serverCloseGui();
        CloseGuiAction action = new CloseGuiAction(host, new JsonObject());

        assertTrue(action.tick());
        assertEquals(0, host.closeGuiCalls);
        assertFalse(action.isClosed());
        assertEquals(-1, action.getClosedWindowId());
        assertFalse(action.resultData().get("closed").getAsBoolean());
        assertFalse(action.resultData().has("windowId"));
    }

    @Test
    public void secondTickDoesNotCloseAgain() {
        CloseGuiAction action = new CloseGuiAction(host, new JsonObject());
        assertTrue(action.tick());
        assertTrue(action.tick());
        assertEquals(1, host.closeGuiCalls);
        assertEquals(2, action.getTicks());
    }

    @Test
    public void closesAPlainNonContainerScreenToo() {
        host.serverCloseGui();
        host.openPlainGui();
        CloseGuiAction action = new CloseGuiAction(host, new JsonObject());
        assertTrue(action.tick());
        assertEquals(1, host.closeGuiCalls);
        assertFalse(host.isGuiOpen());
    }

    @Test
    public void matchingWindowIdIsAccepted() {
        JsonObject params = new JsonObject();
        params.addProperty("windowId", WINDOW_ID);
        CloseGuiAction action = new CloseGuiAction(host, params);
        assertEquals(Integer.valueOf(WINDOW_ID), action.getRequestedWindowId());
        assertTrue(action.tick());
        assertEquals(1, host.closeGuiCalls);
        assertEquals(WINDOW_ID, action.resultData().get("requestedWindowId").getAsInt());
    }

    @Test
    public void mismatchedWindowIdFailsWithExecutionError() {
        JsonObject params = new JsonObject();
        params.addProperty("windowId", WINDOW_ID + 2);
        try {
            new CloseGuiAction(host, params);
            fail("a stale windowId must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("windowId"));
        }
    }

    @Test
    public void windowIdWithoutAContainerGuiFailsWithExecutionError() {
        host.serverCloseGui();
        JsonObject params = new JsonObject();
        params.addProperty("windowId", WINDOW_ID);
        try {
            new CloseGuiAction(host, params);
            fail("there is no container to validate the windowId against");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("no container GUI"));
        }
    }

    @Test
    public void nonIntegralWindowIdIsRejected() {
        JsonObject params = new JsonObject();
        params.add("windowId", new JsonPrimitive(Double.valueOf(1.5D)));
        try {
            new CloseGuiAction(host, params);
            fail("windowId must be an integer");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("integer"));
        }
    }

    @Test
    public void nullWindowIdCountsAsAbsent() {
        JsonObject params = new JsonObject();
        params.add("windowId", com.google.gson.JsonNull.INSTANCE);
        CloseGuiAction action = new CloseGuiAction(host, params);
        assertNull(action.getRequestedWindowId());
    }

    @Test
    public void abortDoesNotCloseTheScreen() {
        CloseGuiAction action = new CloseGuiAction(host, new JsonObject());
        action.abort("paused");
        assertEquals(0, host.closeGuiCalls);
        assertTrue(host.isGuiOpen());
        assertFalse(action.isClosed());
    }
}
