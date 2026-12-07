package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;

/**
 * Unit tests for v1.4.0 {@link SetFlightAction}, {@link OcInputAction}, and {@link UseItemAction} sneak support.
 */
public class FlightAndOcActionTest {

    @Test
    public void setFlightTakesOffWithLiftTicksAndLandsCleanly() {
        FakeActionHost host = new FakeActionHost();
        host.allowFlying = true;
        host.isFlying = false;

        JsonObject params = BridgeJson.object();
        params.addProperty("flying", true);
        params.addProperty("liftTicks", 2);
        SetFlightAction takeoff = new SetFlightAction(host, params);

        assertFalse(takeoff.tick());
        assertTrue(host.isFlying);
        assertTrue(Boolean.TRUE.equals(host.keyStates.get(ActionHost.Key.JUMP)));

        assertFalse(takeoff.tick());
        assertTrue(takeoff.tick());
        assertFalse(Boolean.TRUE.equals(host.keyStates.get(ActionHost.Key.JUMP)));
        assertTrue(takeoff.resultData().get("isFlying").getAsBoolean());

        JsonObject landParams = BridgeJson.object();
        landParams.addProperty("flying", false);
        SetFlightAction land = new SetFlightAction(host, landParams);
        assertTrue(land.tick());
        assertFalse(host.isFlying);
    }

    @Test(expected = ActionFailureException.class)
    public void setFlightRejectsWhenPlayerCannotFly() {
        FakeActionHost host = new FakeActionHost();
        host.allowFlying = false;
        JsonObject params = BridgeJson.object();
        params.addProperty("flying", true);
        SetFlightAction action = new SetFlightAction(host, params);
        action.tick();
    }

    @Test
    public void ocInputSendsTextWaitsAndReturnsScreenReadback() {
        FakeActionHost host = new FakeActionHost();
        host.guiOpen = true;
        JsonObject fakeOc = BridgeJson.object();
        fakeOc.addProperty("text", "OpenOS> ok");
        host.ocScreenSnapshot = fakeOc;

        JsonObject params = BridgeJson.object();
        params.addProperty("text", "echo ok");
        params.addProperty("enter", true);
        params.addProperty("waitTicks", 2);
        OcInputAction action = new OcInputAction(host, params);

        assertFalse(action.tick());
        assertEquals("echo ok", host.lastOcText);
        assertTrue(host.lastOcEnter);
        assertFalse(action.tick());
        assertTrue(action.tick());
        assertEquals("OpenOS> ok", action.resultData().getAsJsonObject("oc").get("text").getAsString());
    }

    @Test
    public void useItemWithSneakHoldsAndReleasesSneakAroundSendUseItem() {
        FakeActionHost host = new FakeActionHost();
        JsonObject params = BridgeJson.object();
        params.addProperty("ticks", 2);
        params.addProperty("sneak", true);
        UseItemAction action = new UseItemAction(host, params);

        assertFalse(action.tick());
        assertTrue(Boolean.TRUE.equals(host.keyStates.get(ActionHost.Key.SNEAK)));
        assertTrue(Boolean.TRUE.equals(host.keyStates.get(ActionHost.Key.USE_ITEM)));
        assertTrue(action.tick());
        assertFalse(Boolean.TRUE.equals(host.keyStates.get(ActionHost.Key.SNEAK)));
        assertFalse(Boolean.TRUE.equals(host.keyStates.get(ActionHost.Key.USE_ITEM)));
        assertTrue(action.resultData().get("sneak").getAsBoolean());
    }
}
