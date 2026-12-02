package com.gtnh.aibridge.core;

import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.block.Block;
import net.minecraft.creativetab.CreativeTabs;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.item.crafting.CraftingManager;
import net.minecraft.item.crafting.FurnaceRecipes;
import net.minecraft.item.crafting.IRecipe;
import net.minecraft.item.crafting.ShapedRecipes;
import net.minecraft.item.crafting.ShapelessRecipes;

/**
 * Pure client-side NEI recipe lookup (1.3.2).
 *
 * <p>
 * Reflectively queries GTNH NotEnoughItems ({@code ItemList.items}, {@code GuiCraftingRecipe.getCraftingHandlers},
 * {@code GuiUsageRecipe.getUsageHandlers}) and falls back to vanilla {@link CraftingManager} / {@link FurnaceRecipes}
 * when NEI is absent or still indexing. Static matching and 3x3 coordinate helpers live here without client UI state
 * so JUnit tests can verify them directly.
 * </p>
 */
public final class NeiRecipeScanner {

    /**
     * Maps standard NEI 3x3 crafting grid offsets ({@code PositionedStack.relx/rely}) onto slot numbers {@code 1..9}.
     *
     * @param relx horizontal offset inside NEI crafting recipe GUI
     * @param rely vertical offset inside NEI crafting recipe GUI
     * @return crafting slot {@code 1..9}, or {@code -1} when outside the 3x3 grid
     */
    public static int computeCraftingGridSlot(int relx, int rely) {
        if (relx < 20 || relx > 75 || rely < 0 || rely > 55) {
            return -1;
        }
        int col = (relx - 25) / 18;
        int row = (rely - 6) / 18;
        if (col < 0 || col > 2 || row < 0 || row > 2) {
            return -1;
        }
        return row * 3 + col + 1;
    }

    /**
     * Parses an item query that may end with {@code :meta} (e.g. {@code minecraft:planks:1}).
     *
     * @param rawQuery caller query string
     * @param explicitMeta optional explicit meta override
     * @return normalized {@link ParsedQuery}
     */
    public static ParsedQuery parseQuery(String rawQuery, Integer explicitMeta) {
        String trimmed = rawQuery == null ? "" : rawQuery.trim();
        Integer meta = explicitMeta;
        String base = trimmed;
        int firstColon = trimmed.indexOf(':');
        int lastColon = trimmed.lastIndexOf(':');
        if (firstColon >= 0 && lastColon > firstColon) {
            String suffix = trimmed.substring(lastColon + 1).trim();
            try {
                if (meta == null && !suffix.isEmpty() && !"*".equals(suffix)) {
                    meta = Integer.valueOf(Integer.parseInt(suffix));
                }
                base = trimmed.substring(0, lastColon).trim();
            } catch (NumberFormatException ignored) {
                // keep full query when suffix is non-numeric
            }
        }
        return new ParsedQuery(trimmed, base, meta);
    }

    /**
     * Scores how well an item matches a caller query ({@code 0} means no match).
     *
     * @param query normalized query (without trailing numeric meta)
     * @param registryId {@code modid:name}
     * @param meta stack damage / metadata
     * @param displayName localized display name
     * @param wantedMeta optional metadata filter
     * @return match score ({@code 100} = exact registry + meta, {@code 0} = miss)
     */
    public static int scoreItemMatch(
            String query,
            String registryId,
            int meta,
            String displayName,
            Integer wantedMeta) {
        if (query == null || query.trim().isEmpty()) {
            return 0;
        }
        if (wantedMeta != null && wantedMeta.intValue() != meta) {
            return 0;
        }
        String q = query.trim().toLowerCase(Locale.ROOT);
        String id = registryId == null ? "" : registryId.toLowerCase(Locale.ROOT);
        String name = displayName == null ? "" : displayName.toLowerCase(Locale.ROOT);
        int colon = id.indexOf(':');
        String shortId = colon >= 0 ? id.substring(colon + 1) : id;

        if (id.equals(q)) {
            return wantedMeta != null ? 100 : (meta == 0 ? 95 : 90);
        }
        if (shortId.equals(q)) {
            return wantedMeta != null ? 92 : (meta == 0 ? 88 : 84);
        }
        if (name.equals(q)) {
            return 80;
        }
        if (id.startsWith(q) || shortId.startsWith(q)) {
            return 65;
        }
        if (name.startsWith(q)) {
            return 60;
        }
        if (id.contains(q) || name.contains(q)) {
            return 40;
        }
        return 0;
    }

