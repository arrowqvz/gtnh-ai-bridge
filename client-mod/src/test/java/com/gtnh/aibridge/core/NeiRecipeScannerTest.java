package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import com.google.gson.JsonObject;

/**
 * Unit tests for {@link NeiRecipeScanner} grid/query helpers and {@link MainThreadTaskQueue} {@code get_recipes}
 * routing while paused.
 */
public class NeiRecipeScannerTest {

    @Test
    public void mapsNei3x3CoordinatesToCraftingGridSlots() {
        assertEquals(1, NeiRecipeScanner.computeCraftingGridSlot(25, 6));
        assertEquals(2, NeiRecipeScanner.computeCraftingGridSlot(43, 6));
        assertEquals(3, NeiRecipeScanner.computeCraftingGridSlot(61, 6));
        assertEquals(4, NeiRecipeScanner.computeCraftingGridSlot(25, 24));
        assertEquals(5, NeiRecipeScanner.computeCraftingGridSlot(43, 24));
        assertEquals(6, NeiRecipeScanner.computeCraftingGridSlot(61, 24));
        assertEquals(7, NeiRecipeScanner.computeCraftingGridSlot(25, 42));
        assertEquals(8, NeiRecipeScanner.computeCraftingGridSlot(43, 42));
        assertEquals(9, NeiRecipeScanner.computeCraftingGridSlot(61, 42));
        assertEquals(-1, NeiRecipeScanner.computeCraftingGridSlot(119, 24)); // output slot
    }

    @Test
    public void parsesQueriesAndScoresExactMatchesHigherThanSubstrings() {
        NeiRecipeScanner.ParsedQuery withMeta = NeiRecipeScanner.parseQuery("minecraft:planks:2", null);
        assertEquals("minecraft:planks", withMeta.base);
        assertEquals(Integer.valueOf(2), withMeta.meta);

        NeiRecipeScanner.ParsedQuery plain = NeiRecipeScanner.parseQuery("iron_ingot", null);
        assertEquals("iron_ingot", plain.base);
        assertNull(plain.meta);

        int exactScore = NeiRecipeScanner.scoreItemMatch("minecraft:planks", "minecraft:planks", 2, "Birch Wood Planks", 2);
        int subScore = NeiRecipeScanner.scoreItemMatch("planks", "minecraft:oak_planks", 0, "Oak Planks", null);
        int mismatchMeta = NeiRecipeScanner.scoreItemMatch("minecraft:planks", "minecraft:planks", 0, "Oak Planks", 2);
        assertTrue(exactScore > subScore);
        assertEquals(0, mismatchMeta);
    }

    @Test
    public void mainThreadQueueAnswersGetRecipesWhilePaused() throws Exception {
        MainThreadTaskQueue queue = new MainThreadTaskQueue(new MainThreadTaskQueue.Context() {

            @Override
            public boolean isInWorld() {
                return true;
            }

            @Override
            public boolean isPaused() {
                return true;
            }

            @Override
            public PauseReason getPauseReason() {
                return PauseReason.USER_HOTKEY_F8;
            }

            @Override
            public JsonObject buildStateSnapshot(long tick) {
                return BridgeJson.object();
            }

            @Override
            public String applyPauseRequest(boolean paused) {
                return null;
            }

            @Override
            public void stopAll() {
            }

            @Override
            public ITickAction createAction(String actionName, JsonObject params) {
                return null;
            }

            @Override
            public JsonObject queryRecipes(JsonObject params) {
                JsonObject out = BridgeJson.object();
                out.addProperty("available", true);
                out.addProperty("query", BridgeJson.getString(params, "query", ""));
                out.addProperty("recipeCount", 1);
                out.add("recipes", BridgeJson.array());
                return out;
            }
        });

        JsonObject req = BridgeJson.object();
        req.addProperty("type", "request");
        req.addProperty("reqId", "recipe-1");
        req.addProperty("cmd", MainThreadTaskQueue.CMD_GET_RECIPES);
        JsonObject params = BridgeJson.object();
        params.addProperty("query", "chest");
        req.add("params", params);

        MainThreadTaskQueue.Request pending = queue.submit(req);
        queue.tick();
        JsonObject resp = pending.await(1000L);
        assertTrue(resp.get("ok").getAsBoolean());
        assertTrue(resp.get("paused").getAsBoolean());
        assertFalse(resp.getAsJsonObject("data").get("recipes").isJsonNull());
        assertEquals("chest", resp.getAsJsonObject("data").get("query").getAsString());
        assertEquals(1, resp.getAsJsonObject("data").get("recipeCount").getAsInt());
    }
}
