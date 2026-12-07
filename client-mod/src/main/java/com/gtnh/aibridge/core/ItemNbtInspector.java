package com.gtnh.aibridge.core;

import java.util.Locale;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import net.minecraft.nbt.NBTBase;
import net.minecraft.nbt.NBTTagCompound;
import net.minecraft.nbt.NBTTagList;
import net.minecraft.nbt.NBTTagString;

/**
 * Pure NBT &amp; GUI-classification helpers for modded GTNH items (Tinkers' Construct {@code InfiTool},
 * Spice of Life {@code lunchbag} / {@code lunchbox}) that can be unit-tested without starting Minecraft.
 */
public final class ItemNbtInspector {

    /** NBT compound tag type id. */
    public static final int NBT_COMPOUND = 10;
    /** Tinkers' Construct tool statistics compound. */
    public static final String TINKERS_INFI_TOOL = "InfiTool";

    private ItemNbtInspector() {
    }

    /** Optional hook allowing in-game callers to decode nested {@code NBTTagCompound} item stacks via MC registries. */
    public interface FoodEntryResolver {
        /**
         * @param entryTag raw item stack compound from a food container list
         * @return decoded item summary JSON, or {@code null} to use generic NBT fallback
         */
        JsonObject resolve(NBTTagCompound entryTag);
    }

    /** Durability pair extracted from {@code InfiTool} NBT. */
    public static final class TinkersDurability {
        public final Long damage;
        public final Long maxDamage;

        public TinkersDurability(Long damage, Long maxDamage) {
            this.damage = damage;
            this.maxDamage = maxDamage;
        }
    }

    /**
     * Reads Tinkers' Construct {@code InfiTool} NBT metadata into {@code target}.
     *
     * @param tag item stack root tag (may be {@code null})
     * @param target {@code ItemInfo} JSON object to enrich
     * @return extracted durability pair when {@code InfiTool} is present, otherwise {@code null}
     */
    public static TinkersDurability inspectTinkersTool(NBTTagCompound tag, JsonObject target) {
        if (tag == null || target == null) {
            return null;
        }
        NBTTagCompound infi = compoundOrNull(tag, TINKERS_INFI_TOOL);
        if (infi == null) {
            return null;
        }

        Long harvestLevel = readLong(infi, "HarvestLevel");
        if (harvestLevel != null) {
            target.addProperty("tinkersHarvestLevel", harvestLevel);
        }
        Long toolLevel = readLong(infi, "ToolLevel");
        if (toolLevel != null) {
            target.addProperty("tinkersToolLevel", toolLevel);
        }
        Long toolXp = readLong(infi, "ToolXP");
        if (toolXp != null) {
            target.addProperty("tinkersToolXp", toolXp);
        }
        Long modifiers = readLong(infi, "Modifiers");
        if (modifiers != null) {
            target.addProperty("tinkersModifiers", modifiers);
        }
        Long brokenVal = readLong(infi, "Broken");
        boolean broken = brokenVal != null && brokenVal.longValue() != 0L;
        target.addProperty("tinkersBroken", broken);

        Long damage = readLong(infi, "Damage");
        Long totalDurability = readLong(infi, "TotalDurability");
        if (totalDurability == null) {
            totalDurability = readLong(infi, "BaseDurability");
        }
        return new TinkersDurability(damage, totalDurability);
    }

    /**
     * Populates Forge-style {@code toolClasses} and {@code harvestLevels} from a Tinkers tool id when empty.
     *
     * @param itemId registry id of the item
     * @param harvestLevel {@code InfiTool.HarvestLevel}
     * @param toolClasses target {@code toolClasses} JSON array
     * @param harvestLevels target {@code harvestLevels} JSON object
     */
    public static void inferTinkersToolClasses(
            String itemId,
            int harvestLevel,
            JsonArray toolClasses,
            JsonObject harvestLevels) {
        if (itemId == null || toolClasses == null || harvestLevels == null) {
            return;
        }
        String low = itemId.toLowerCase(Locale.ROOT);
        if (low.contains("mattock")) {
            addToolClassIfMissing("axe", harvestLevel, toolClasses, harvestLevels);
            addToolClassIfMissing("shovel", harvestLevel, toolClasses, harvestLevels);
            return;
        }
        if (low.contains("pickaxe") || low.contains("hammer")) {
            addToolClassIfMissing("pickaxe", harvestLevel, toolClasses, harvestLevels);
        }
        if (low.contains("hatchet") || low.contains("lumberaxe") || low.contains("battleaxe")) {
            addToolClassIfMissing("axe", harvestLevel, toolClasses, harvestLevels);
        }
        if (low.contains("shovel") || low.contains("excavator")) {
            addToolClassIfMissing("shovel", harvestLevel, toolClasses, harvestLevels);
        }
    }