    /** Parsed query + optional integer metadata. */
    public static final class ParsedQuery {
        public final String raw;
        public final String base;
        public final Integer meta;

        public ParsedQuery(String raw, String base, Integer meta) {
            this.raw = raw;
            this.base = base;
            this.meta = meta;
        }
    }

    /**
     * Executes a recipe or usage query on the client thread.
     *
     * @param params request parameters ({@code query}, optional {@code meta}, {@code mode}, {@code handler},
     *        {@code maxRecipes}, {@code maxItems})
     * @return JSON document compliant with {@code get_recipes} / {@code GET /recipes}
     */
    @SideOnly(Side.CLIENT)
    public JsonObject query(JsonObject params) {
        String rawQuery = BridgeJson.getString(params, "query", "").trim();
        Integer explicitMeta = null;
        if (params != null && params.has("meta") && !params.get("meta").isJsonNull()) {
            explicitMeta = Integer.valueOf(BridgeJson.getInt(params, "meta", 0));
        }
        String mode = BridgeJson.getString(params, "mode", "crafting").trim().toLowerCase(Locale.ROOT);
        if (!"usage".equals(mode)) {
            mode = "crafting";
        }
        String handlerFilter = BridgeJson.getString(params, "handler", "").trim().toLowerCase(Locale.ROOT);
        int maxRecipes = clamp(BridgeJson.getInt(params, "maxRecipes", 8), 1, 32);
        int maxItems = clamp(BridgeJson.getInt(params, "maxItems", 5), 1, 10);

        JsonObject doc = BridgeJson.object();
        doc.addProperty("query", rawQuery);
        doc.addProperty("mode", mode);
        if (rawQuery.isEmpty()) {
            doc.addProperty("available", false);
            doc.addProperty("reason", "query parameter is required");
            doc.add("matchedItems", BridgeJson.array());
            doc.addProperty("recipeCount", 0);
            doc.add("recipes", BridgeJson.array());
            return doc;
        }

        ParsedQuery parsed = parseQuery(rawQuery, explicitMeta);
        List<ItemStack> matched = findMatchingStacks(parsed, maxItems);
        JsonArray matchedJson = BridgeJson.array();
        for (int index = 0; index < matched.size(); index++) {
            JsonObject itemJson = InventoryScanner.itemToJson(matched.get(index), null);
            if (itemJson != null) {
                matchedJson.add(itemJson);
            }
        }
        doc.add("matchedItems", matchedJson);

        if (matched.isEmpty()) {
            doc.addProperty("available", true);
            doc.addProperty("source", isNeiAvailable() ? "nei" : "vanilla_fallback");
            doc.addProperty("recipeCount", 0);
            doc.add("recipes", BridgeJson.array());
            return doc;
        }

        JsonArray recipes = BridgeJson.array();
        String source = "nei";
        if (isNeiAvailable()) {
            try {
                queryNeiRecipes(matched, mode, handlerFilter, maxRecipes, recipes);
            } catch (Throwable throwable) {
                source = "vanilla_fallback";
                queryVanillaRecipes(matched, mode, handlerFilter, maxRecipes, recipes);
            }
        } else {
            source = "vanilla_fallback";
            queryVanillaRecipes(matched, mode, handlerFilter, maxRecipes, recipes);
        }

        doc.addProperty("available", true);
        doc.addProperty("source", source);
        doc.addProperty("recipeCount", recipes.size());
        doc.add("recipes", recipes);
        return doc;
    }

    @SideOnly(Side.CLIENT)
    private static boolean isNeiAvailable() {
        try {
            Class.forName("codechicken.nei.recipe.GuiCraftingRecipe", false, NeiRecipeScanner.class.getClassLoader());
            return true;
        } catch (Throwable ignored) {
            return false;
        }
    }

