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
import com.gtnh.aibridge.core.ActionFactory;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.ITickAction;

/**
 * Routing tests for {@link ActionRegistry}: every one of the nine phase 2 atomic actions must be reachable by its wire
 * name, unknown names must return {@code null} (so the queue answers {@code EXECUTION_ERROR}), and the parameter
 * parsing of each action must keep its documented defaults.
 */
public class ActionRegistryTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.setBlock(2, 1, 0, "minecraft:crafting_table");
        host.setCrosshair(2, 1, 0, 5);
        host.openContainer(1, 46);
    }

    @Test
    public void registryImplementsTheNinePhaseTwoActionsInContractOrder() {
        assertEquals(
                Arrays.asList(
                        "look_at",
                        "move_step",
                        "select_hotbar",
                        "mine_block",
                        "interact_block",
                        "use_item",
                        "window_click",
                        "window_click_batch",
                        "open_inventory",
                        "close_gui",
                        "screenshot",
                        "gui_click",
                        "attack_entity",
                        "quest_action",
                        "send_chat",
                        "set_flight",
                        "oc_input"),
                ActionRegistry.IMPLEMENTED_ACTIONS);
    }

    @Test
    public void registryIsAnActionFactory() {
        assertTrue(ActionFactory.class.isAssignableFrom(ActionRegistry.class));
    }

    @Test
    public void everyImplementedActionIsRecognised() {
        for (String name : ActionRegistry.IMPLEMENTED_ACTIONS) {
            assertTrue(name + " must be implemented", ActionRegistry.isImplemented(name));
        }
        assertTrue(ActionRegistry.isImplemented("  look_at  "));
    }

    @Test
    public void unknownNamesAreNotImplemented() {
        assertFalse(ActionRegistry.isImplemented(null));
        assertFalse(ActionRegistry.isImplemented(""));
        assertFalse(ActionRegistry.isImplemented("   "));
        assertFalse(ActionRegistry.isImplemented("stop_all"));
        assertFalse(ActionRegistry.isImplemented("teleport"));
    }

    @Test
    public void publicCreateReturnsNullForUnknownNamesWithoutTouchingMinecraft() {
        ActionRegistry registry = new ActionRegistry(null);
        assertNull(registry.create(null, new JsonObject()));
        assertNull(registry.create("", new JsonObject()));
        assertNull(registry.create("stop_all", new JsonObject()));
        assertNull(registry.create("teleport", new JsonObject()));
    }

    @Test
    public void everyActionIsRoutedToItsImplementation() {
        ITickAction look = ActionRegistry.create("look_at", paramsWith("yaw", 0, "pitch", 0), host);
        assertTrue(look instanceof LookAction);
        assertEquals("look_at", look.name());

        ITickAction move = ActionRegistry.create("move_step", paramsWith("direction", "forward"), host);
        assertTrue(move instanceof MoveAction);
        assertEquals("move_step", move.name());

        ITickAction hotbar = ActionRegistry.create("select_hotbar", paramsWith("slot", 4), host);
        assertTrue(hotbar instanceof SelectHotbarAction);
        assertEquals("select_hotbar", hotbar.name());

        ITickAction mine = ActionRegistry.create("mine_block", posParams(2, 1, 0), host);
        assertTrue(mine instanceof MineBlockAction);

        ITickAction interact = ActionRegistry.create("interact_block", posParams(2, 1, 0), host);
        assertTrue(interact instanceof InteractBlockAction);

        ITickAction use = ActionRegistry.create("use_item", new JsonObject(), host);
        assertTrue(use instanceof UseItemAction);

        ITickAction click = ActionRegistry.create("window_click", paramsWith("slot", 0), host);
        assertTrue(click instanceof WindowClickAction);

        ITickAction batch = ActionRegistry.create("window_click_batch", clicksParams(), host);
        assertTrue(batch instanceof WindowClickBatchAction);

        ITickAction openInv = ActionRegistry.create("open_inventory", new JsonObject(), host);
        assertTrue(openInv instanceof OpenInventoryAction);

        ITickAction close = ActionRegistry.create("close_gui", new JsonObject(), host);
        assertTrue(close instanceof CloseGuiAction);

        ITickAction shot = ActionRegistry.create("screenshot", new JsonObject(), host);
        assertTrue(shot instanceof ScreenshotAction);
        assertEquals("screenshot", shot.name());

        ITickAction guiClick = ActionRegistry.create("gui_click", paramsWith("x", 10, "y", 20), host);
        assertTrue(guiClick instanceof GuiClickAction);
        assertEquals("gui_click", guiClick.name());

        ITickAction attack = ActionRegistry.create("attack_entity", new JsonObject(), host);
        assertTrue(attack instanceof AttackEntityAction);
        assertEquals("attack_entity", attack.name());

        JsonObject questParams = paramsWith("op", "claim");
        questParams.addProperty("questId", "AAAAAAAAAAAAAAAAAAAAAA==");
        ITickAction quest = ActionRegistry.create("quest_action", questParams, host);
        assertTrue(quest instanceof QuestAction);
        assertEquals("quest_action", quest.name());

        ITickAction chat = ActionRegistry.create("send_chat", paramsWith("message", "/home"), host);
        assertTrue(chat instanceof SendChatAction);
        assertEquals("send_chat", chat.name());

        JsonObject flyParams = new JsonObject();
        flyParams.addProperty("flying", true);
        ITickAction flight = ActionRegistry.create("set_flight", flyParams, host);
        assertTrue(flight instanceof SetFlightAction);
        assertEquals("set_flight", flight.name());

        ITickAction oc = ActionRegistry.create("oc_input", paramsWith("text", "ls"), host);
        assertTrue(oc instanceof OcInputAction);
        assertEquals("oc_input", oc.name());
    }

    @Test
    public void whiteSpaceAroundTheWireNameIsTolerated() {
        ITickAction action = ActionRegistry.create("  select_hotbar \n", paramsWith("slot", 2), host);
        assertTrue(action instanceof SelectHotbarAction);
    }

    @Test
    public void createWithHostReturnsNullForUnknownNames() {
        assertNull(ActionRegistry.create((String) null, new JsonObject(), host));
        assertNull(ActionRegistry.create("", new JsonObject(), host));
        assertNull(ActionRegistry.create("stop_all", new JsonObject(), host));
        assertNull(ActionRegistry.create("click_everything", new JsonObject(), host));
    }

    @Test
    public void routingKeepsTheDocumentedDefaults() {
        MoveAction move = (MoveAction) ActionRegistry.create("move_step", paramsWith("direction", "forward"), host);
        assertNotNull(move);
        assertEquals(10, move.getTicks());

        UseItemAction use = (UseItemAction) ActionRegistry.create("use_item", new JsonObject(), host);
        assertEquals(1, use.getTicks());
        assertTrue(use.isRelease());

        WindowClickAction click = (WindowClickAction) ActionRegistry.create("window_click", paramsWith("slot", 0), host);
        assertEquals(WindowClickAction.DEFAULT_BUTTON, click.getButton());
        assertEquals(WindowClickAction.DEFAULT_MODE, click.getMode());

        WindowClickBatchAction batch = (WindowClickBatchAction) ActionRegistry.create(
                "window_click_batch",
                clicksParams(),
                host);
        assertEquals(1, batch.getDelayTicks());
        assertFalse(batch.isCloseWhenDone());

        CloseGuiAction close = (CloseGuiAction) ActionRegistry.create("close_gui", new JsonObject(), host);
        assertNull(close.getRequestedWindowId());
    }

    @Test
    public void routingPropagatesParameterErrorsAsIllegalArgument() {
        try {
            ActionRegistry.create("select_hotbar", paramsWith("slot", 9), host);
            fail("slot 9 is outside the hotbar");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
    }

    @Test
    public void routingPropagatesExecutionErrorsAsActionFailure() {
        host.serverCloseGui();
        try {
            ActionRegistry.create("window_click", paramsWith("slot", 0), host);
            fail("window_click needs an open container");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
        }
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private static JsonObject paramsWith(String key, int value) {
        JsonObject params = new JsonObject();
        params.addProperty(key, value);
        return params;
    }

    private static JsonObject paramsWith(String key, String value) {
        JsonObject params = new JsonObject();
        params.addProperty(key, value);
        return params;
    }

    private static JsonObject paramsWith(String key1, int value1, String key2, int value2) {
        JsonObject params = paramsWith(key1, value1);
        params.addProperty(key2, value2);
        return params;
    }

    private static JsonObject posParams(int x, int y, int z) {
        JsonObject params = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(new JsonPrimitive(Integer.valueOf(x)));
        pos.add(new JsonPrimitive(Integer.valueOf(y)));
        pos.add(new JsonPrimitive(Integer.valueOf(z)));
        params.add("pos", pos);
        return params;
    }

    private static JsonObject clicksParams() {
        JsonObject click = new JsonObject();
        click.addProperty("slot", 0);
        JsonArray clicks = new JsonArray();
        clicks.add(click);
        JsonObject params = new JsonObject();
        params.add("clicks", clicks);
        return params;
    }
}