    private static void addToolClassIfMissing(
            String cls,
            int level,
            JsonArray toolClasses,
            JsonObject harvestLevels) {
        if (!harvestLevels.has(cls)) {
            toolClasses.add(BridgeJson.primitive(cls));
            harvestLevels.addProperty(cls, level);
        }
    }

    /**
     * @param itemId registry id (e.g. {@code SpiceOfLife:lunchbag})
     * @return {@code true} when the id refers to a Spice of Life lunch bag or lunch box
     */
    public static boolean isFoodContainerId(String itemId) {
        if (itemId == null) {
            return false;
        }
        String low = itemId.toLowerCase(Locale.ROOT);
        return (low.contains("spiceoflife")
                        && (low.contains("lunchbag") || low.contains("lunchbox") || low.contains("foodcontainer")))
                || low.endsWith(":lunchbag")
                || low.endsWith(":lunchbox");
    }

    /**
     * Extracts contained food stack summaries from a Spice of Life {@code lunchbag} / {@code lunchbox} tag.
     *
     * @param tag item stack NBT compound (may be {@code null})
     * @param resolver optional in-game stack resolver (may be {@code null} in headless tests)
     * @return array of non-empty food entries
     */
    public static JsonArray inspectFoodContainerNbt(NBTTagCompound tag, FoodEntryResolver resolver) {
        JsonArray contents = BridgeJson.array();
        if (tag == null) {
            return contents;
        }
        NBTTagList list = tagListOrNull(tag, "Inventory");
        if (list == null || list.tagCount() == 0) {
            NBTTagList fallback = tagListOrNull(tag, "Items");
            if (fallback != null && fallback.tagCount() > 0) {
                list = fallback;
            }
        }
        if (list == null) {
            return contents;
        }
        for (int index = 0; index < list.tagCount(); index++) {
            NBTTagCompound entryTag = list.getCompoundTagAt(index);
            if (entryTag == null || entryTag.hasNoTags()) {
                continue;
            }
            Long countVal = readLong(entryTag, "Count");
            if (countVal != null && countVal.longValue() <= 0L) {
                continue;
            }
            JsonObject resolved = resolver != null ? resolver.resolve(entryTag) : null;
            if (resolved != null) {
                contents.add(resolved);
                continue;
            }
            JsonObject summary = BridgeJson.object();
            String idText = readString(entryTag, "ItemId");
            if (idText == null) {
                idText = readString(entryTag, "id");
            }
            if (idText == null) {
                Long numId = readLong(entryTag, "id");
                idText = numId != null ? "item#" + numId.longValue() : "unknown:food";
            }
            Long metaVal = readLong(entryTag, "Damage");
            long count = countVal != null ? countVal.longValue() : 1L;
            String display = null;
            NBTTagCompound nestedTag = compoundOrNull(entryTag, "tag");
            if (nestedTag != null) {
                NBTTagCompound displayTag = compoundOrNull(nestedTag, "display");
                if (displayTag != null) {
                    display = readString(displayTag, "Name");
                }
            }
            if (display == null) {
                display = readString(entryTag, "displayName");
            }
            if (display == null) {
                display = idText;
            }
            summary.addProperty("item", idText);
            summary.addProperty("meta", metaVal != null ? metaVal.intValue() : 0);
            summary.addProperty("count", count);
            summary.addProperty("displayName", display);
            Long foodHeal = readLong(entryTag, "foodHeal");
            if (foodHeal != null) {
                summary.addProperty("foodHeal", foodHeal);
            }
            summary.addProperty("isFood", true);
            contents.add(summary);
        }
        return contents;
    }

    /**
     * @param itemId registry id
     * @return {@code true} when the item is EnderIO's Staff of Traveling
     */
    public static boolean isTravelStaffId(String itemId) {
        if (itemId == null) {
            return false;
        }
        String low = itemId.toLowerCase(Locale.ROOT);
        return low.equals("enderio:itemtravelstaff") || low.contains("travelstaff");
    }