    @SideOnly(Side.CLIENT)
    private static List<ItemStack> findMatchingStacks(ParsedQuery parsed, int maxItems) {
        final class Scored {
            final int score;
            final ItemStack stack;

            Scored(int score, ItemStack stack) {
                this.score = score;
                this.stack = stack;
            }
        }

        List<Scored> scored = new ArrayList<Scored>();
        Set<String> seenKeys = new HashSet<String>();

        List<ItemStack> pool = new ArrayList<ItemStack>();
        try {
            Class<?> itemListClass = Class.forName(
                    "codechicken.nei.ItemList",
                    false,
                    NeiRecipeScanner.class.getClassLoader());
            Object itemsObj = itemListClass.getField("items").get(null);
            if (itemsObj instanceof List) {
                List<?> rawList = (List<?>) itemsObj;
                for (int index = 0; index < rawList.size(); index++) {
                    Object elem = rawList.get(index);
                    if (elem instanceof ItemStack) {
                        pool.add((ItemStack) elem);
                    }
                }
            }
        } catch (Throwable ignored) {
            // fall back to registries below
        }

        if (pool.isEmpty()) {
            collectRegistryStacks(pool);
        }

        for (int index = 0; index < pool.size(); index++) {
            ItemStack stack = pool.get(index);
            if (stack == null || stack.getItem() == null) {
                continue;
            }
            String id = InventoryScanner.itemId(stack.getItem());
            int meta = stack.getItemDamage();
            String displayName = safeDisplayName(stack);
            int score = scoreItemMatch(parsed.base, id, meta, displayName, parsed.meta);
            if (score <= 0) {
                continue;
            }
            String key = id + ":" + meta;
            if (seenKeys.add(key)) {
                scored.add(new Scored(score, stack.copy()));
            }
        }

        Collections.sort(scored, new Comparator<Scored>() {

            @Override
            public int compare(Scored left, Scored right) {
                int byScore = Integer.compare(right.score, left.score);
                if (byScore != 0) {
                    return byScore;
                }
                return Integer.compare(left.stack.getItemDamage(), right.stack.getItemDamage());
            }
        });

        List<ItemStack> out = new ArrayList<ItemStack>(Math.min(maxItems, scored.size()));
        for (int index = 0; index < scored.size() && out.size() < maxItems; index++) {
            out.add(scored.get(index).stack);
        }
        return out;
    }

    @SideOnly(Side.CLIENT)
    @SuppressWarnings("unchecked")
    private static void collectRegistryStacks(List<ItemStack> out) {
        try {
            for (Object keyObj : Item.itemRegistry.getKeys()) {
                Object obj = Item.itemRegistry.getObject(keyObj);
                if (!(obj instanceof Item)) {
                    continue;
                }
                Item item = (Item) obj;
                try {
                    List<ItemStack> subs = new ArrayList<ItemStack>();
                    item.getSubItems(item, (CreativeTabs) null, subs);
                    if (!subs.isEmpty()) {
                        out.addAll(subs);
                    } else {
                        out.add(new ItemStack(item, 1, 0));
                    }
                } catch (Throwable ignored) {
                    out.add(new ItemStack(item, 1, 0));
                }
            }
        } catch (Throwable ignored) {
            // ignore partial registries
        }
        if (out.isEmpty()) {
            try {
                for (Object keyObj : Block.blockRegistry.getKeys()) {
                    Object obj = Block.blockRegistry.getObject(keyObj);
                    if (obj instanceof Block) {
                        Item item = Item.getItemFromBlock((Block) obj);
                        if (item != null) {
                            out.add(new ItemStack(item, 1, 0));
                        }
                    }
                }
            } catch (Throwable ignored) {
                // ignore
            }
        }
    }

