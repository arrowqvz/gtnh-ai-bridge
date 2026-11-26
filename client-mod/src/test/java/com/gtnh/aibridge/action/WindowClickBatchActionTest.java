package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.util.Arrays;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import com.gtnh.aibridge.core.ActionFailureException;

/**
 * Unit tests for {@code window_click_batch} (§5.4.8): the click list parsing, the {@code delayTicks} idle ticks, the
 * {@code closeWhenDone} behaviour, the mid-batch container guard and a realistic GTNH multi step crafting sequence in
 * which an iron hammer stays in the crafting grid (GT tool recipes do not consume the tool) and is finally recovered.
 */
public class WindowClickBatchActionTest {

    private static final int WINDOW_ID = 3;
    private static final int SLOTS = 46;

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.openContainer(WINDOW_ID, SLOTS);
    }

    // ------------------------------------------------------------------
    // wire defaults and validation
    // ------------------------------------------------------------------

    @Test
    public void defaultsAreDelayOneAndCloseWhenDoneFalse() {
        WindowClickBatchAction action = new WindowClickBatchAction(host, params(click(0)));
        assertEquals(WindowClickBatchAction.DEFAULT_DELAY_TICKS, action.getDelayTicks());
        assertEquals(1, action.getDelayTicks());
        assertEquals(WindowClickBatchAction.DEFAULT_CLOSE_WHEN_DONE, action.isCloseWhenDone());
        assertFalse(action.isCloseWhenDone());
        assertEquals(1, action.getClicks().size());
        assertEquals(0, action.getClicks().get(0).button);
        assertEquals(0, action.getClicks().get(0).mode);
    }

    @Test
    public void missingClicksIsRejected() {
        try {
            new WindowClickBatchAction(host, new JsonObject());
            fail("clicks is required");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("clicks"));
        }
    }

    @Test
    public void emptyClicksIsRejected() {
        try {
            new WindowClickBatchAction(host, params(new JsonArray()));
            fail("clicks must not be empty");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("empty"));
        }
    }

    @Test
    public void nonArrayClicksIsRejected() {
        JsonObject params = new JsonObject();
        params.addProperty("clicks", 3);
        try {
            new WindowClickBatchAction(host, params);
            fail("clicks must be an array");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("array"));
        }
    }

    @Test
    public void clickEntryWithoutSlotIsRejected() {
        JsonArray clicks = new JsonArray();
        clicks.add(new JsonObject());
        try {
            new WindowClickBatchAction(host, params(clicks));
            fail("every click needs a slot");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
    }

    @Test
    public void clickEntryThatIsNotAnObjectIsRejected() {
        JsonArray clicks = new JsonArray();
        clicks.add(new JsonPrimitive(Integer.valueOf(4)));
        try {
            new WindowClickBatchAction(host, params(clicks));
            fail("a click entry must be an object");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("window_click objects"));
        }
    }

    @Test
    public void delayTicksOutsideZeroToTwentyIsRejected() {
        JsonObject tooBig = params(click(0));
        tooBig.addProperty("delayTicks", 21);
        expectInvalidRequest(tooBig, "delayTicks");

        JsonObject negative = params(click(0));
        negative.addProperty("delayTicks", -1);
        expectInvalidRequest(negative, "delayTicks");
    }

    @Test
    public void missingContainerGuiFailsWithExecutionError() {
        host.serverCloseGui();
        try {
            new WindowClickBatchAction(host, params(click(0)));
            fail("a batch needs an open container");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("click #0"));
        }
    }

    @Test
    public void mismatchedWindowIdInsideAClickFailsWithExecutionError() {
        JsonObject click = click(0);
        click.addProperty("windowId", WINDOW_ID + 1);
        try {
            new WindowClickBatchAction(host, params(click));
            fail("a stale windowId must fail");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("windowId"));
        }
    }

    // ------------------------------------------------------------------
    // delayTicks / closeWhenDone
    // ------------------------------------------------------------------

    @Test
    public void delayTicksOneInsertsOneIdleTickBetweenClicks() {
        WindowClickBatchAction action = new WindowClickBatchAction(host, params(click(0), click(1)));

        assertFalse(action.tick());
        assertEquals(1, host.countCalls("windowClick("));
        assertEquals(1, action.getClicksPerformed());
        assertEquals(1, action.getWaitRemaining());

        // idle tick: no click, the server can answer the previous transaction
        assertFalse(action.tick());
        assertEquals(1, host.countCalls("windowClick("));
        assertEquals(1, action.getClicksPerformed());
        assertEquals(0, action.getWaitRemaining());

        assertTrue(action.tick());
        assertEquals(2, host.countCalls("windowClick("));
        assertEquals(2, action.getClicksPerformed());
        assertEquals("windowClick(3,0,0,0)", host.calls.get(host.indexOfCall("windowClick(")));
        assertEquals(3, action.getTicks());
    }

    @Test
    public void delayTicksZeroClicksEverythingInOneTick() {
        JsonObject params = params(click(0), click(1), click(2));
        params.addProperty("delayTicks", 0);
        WindowClickBatchAction action = new WindowClickBatchAction(host, params);

        assertTrue(action.tick());
        assertEquals(3, host.countCalls("windowClick("));
        assertEquals(3, action.getClicksPerformed());
        assertEquals(1, action.getTicks());
    }

    @Test
    public void closeWhenDoneClosesTheScreenAfterTheFinalClick() {
        JsonObject params = params(click(0));
        params.addProperty("closeWhenDone", true);
        WindowClickBatchAction action = new WindowClickBatchAction(host, params);

        assertTrue(action.tick());
        assertEquals(1, host.countCalls("windowClick("));
        assertEquals(1, host.closeGuiCalls);
        assertFalse(host.isGuiOpen());
        assertTrue(action.isGuiClosed());
        assertTrue(action.resultData().get("guiClosed").getAsBoolean());
    }

    @Test
    public void withoutCloseWhenDoneTheScreenStaysOpen() {
        WindowClickBatchAction action = new WindowClickBatchAction(host, params(click(0)));
        assertTrue(action.tick());
        assertEquals(0, host.closeGuiCalls);
        assertTrue(host.isGuiOpen());
        assertFalse(action.isGuiClosed());
    }

    @Test
    public void containerClosedMidBatchFailsWithExecutionError() {
        WindowClickBatchAction action = new WindowClickBatchAction(host, params(click(0), click(1)));
        assertFalse(action.tick());
        assertEquals(1, host.countCalls("windowClick("));

        // the player (or the server) closed the screen while the batch was waiting
        host.serverCloseGui();
        try {
            action.tick(); // idle tick
            action.tick(); // must detect the vanished container before click #1
            fail("a vanished container must fail the batch");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("click #1"));
        }
        assertEquals(1, host.countCalls("windowClick("));
    }

    @Test
    public void windowIdChangedMidBatchFailsWithExecutionError() {
        WindowClickBatchAction action = new WindowClickBatchAction(host, params(click(0), click(1)));
        action.tick();
        host.openContainer(WINDOW_ID + 5, SLOTS);
        action.tick();
        try {
            action.tick();
            fail("a changed windowId must fail the batch");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("window id"));
        }
    }

    // ------------------------------------------------------------------
    // realistic GTNH crafting sequence (iron hammer stays in the grid)
    // ------------------------------------------------------------------

    /**
     * Emulates a GTNH crafting table with a GT tool recipe:
     * <ul>
     * <li>slot 0 = crafting output; taking it consumes one input from slot 2 but <strong>keeps the hammer</strong> in
     * slot 1 (GT tool recipes return the tool),</li>
     * <li>slot 1 = the iron hammer,</li>
     * <li>slot 2 = input item,</li>
     * <li>slot 10 = storage slot of the chest the table was opened from.</li>
     * </ul>
     */
    private void installGtToolRecipe() {
        host.clickHandler = new FakeActionHost.ClickHandler() {

            @Override
            public void onClick(FakeActionHost fake, int slot, int button, int mode) {
                if (button != 0 || mode != 0) {
                    return;
                }
                if (slot == 0) {
                    JsonObject input = fake.getSlotItem(2);
                    if (fake.cursorItem == null && input != null) {
                        int remaining = input.get("count").getAsInt() - 1;
                        if (remaining <= 0) {
                            fake.removeSlotItem(2);
                        } else {
                            input.addProperty("count", remaining);
                            fake.setSlotItem(2, input);
                        }
                        // the crafted iron plate lands on the cursor, the hammer stays in slot 1
                        fake.cursorItem = FakeActionHost.item("gregtech:gt.metaitem.01", 1);
                    }
                } else if (slot == 10) {
                    if (fake.cursorItem != null) {
                        JsonObject stored = fake.getSlotItem(10);
                        if (stored == null) {
                            fake.setSlotItem(10, fake.cursorItem);
                        } else {
                            stored.addProperty(
                                    "count",
                                    stored.get("count").getAsInt() + fake.cursorItem.get("count").getAsInt());
                        }
                        fake.cursorItem = null;
                    }
                } else if (slot == 1) {
                    JsonObject hammer = fake.getSlotItem(1);
                    if (fake.cursorItem == null && hammer != null) {
                        fake.cursorItem = hammer;
                        fake.removeSlotItem(1);
                    }
                }
            }
        };
    }

    @Test
    public void gtnhHammerStaysInTheCraftingGridAndIsRecovered() {
        host.setSlotItem(1, FakeActionHost.item("gregtech:gt.metatool.01", 1));
        host.setSlotItem(2, FakeActionHost.item("gregtech:gt.metaitem.02", 2));
        installGtToolRecipe();

        JsonObject params = params(click(0), click(10), click(0), click(10), click(1));
        params.addProperty("delayTicks", 1);
        WindowClickBatchAction action = new WindowClickBatchAction(host, params);

        assertEquals(5, action.getClicks().size());

        int ticks = 0;
        while (!action.tick()) {
            ticks++;
            assertTrue("the batch must terminate", ticks < 50);
        }
        ticks++;
        assertEquals(9, ticks);
        assertEquals(5, action.getClicksPerformed());

        // two crafts: the crafted plates were deposited into slot 10 and the input is used up
        assertNotNull(host.getSlotItem(10));
        assertEquals(2, host.getSlotItem(10).get("count").getAsInt());
        assertNull(host.getSlotItem(2));

        // the hammer was never consumed by the tool recipe and is now recovered on the cursor
        assertNull(host.getSlotItem(1));
        assertNotNull(host.cursorItem);
        assertEquals("gregtech:gt.metatool.01", host.cursorItem.get("item").getAsString());

        // the screen stayed open because closeWhenDone defaults to false
        assertEquals(0, host.closeGuiCalls);
        assertTrue(host.isGuiOpen());

        // exactly five clicks, in order, all against the open window
        assertEquals(
                Arrays.asList(
                        "windowClick(3,0,0,0)",
                        "windowClick(3,10,0,0)",
                        "windowClick(3,0,0,0)",
                        "windowClick(3,10,0,0)",
                        "windowClick(3,1,0,0)"),
                host.callsStartingWith("windowClick("));
        assertEquals("windowClick(3,1,0,0)", host.lastCall());

        JsonObject data = action.resultData();
        assertEquals(5, data.get("requestedClicks").getAsInt());
        assertEquals(5, data.get("clicksPerformed").getAsInt());
        assertEquals(1, data.get("delayTicks").getAsInt());
        assertFalse(data.get("closeWhenDone").getAsBoolean());
        assertFalse(data.get("guiClosed").getAsBoolean());
        assertEquals(5, data.getAsJsonArray("clicks").size());

        JsonObject lastClick = data.getAsJsonArray("clicks").get(4).getAsJsonObject();
        assertEquals(1, lastClick.get("slot").getAsInt());
        assertEquals(WINDOW_ID, lastClick.get("windowId").getAsInt());
        assertEquals(
                "gregtech:gt.metatool.01",
                lastClick.get("cursorItem").getAsJsonObject().get("item").getAsString());
        assertTrue(lastClick.get("slotItem").isJsonNull());

        JsonObject firstCraft = data.getAsJsonArray("clicks").get(0).getAsJsonObject();
        assertEquals(0, firstCraft.get("slot").getAsInt());
        assertEquals(
                "gregtech:gt.metaitem.01",
                firstCraft.get("cursorItem").getAsJsonObject().get("item").getAsString());
    }

    @Test
    public void abortLeavesExecutedClicksInPlace() {
        WindowClickBatchAction action = new WindowClickBatchAction(host, params(click(0), click(1)));
        action.tick();
        assertEquals(1, action.getClicksPerformed());
        action.abort("paused");
        assertEquals(1, action.getClicksPerformed());
        assertEquals(1, host.countCalls("windowClick("));
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private void expectInvalidRequest(JsonObject params, String field) {
        try {
            new WindowClickBatchAction(host, params);
            fail("params." + field + " must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains(field));
        } catch (ActionFailureException unexpected) {
            fail("an out of range " + field + " is a parameter error, not " + unexpected.getErrorCode());
        }
    }

    private static JsonObject click(int slot) {
        JsonObject click = new JsonObject();
        click.addProperty("slot", slot);
        return click;
    }

    private static JsonObject params(JsonObject... clicks) {
        JsonArray array = new JsonArray();
        for (JsonObject click : clicks) {
            array.add(click);
        }
        return params(array);
    }

    private static JsonObject params(JsonArray clicks) {
        JsonObject params = new JsonObject();
        params.add("clicks", clicks);
        return params;
    }
}
