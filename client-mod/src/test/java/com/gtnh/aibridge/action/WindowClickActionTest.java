package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.gtnh.aibridge.core.ActionFailureException;

/**
 * Unit tests for {@code window_click} (§5.4.7): the wire defaults ({@code button = 0}, {@code mode = 0}), the slot
 * rules ({@code -999} or {@code 0..slotCount-1}), the {@code windowId} / open container preconditions and the
 * {@code resultData} items.
 */
public class WindowClickActionTest {

    private static final int WINDOW_ID = 7;
    private static final int SLOTS = 46;

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.openContainer(WINDOW_ID, SLOTS);
    }

    // ------------------------------------------------------------------
    // defaults
    // ------------------------------------------------------------------

    @Test
    public void missingButtonAndModeResolveToZero() {
        WindowClickAction action = new WindowClickAction(host, params(3));
        assertEquals(WindowClickAction.DEFAULT_BUTTON, action.getButton());
        assertEquals(WindowClickAction.DEFAULT_MODE, action.getMode());
        assertEquals(0, action.getButton());
        assertEquals(0, action.getMode());
        assertEquals(WINDOW_ID, action.getWindowId());
        assertEquals(3, action.getSlot());
    }

    @Test
    public void explicitButtonAndModeAreHonoured() {
        JsonObject params = params(12);
        params.addProperty("button", 1);
        params.addProperty("mode", 6);
        WindowClickAction action = new WindowClickAction(host, params);
        assertEquals(1, action.getButton());
        assertEquals(6, action.getMode());
    }

    @Test
    public void buttonOutsideZeroToEightIsRejected() {
        JsonObject high = params(0);
        high.addProperty("button", 9);
        expectInvalidRequest(high, "[0..8]");

        JsonObject low = params(0);
        low.addProperty("button", -1);
        expectInvalidRequest(low, "[0..8]");
    }

    @Test
    public void hotbarSwapButtonsThreeToEightAreAccepted() {
        for (int button : new int[] { 3, 8 }) {
            JsonObject swap = params(15);
            swap.addProperty("mode", 2);
            swap.addProperty("button", button);
            WindowClickAction action = new WindowClickAction(host, swap);
            assertEquals(button, action.getButton());
            assertEquals(2, action.getMode());
            assertTrue(action.tick());
            assertEquals("windowClick(7,15," + button + ",2)", host.lastCall());
        }
    }

    @Test
    public void modeOutsideZeroToSixIsRejected() {
        JsonObject params = params(0);
        params.addProperty("mode", 7);
        expectInvalidRequest(params, "mode");
    }

    @Test
    public void missingSlotIsRejected() {
        try {
            new WindowClickAction(host, new JsonObject());
            fail("slot is required");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
    }

    @Test
    public void nullParamsAreRejectedBecauseSlotIsRequired() {
        try {
            new WindowClickAction(host, null);
            fail("slot is required");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
    }

    @Test
    public void nonIntegralSlotIsRejected() {
        JsonObject params = new JsonObject();
        params.add("slot", new JsonPrimitive(Double.valueOf(1.5D)));
        try {
            new WindowClickAction(host, params);
            fail("a fractional slot must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("integer"));
        }
    }

    @Test
    public void negativeSlotOtherThanTheDropSentinelIsRejected() {
        try {
            new WindowClickAction(host, params(-5));
            fail("only -999 may be negative");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("-999"));
        }
    }

    // ------------------------------------------------------------------
    // runtime state preconditions
    // ------------------------------------------------------------------

    @Test
    public void missingContainerGuiFailsWithExecutionError() {
        host.serverCloseGui();
        try {
            new WindowClickAction(host, params(0));
            fail("window_click needs an open container");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("GuiContainer"));
        }
    }

    @Test
    public void plainScreenWithoutContainerFailsWithExecutionError() {
        host.serverCloseGui();
        host.openPlainGui();
        assertTrue(host.isGuiOpen());
        assertFalse(host.isGuiContainerOpen());
        try {
            new WindowClickAction(host, params(0));
            fail("a non container screen cannot be clicked");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
        }
    }

    @Test
    public void matchingWindowIdIsAccepted() {
        JsonObject params = params(4);
        params.addProperty("windowId", WINDOW_ID);
        WindowClickAction action = new WindowClickAction(host, params);
        assertEquals(WINDOW_ID, action.getWindowId());
    }

    @Test
    public void mismatchedWindowIdFailsWithExecutionError() {
        JsonObject params = params(4);
        params.addProperty("windowId", WINDOW_ID + 1);
        try {
            new WindowClickAction(host, params);
            fail("a stale windowId must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("windowId"));
        }
    }

    @Test
    public void slotOutsideTheContainerFailsWithExecutionError() {
        try {
            new WindowClickAction(host, params(SLOTS));
            fail("slot " + SLOTS + " does not exist in a " + SLOTS + " slot container");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("slot"));
        }
    }

    @Test
    public void dropSentinelIsAlwaysAccepted() {
        WindowClickAction action = new WindowClickAction(host, params(WindowClickAction.DROP_SLOT));
        assertTrue(action.tick());
        assertEquals("windowClick(7,-999,0,0)", host.lastCall());
    }

    // ------------------------------------------------------------------
    // execution
    // ------------------------------------------------------------------

    @Test
    public void tickSendsExactlyOneWindowClickAndFinishes() {
        WindowClickAction action = new WindowClickAction(host, params(5));
        assertFalse(action.isClicked());
        assertTrue(action.tick());
        assertTrue(action.isClicked());
        assertEquals(1, host.countCalls("windowClick("));
        assertEquals("windowClick(7,5,0,0)", host.lastCall());

        // a second tick must not repeat the click
        assertTrue(action.tick());
        assertEquals(1, host.countCalls("windowClick("));
        assertEquals(2, action.getTicks());
    }

    @Test
    public void resultDataCarriesThePostClickItems() {
        host.setSlotItem(5, FakeActionHost.item("minecraft:iron_ingot", 3));
        WindowClickAction action = new WindowClickAction(host, params(5));
        assertTrue(action.tick());

        JsonObject data = action.resultData();
        assertEquals(WINDOW_ID, data.get("windowId").getAsInt());
        assertEquals(5, data.get("slot").getAsInt());
        assertEquals(0, data.get("button").getAsInt());
        assertEquals(0, data.get("mode").getAsInt());
        assertEquals("minecraft:iron_ingot", data.get("cursorItem").getAsJsonObject().get("item").getAsString());
        assertEquals(3, data.get("cursorItem").getAsJsonObject().get("count").getAsInt());
        // the slot was emptied by the pick up modelled in the fake host
        assertTrue(data.get("slotItem").isJsonNull());
        assertTrue(data.get("clicked").getAsBoolean());
        assertEquals(1, data.get("ticks").getAsInt());
    }

    @Test
    public void emptyResultItemsAreJsonNull() {
        WindowClickAction action = new WindowClickAction(host, params(9));
        assertTrue(action.tick());
        JsonObject data = action.resultData();
        assertTrue(data.get("slotItem").isJsonNull());
        assertTrue(data.get("cursorItem").isJsonNull());
    }

    @Test
    public void guiClosedAfterCreationFailsOnTheTick() {
        WindowClickAction action = new WindowClickAction(host, params(0));
        host.serverCloseGui();
        try {
            action.tick();
            fail("the vanished container must fail the click");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("container"));
        }
        assertEquals(0, host.countCalls("windowClick("));
    }

    @Test
    public void windowIdChangedAfterCreationFailsOnTheTick() {
        WindowClickAction action = new WindowClickAction(host, params(0));
        host.openContainer(WINDOW_ID + 3, SLOTS);
        try {
            action.tick();
            fail("a changed windowId must fail the click");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("windowId"));
        }
        assertEquals(0, host.countCalls("windowClick("));
    }

    @Test
    public void abortDoesNotClick() {
        WindowClickAction action = new WindowClickAction(host, params(0));
        action.abort("paused");
        assertEquals(0, host.countCalls("windowClick("));
        assertFalse(action.isClicked());
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private void expectInvalidRequest(JsonObject params, String field) {
        try {
            new WindowClickAction(host, params);
            fail("params." + field + " must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains(field));
        } catch (ActionFailureException unexpected) {
            fail("an out of range " + field + " is a parameter error, not " + unexpected.getErrorCode());
        }
    }

    private static JsonObject params(int slot) {
        JsonObject params = new JsonObject();
        params.addProperty("slot", slot);
        return params;
    }
}