    @SideOnly(Side.CLIENT)
    private static void queryNeiRecipes(
            List<ItemStack> targets,
            String mode,
            String handlerFilter,
            int maxRecipes,
            JsonArray out) throws Exception {
        ClassLoader loader = NeiRecipeScanner.class.getClassLoader();
        String className = "usage".equals(mode)
                ? "codechicken.nei.recipe.GuiUsageRecipe"
                : "codechicken.nei.recipe.GuiCraftingRecipe";
        String methodName = "usage".equals(mode) ? "getUsageHandlers" : "getCraftingHandlers";
        Class<?> guiRecipeClass = Class.forName(className, false, loader);
        Method getHandlers = guiRecipeClass.getMethod(methodName, String.class, Object[].class);

        Class<?> handlerClass = Class.forName("codechicken.nei.recipe.IRecipeHandler", false, loader);
        Method mGetHandlerId = handlerClass.getMethod("getHandlerId");
        Method mGetRecipeName = handlerClass.getMethod("getRecipeName");
        Method mNumRecipes = handlerClass.getMethod("numRecipes");
        Method mGetIngredients = handlerClass.getMethod("getIngredientStacks", int.class);
        Method mGetOthers = handlerClass.getMethod("getOtherStacks", int.class);
        Method mGetResults = safeMethod(handlerClass, "getResultStacks", int.class);
        Method mGetResultSingle = safeMethod(handlerClass, "getResultStack", int.class);

        Set<String> dedupe = new HashSet<String>();
        for (int tIdx = 0; tIdx < targets.size() && out.size() < maxRecipes; tIdx++) {
            ItemStack target = targets.get(tIdx);
            Object rawHandlers = getHandlers.invoke(null, "item", new Object[] { target });
            if (!(rawHandlers instanceof List)) {
                continue;
            }
            List<?> handlers = (List<?>) rawHandlers;
            for (int hIdx = 0; hIdx < handlers.size() && out.size() < maxRecipes; hIdx++) {
                Object handler = handlers.get(hIdx);
                if (handler == null) {
                    continue;
                }
                String recipeName = String.valueOf(mGetRecipeName.invoke(handler));
                String handlerId = safeString(mGetHandlerId, handler);
                if (!handlerFilter.isEmpty()
                        && !recipeName.toLowerCase(Locale.ROOT).contains(handlerFilter)
                        && !handlerId.toLowerCase(Locale.ROOT).contains(handlerFilter)) {
                    continue;
                }
                int count = ((Integer) mNumRecipes.invoke(handler)).intValue();
                boolean isCraftingTable = isCraftingHandler(handlerId, recipeName);
                int perHandlerCap = Math.min(count, maxRecipes);
                for (int rIdx = 0; rIdx < perHandlerCap && out.size() < maxRecipes; rIdx++) {
                    JsonObject recipeJson = BridgeJson.object();
                    recipeJson.addProperty("handlerName", recipeName);
                    recipeJson.addProperty("handlerId", handlerId);
                    recipeJson.addProperty("recipeIndex", rIdx);
                    recipeJson.addProperty("isCraftingTable", isCraftingTable);

                    JsonArray outputs = BridgeJson.array();
                    if (mGetResults != null) {
                        Object resList = mGetResults.invoke(handler, Integer.valueOf(rIdx));
                        if (resList instanceof List) {
                            for (Object ps : (List<?>) resList) {
                                JsonObject psJson = positionedStackToJson(ps, false);
                                if (psJson != null) {
                                    outputs.add(psJson);
                                }
                            }
                        }
                    }
                    if (outputs.size() == 0 && mGetResultSingle != null) {
                        Object single = mGetResultSingle.invoke(handler, Integer.valueOf(rIdx));
                        JsonObject psJson = positionedStackToJson(single, false);
                        if (psJson != null) {
                            outputs.add(psJson);
                        }
                    }
                    recipeJson.add("outputs", outputs);

                    JsonArray ingredients = BridgeJson.array();
                    Object ingList = mGetIngredients.invoke(handler, Integer.valueOf(rIdx));
                    StringBuilder gridBuilder = new StringBuilder();
                    if (ingList instanceof List) {
                        for (Object ps : (List<?>) ingList) {
                            JsonObject psJson = positionedStackToJson(ps, isCraftingTable);
                            if (psJson != null) {
                                ingredients.add(psJson);
                                if (isCraftingTable && psJson.has("gridSlot")) {
                                    int gSlot = psJson.get("gridSlot").getAsInt();
                                    String itemRef = psJson.get("item").getAsString()
                                            + ":"
                                            + psJson.get("meta").getAsInt();
                                    if (gridBuilder.length() > 0) {
                                        gridBuilder.append(',');
                                    }
                                    gridBuilder.append(gSlot).append('=').append(itemRef);
                                }
                            }
                        }
                    }
                    recipeJson.add("ingredients", ingredients);
                    if (gridBuilder.length() > 0) {
                        recipeJson.addProperty("gridSpec", gridBuilder.toString());
                    }

                    JsonArray others = BridgeJson.array();
                    Object otherList = mGetOthers.invoke(handler, Integer.valueOf(rIdx));
                    if (otherList instanceof List) {
                        for (Object ps : (List<?>) otherList) {
                            JsonObject psJson = positionedStackToJson(ps, false);
                            if (psJson != null) {
                                others.add(psJson);
                            }
                        }
                    }
                    recipeJson.add("others", others);

                    String signature = handlerId + "|" + outputs.toString() + "|" + ingredients.toString();
                    if (dedupe.add(signature)) {
                        out.add(recipeJson);
                    }
                }
            }
        }
    }