    /**
     * Extracts RF/EU energy stored in common GTNH item NBT tags ({@code Energy}, {@code GT.ItemCharge},
     * {@code charge}) and flags {@code isTravelStaff}.
     *
     * @param tag item stack NBT compound (may be {@code null})
     * @param itemId registry id
     * @param target {@code ItemInfo} JSON object to enrich
     */
    public static void inspectEnergyNbt(NBTTagCompound tag, String itemId, JsonObject target) {
        if (target == null) {
            return;
        }
        boolean travelStaff = isTravelStaffId(itemId);
        if (travelStaff) {
            target.addProperty("isTravelStaff", true);
        }
        if (tag == null) {
            return;
        }
        Long energy = readLong(tag, "Energy");
        if (energy == null) {
            energy = readLong(tag, "GT.ItemCharge");
        }
        if (energy == null) {
            energy = readLong(tag, "charge");
        }
        if (energy != null && !target.has("energyStored")) {
            target.addProperty("energyStored", energy.longValue());
        }
        Long maxEnergy = readLong(tag, "MaxEnergy");
        if (maxEnergy == null) {
            maxEnergy = readLong(tag, "GT.ItemMaxCharge");
        }
        if (maxEnergy != null && !target.has("maxEnergyStored")) {
            target.addProperty("maxEnergyStored", maxEnergy.longValue());
        }
    }

    /**
     * Classifies a {@code GuiContainer} or {@code GuiScreen} class name into a canonical station kind.
     *
     * @param guiClassName fully qualified Java class name of the open screen
     * @return station kind identifier
     */
    public static String classifyGuiStation(String guiClassName) {
        if (guiClassName == null || guiClassName.trim().isEmpty()) {
            return "none";
        }
        String low = guiClassName.toLowerCase(Locale.ROOT);
        if (low.contains("li.cil.oc.client.gui.screen")) {
            return "oc_screen";
        }
        if (low.contains("li.cil.oc.client.gui.case")) {
            return "oc_case";
        }
        if (low.startsWith("li.cil.oc.client.gui.")) {
            return "oc_computer";
        }
        if (low.contains("guicraftconfirm")) {
            return "ae2_craft_confirm";
        }
        if (low.contains("guicraftingstatus") || low.contains("guicraftingcpu")) {
            return "ae2_crafting_status";
        }
        if (low.contains("guipatternterm") || low.contains("patternterm")) {
            return "ae2_pattern_terminal";
        }
        if (low.contains("guicraftingterm") || low.contains("craftingterm")) {
            return "ae2_crafting_terminal";
        }
        if (low.contains("guiinterface") && (low.contains("appeng.") || low.contains("ae2"))) {
            return "ae2_interface";
        }
        if (low.contains("guimemonitorable") || low.contains("guifluidterminal")
                || (low.contains("appeng.") && low.contains("term"))) {
            return "ae2_terminal";
        }
        if (low.contains("partcrafter")) {
            return "tinkers_part_builder";
        }
        if (low.contains("toolforge")) {
            return "tinkers_tool_forge";
        }
        if (low.contains("toolstation")) {
            return "tinkers_tool_station";
        }
        if (low.contains("stenciltable")) {
            return "tinkers_stencil_table";
        }
        if (low.contains("patternchest")) {
            return "tinkers_pattern_chest";
        }
        if (low.contains("crafting") || low.contains("workbench")) {
            return "crafting_table";
        }
        if (low.contains("furnace")) {
            return "furnace";
        }
        if (low.contains("chest") || low.contains("ironchest") || low.contains("barrel") || low.contains("drawer")) {
            return "chest";
        }
        if (low.contains("inventory")) {
            return "inventory";
        }
        if (low.contains("modular")) {
            return "gt_modular_ui";
        }
        return "other";
    }

    private static NBTTagList tagListOrNull(NBTTagCompound tag, String key) {
        if (tag == null || !tag.hasKey(key)) {
            return null;
        }
        try {
            if (tag.func_150299_b(key) != 9) {
                return null;
            }
            return tag.getTagList(key, NBT_COMPOUND);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static NBTTagCompound compoundOrNull(NBTTagCompound tag, String key) {
        if (tag == null || !tag.hasKey(key) || tag.func_150299_b(key) != NBT_COMPOUND) {
            return null;
        }
        try {
            return tag.getCompoundTag(key);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static Long readLong(NBTTagCompound tag, String key) {
        if (tag == null || !tag.hasKey(key)) {
            return null;
        }
        try {
            NBTBase base = tag.getTag(key);
            if (base instanceof NBTBase.NBTPrimitive) {
                return Long.valueOf(((NBTBase.NBTPrimitive) base).func_150291_c());
            }
        } catch (Throwable ignored) {
            // ignore non-primitive tags
        }
        return null;
    }

    private static String readString(NBTTagCompound tag, String key) {
        if (tag == null || !tag.hasKey(key)) {
            return null;
        }
        try {
            NBTBase base = tag.getTag(key);
            if (base instanceof NBTTagString) {
                String value = ((NBTTagString) base).func_150285_a_();
                return value == null || value.isEmpty() ? null : value;
            }
        } catch (Throwable ignored) {
            // ignore non-string tags
        }
        return null;
    }
}
