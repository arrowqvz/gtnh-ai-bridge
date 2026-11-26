package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;

/**
 * Unit tests for {@code select_hotbar} (§5.4.3): the slot is required and must be inside {@code 0..8}, and applying it
 * also refreshes the player controller.
 */
public class SelectHotbarActionTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
    }

    @Test
    public void slotIsRequired() {
        try {
            new SelectHotbarAction(host, new JsonObject());
            fail("slot is required");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
    }

    @Test
    public void slotMustBeInsideZeroToEight() {
        try {
            new SelectHotbarAction(host, paramsWithSlot(9));
            fail("slot 9 is out of range");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
        try {
            new SelectHotbarAction(host, paramsWithSlot(-1));
            fail("slot -1 is out of range");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
    }

    @Test
    public void tickSelectsTheSlotAndRefreshesTheController() {
        SelectHotbarAction action = new SelectHotbarAction(host, paramsWithSlot(4));
        assertTrue(action.tick());
        assertEquals(4, host.heldSlot);
        assertEquals(1, host.countCalls("selectHotbar(4)"));
        assertEquals(1, host.countCalls("updateController"));
    }

    @Test
    public void resultDataEchoesTheSlotAndTheHeldSlot() {
        SelectHotbarAction action = new SelectHotbarAction(host, paramsWithSlot(7));
        action.tick();
        JsonObject data = action.resultData();
        assertEquals(7, data.get("slot").getAsInt());
        assertEquals(7, data.get("heldSlot").getAsInt());
    }

    @Test
    public void acceptsBoundarySlots() {
        assertTrue(new SelectHotbarAction(host, paramsWithSlot(0)).tick());
        assertEquals(0, host.heldSlot);
        assertTrue(new SelectHotbarAction(host, paramsWithSlot(8)).tick());
        assertEquals(8, host.heldSlot);
    }

    private static JsonObject paramsWithSlot(int slot) {
        JsonObject params = new JsonObject();
        params.addProperty("slot", slot);
        return params;
    }
}