    @SideOnly(Side.CLIENT)
    private static JsonObject positionedStackToJson(Object ps, boolean computeGridSlot) {
        if (ps == null) {
            return null;
        }
        try {
            Class<?> cls = ps.getClass();
            ItemStack main = (ItemStack) cls.getField("item").get(ps);
            ItemStack[] alts = (ItemStack[]) cls.getField("items").get(ps);
            if ((main == null || main.getItem() == null) && alts != null && alts.length > 0) {
                main = alts[0];
            }
            if (main == null || main.getItem() == null) {
                return null;
            }
            int relx = cls.getField("relx").getInt(ps);
            int rely = cls.getField("rely").getInt(ps);

            JsonObject json = BridgeJson.object();
            json.addProperty("item", InventoryScanner.itemId(main.getItem()));
            json.addProperty("meta", main.getItemDamage());
            json.addProperty("count", main.stackSize);
            json.addProperty("displayName", safeDisplayName(main));
            json.addProperty("relx", relx);
            json.addProperty("rely", rely);
            if (computeGridSlot) {
                int slot = computeCraftingGridSlot(relx, rely);
                if (slot >= 1 && slot <= 9) {
                    json.addProperty("gridSlot", slot);
                }
            }
            if (alts != null && alts.length > 1) {
                JsonArray altArr = BridgeJson.array();
                int limit = Math.min(4, alts.length);
                for (int i = 0; i < limit; i++) {
                    ItemStack alt = alts[i];
                    if (alt != null && alt.getItem() != null) {
                        JsonObject a = BridgeJson.object();
                        a.addProperty("item", InventoryScanner.itemId(alt.getItem()));
                        a.addProperty("meta", alt.getItemDamage());
                        a.addProperty("displayName", safeDisplayName(alt));
                        altArr.add(a);
                    }
                }
                if (altArr.size() > 1) {
                    json.add("alternatives", altArr);
                }
            }
            return json;
        } catch (Throwable ignored) {
            return null;
        }
    }

    @SideOnly(Side.CLIENT)
    @SuppressWarnings("unchecked")
    private static void queryVanillaRecipes(
            List<ItemStack> targets,
            String mode,
            String handlerFilter,
            int maxRecipes,
            JsonArray out) {
        if ("usage".equals(mode)) {
            return;
        }
        try {
            List<?> recipes = CraftingManager.getInstance().getRecipeList();
            for (int rIdx = 0; rIdx < recipes.size() && out.size() < maxRecipes; rIdx++) {
                Object obj = recipes.get(rIdx);
                if (!(obj instanceof IRecipe)) {
                    continue;
                }
                IRecipe recipe = (IRecipe) obj;
                ItemStack output = recipe.getRecipeOutput();
                if (output == null || output.getItem() == null || !matchesAnyTarget(output, targets)) {
                    continue;
                }
                String hName = recipe instanceof ShapelessRecipes ? "Shapeless Crafting" : "Shaped Crafting";
                if (!handlerFilter.isEmpty() && !hName.toLowerCase(Locale.ROOT).contains(handlerFilter)) {
                    continue;
                }
                JsonObject recipeJson = BridgeJson.object();
                recipeJson.addProperty("handlerName", hName);
                recipeJson.addProperty("handlerId", "minecraft.crafting");
                recipeJson.addProperty("recipeIndex", rIdx);
                recipeJson.addProperty("isCraftingTable", true);

                JsonArray outputs = BridgeJson.array();
                outputs.add(stackSummary(output));
                recipeJson.add("outputs", outputs);

                JsonArray ingredients = BridgeJson.array();
                StringBuilder gridBuilder = new StringBuilder();
                if (recipe instanceof ShapedRecipes) {
                    ShapedRecipes shaped = (ShapedRecipes) recipe;
                    for (int row = 0; row < shaped.recipeHeight; row++) {
                        for (int col = 0; col < shaped.recipeWidth; col++) {
                            int idx = row * shaped.recipeWidth + col;
                            ItemStack ing = idx < shaped.recipeItems.length ? shaped.recipeItems[idx] : null;
                            if (ing != null && ing.getItem() != null) {
                                int slot = row * 3 + col + 1;
                                JsonObject sJson = stackSummary(ing);
                                sJson.addProperty("gridSlot", slot);
                                ingredients.add(sJson);
                                if (gridBuilder.length() > 0) {
                                    gridBuilder.append(',');
                                }
                                gridBuilder.append(slot).append('=').append(sJson.get("item").getAsString())
                                        .append(':').append(sJson.get("meta").getAsInt());
                            }
                        }
                    }
                } else if (recipe instanceof ShapelessRecipes) {
                    ShapelessRecipes shapeless = (ShapelessRecipes) recipe;
                    for (int i = 0; i < shapeless.recipeItems.size(); i++) {
                        Object elem = shapeless.recipeItems.get(i);
                        if (elem instanceof ItemStack && i < 9) {
                            JsonObject sJson = stackSummary((ItemStack) elem);
                            sJson.addProperty("gridSlot", i + 1);
                            ingredients.add(sJson);
                            if (gridBuilder.length() > 0) {
                                gridBuilder.append(',');
                            }
                            gridBuilder.append(i + 1).append('=').append(sJson.get("item").getAsString())
                                    .append(':').append(sJson.get("meta").getAsInt());
                        }
                    }
                }
                recipeJson.add("ingredients", ingredients);
                if (gridBuilder.length() > 0) {
                    recipeJson.addProperty("gridSpec", gridBuilder.toString());
                }
                recipeJson.add("others", BridgeJson.array());
                out.add(recipeJson);
            }

            Map<ItemStack, ItemStack> smelting = FurnaceRecipes.smelting().getSmeltingList();
            if (smelting != null) {
                for (Map.Entry<ItemStack, ItemStack> entry : smelting.entrySet()) {
                    if (out.size() >= maxRecipes) {
                        break;
                    }
                    ItemStack input = entry.getKey();
                    ItemStack result = entry.getValue();
                    if (input == null || result == null || !matchesAnyTarget(result, targets)) {
                        continue;
                    }
                    if (!handlerFilter.isEmpty() && !"smelting".contains(handlerFilter)) {
                        continue;
                    }
                    JsonObject recipeJson = BridgeJson.object();
                    recipeJson.addProperty("handlerName", "Smelting");
                    recipeJson.addProperty("handlerId", "minecraft.smelting");
                    recipeJson.addProperty("recipeIndex", 0);
                    recipeJson.addProperty("isCraftingTable", false);
                    JsonArray outputs = BridgeJson.array();
                    outputs.add(stackSummary(result));
                    JsonArray ingredients = BridgeJson.array();
                    ingredients.add(stackSummary(input));
                    recipeJson.add("outputs", outputs);
                    recipeJson.add("ingredients", ingredients);
                    recipeJson.add("others", BridgeJson.array());
                    out.add(recipeJson);
                }
            }
        } catch (Throwable ignored) {
            // ignore missing vanilla managers in odd test contexts
        }
    }

