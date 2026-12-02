package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;

/**
 * Unit tests for {@link GuiClickAction}, {@link AttackEntityAction}, {@link QuestAction} and UUID decoding (1.3.0).
 */
public class ExtendedActionsTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.openPlainGui();
    }

    @Test
    public void guiClickSupportsNormalizedCoordinatesAndRejectsClosedGui() {
        JsonObject params = new JsonObject();
        params.addProperty("x", 0.25D);
        params.addProperty("y", 0.75D);
        params.addProperty("normalized", true);
        params.addProperty("button", 1);

        GuiClickAction action = new GuiClickAction(host, params);
        assertTrue(action.tick());
        assertEquals(0.25D, host.lastGuiX, 1e-6);
        assertEquals(0.75D, host.lastGuiY, 1e-6);
        assertTrue(host.lastGuiNormalized);
        assertEquals(1, host.lastGuiButton);

        host.serverCloseGui();
        try {
            new GuiClickAction(host, params);
            fail("closed GUI should fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
        }
    }

    @Test
    public void attackEntityForwardsTargetAndRange() {
        JsonObject params = new JsonObject();
        params.addProperty("entityId", 42);
        params.addProperty("maxRange", 3.5D);
        AttackEntityAction action = new AttackEntityAction(host, params);
        assertTrue(action.tick());
        assertEquals(Integer.valueOf(42), host.lastAttackEntityId);
        assertEquals(3.5D, host.lastAttackMaxRange, 1e-6);
        assertEquals("Zombie", action.resultData().get("entityName").getAsString());
    }

    @Test
    public void questActionValidatesOpAndDispatches() {
        JsonObject params = new JsonObject();
        params.addProperty("op", "checkbox");
        params.addProperty("questId", "AAAAAAAAAAAAAAAAAAAAAA==");
        params.addProperty("taskIndex", 2);

        QuestAction action = new QuestAction(host, params);
        assertTrue(action.tick());
        assertEquals("checkbox", host.lastQuestOp);
        assertEquals("AAAAAAAAAAAAAAAAAAAAAA==", host.lastQuestId);
        assertEquals(2, host.lastQuestTaskIndex);
        assertTrue(action.resultData().get("dispatched").getAsBoolean());

        JsonObject bad = new JsonObject();
        bad.addProperty("op", "delete_all");
        bad.addProperty("questId", "AAAAAAAAAAAAAAAAAAAAAA==");
        try {
            new QuestAction(host, bad);
            fail("unsupported op must throw IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("op"));
        }
    }
}