    @SideOnly(Side.CLIENT)
    private static boolean matchesAnyTarget(ItemStack candidate, List<ItemStack> targets) {
        String id = InventoryScanner.itemId(candidate.getItem());
        int meta = candidate.getItemDamage();
        for (int index = 0; index < targets.size(); index++) {
            ItemStack target = targets.get(index);
            if (id.equals(InventoryScanner.itemId(target.getItem()))
                    && (meta == target.getItemDamage() || meta == 32767)) {
                return true;
            }
        }
        return false;
    }

    @SideOnly(Side.CLIENT)
    private static JsonObject stackSummary(ItemStack stack) {
        JsonObject json = BridgeJson.object();
        json.addProperty("item", InventoryScanner.itemId(stack.getItem()));
        json.addProperty("meta", stack.getItemDamage());
        json.addProperty("count", stack.stackSize);
        json.addProperty("displayName", safeDisplayName(stack));
        return json;
    }

    private static boolean isCraftingHandler(String handlerId, String recipeName) {
        String combined = ((handlerId == null ? "" : handlerId) + " "
                + (recipeName == null ? "" : recipeName)).toLowerCase(Locale.ROOT);
        return combined.contains("crafting") && !combined.contains("extreme");
    }

    private static String safeDisplayName(ItemStack stack) {
        try {
            String name = stack.getDisplayName();
            if (name != null && !name.trim().isEmpty()) {
                return name;
            }
        } catch (Throwable ignored) {
            // ignore
        }
        try {
            return stack.getUnlocalizedName();
        } catch (Throwable ignored) {
            return "unknown";
        }
    }

    private static Method safeMethod(Class<?> cls, String name, Class<?>... params) {
        try {
            return cls.getMethod(name, params);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static String safeString(Method method, Object target) {
        try {
            Object val = method.invoke(target);
            return val == null ? "" : String.valueOf(val);
        } catch (Throwable ignored) {
            return "";
        }
    }

    private static int clamp(int value, int min, int max) {
        return Math.max(min, Math.min(value, max));
    }
}
