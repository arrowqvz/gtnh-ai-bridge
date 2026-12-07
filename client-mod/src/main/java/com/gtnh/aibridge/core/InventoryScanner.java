package com.gtnh.aibridge.core;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiScreen;
import net.minecraft.client.gui.inventory.GuiContainer;
import net.minecraft.entity.player.EntityPlayer;
import net.minecraft.inventory.Container;
import net.minecraft.inventory.Slot;
import net.minecraft.item.Item;
import net.minecraft.item.ItemFood;
import net.minecraft.item.ItemStack;
import net.minecraft.nbt.NBTBase;
import net.minecraft.nbt.NBTTagCompound;
import net.minecraft.nbt.NBTTagString;

/**
 * Scans the player inventory, the item currently held by the mouse cursor and the slots of the open
 * {@link GuiContainer}.
 *
 * <p>
 * Item metadata is emitted as defined by {@code protocol/schema.json} ({@code definitions.ItemInfo}) and understands
 * GregTech 5 / GTNH tool durability, which is <strong>not</strong> stored in the vanilla damage value but in the
 * {@code GT.ToolStats} NBT compound ({@code Damage} / {@code MaxDamage} / {@code PrimaryMaterial}). Because GregTech is
 * not a compile time dependency of this mod the tags are read generically from {@link NBTTagCompound}.
 * </p>
 */
@SideOnly(Side.CLIENT)
public final class InventoryScanner {

    /** GregTech 5 tool statistics compound written onto tool {@link ItemStack}s. */
    public static final String GT_TOOL_STATS = "GT.ToolStats";
    /** Alternate GregTech statistics compound name used by a few GT5 addons. */
    public static final String GT_ITEM_STATS = "GT.ItemStats";

    private static final String KEY_DAMAGE = "Damage";
    private static final String KEY_MAX_DAMAGE = "MaxDamage";
    private static final String KEY_MATERIAL = "PrimaryMaterial";
    private static final String KEY_MATERIAL_FALLBACK = "Material";

    /** NBT type id of a compound tag. */
    private static final byte NBT_COMPOUND = 10;

    /**
     * @param player the client player
     * @return the {@code inventory} object of the state snapshot ({@code cursorItem} + {@code slots})
     */
    public JsonObject scanInventory(EntityPlayer player) {
        JsonObject inventory = BridgeJson.object();
        if (player == null || player.inventory == null) {
            inventory.add("cursorItem", com.google.gson.JsonNull.INSTANCE);
            inventory.add("slots", BridgeJson.array());
            return inventory;
        }

        JsonObject cursor = itemToJson(player.inventory.getItemStack(), null);
        if (cursor == null) {
            inventory.add("cursorItem", com.google.gson.JsonNull.INSTANCE);
        } else {
            inventory.add("cursorItem", cursor);
        }

        JsonArray slots = BridgeJson.array();
        ItemStack[] main = player.inventory.mainInventory;
        if (main != null) {
            for (int index = 0; index < main.length; index++) {
                JsonObject item = itemToJson(main[index], Integer.valueOf(index));
                if (item != null) {
                    slots.add(item);
                }
            }
        }
        inventory.add("slots", slots);

        // 1.3.0: explicitly expose held item, armor, and GTNH Backhand offhand item when present
        JsonObject held = itemToJson(player.getCurrentEquippedItem(), Integer.valueOf(player.inventory.currentItem));
        inventory.add("heldItem", held == null ? com.google.gson.JsonNull.INSTANCE : held);

        JsonObject offhand = itemToJson(resolveOffhandStack(player), null);
        inventory.add("offhandItem", offhand == null ? com.google.gson.JsonNull.INSTANCE : offhand);

        JsonArray armor = BridgeJson.array();
        ItemStack[] armorSlots = player.inventory.armorInventory;
        if (armorSlots != null) {
            for (int index = 0; index < armorSlots.length; index++) {
                JsonObject piece = itemToJson(armorSlots[index], Integer.valueOf(index));
                armor.add(piece == null ? com.google.gson.JsonNull.INSTANCE : piece);
            }
        }
        inventory.add("armor", armor);
        return inventory;
    }

    /**
     * @param mc the Minecraft client
     * @return the {@code openGui} object of the state snapshot
     */
    public JsonObject scanOpenGui(Minecraft mc) {
        JsonObject openGui = BridgeJson.object();
        GuiScreen screen = mc == null ? null : mc.currentScreen;
        if (!(screen instanceof GuiContainer)) {
            openGui.addProperty("isOpen", false);
            openGui.add("windowId", com.google.gson.JsonNull.INSTANCE);
            openGui.add("guiClass", com.google.gson.JsonNull.INSTANCE);
            if (screen == null) {
                openGui.add("screenClass", com.google.gson.JsonNull.INSTANCE);
            } else {
                String screenCls = screen.getClass().getName();
                openGui.addProperty("screenClass", screenCls);
                JsonObject screenMeta = BridgeJson.object();
                screenMeta.addProperty("stationKind", ItemNbtInspector.classifyGuiStation(screenCls));
                JsonObject ocInfo = OcGuiInspector.inspect(screen);
                if (ocInfo != null) {
                    screenMeta.add("oc", ocInfo);
                    openGui.addProperty("isOpen", true);
                    openGui.addProperty("guiClass", screenCls);
                }
                JsonObject ae2Info = Ae2GuiInspector.inspect(screen);
                if (ae2Info != null) {
                    screenMeta.add("ae2", ae2Info);
                    openGui.addProperty("isOpen", true);
                    openGui.addProperty("guiClass", screenCls);
                }
                openGui.add("guiMeta", screenMeta);
            }
            openGui.add("containerSlots", BridgeJson.array());
            return openGui;
        }

        GuiContainer gui = (GuiContainer) screen;
        Container container = gui.inventorySlots;
        openGui.addProperty("isOpen", true);
        if (container == null) {
            openGui.add("windowId", com.google.gson.JsonNull.INSTANCE);
        } else {
            openGui.addProperty("windowId", Integer.valueOf(container.windowId));
        }
        openGui.addProperty("guiClass", screen.getClass().getName());
        openGui.addProperty("screenClass", screen.getClass().getName());

        JsonObject guiMeta = BridgeJson.object();
        String stationKind = ItemNbtInspector.classifyGuiStation(screen.getClass().getName());
        boolean isTinkersGui = stationKind.startsWith("tinkers_");
        guiMeta.addProperty("stationKind", stationKind);
        guiMeta.addProperty("isTinkersGui", isTinkersGui);

        EntityPlayer player = mc.thePlayer;
        int containerSlotCount = 0;
        int playerSlotCount = 0;
        int phantomSlotCount = 0;
        JsonArray containerSlots = BridgeJson.array();
        if (container != null && container.inventorySlots != null) {
            for (Object element : container.inventorySlots) {
                if (!(element instanceof Slot)) {
                    continue;
                }
                Slot slot = (Slot) element;
                boolean isPlayerSlot = player != null
                        && player.inventory != null
                        && SlotOwnershipInspector.isPlayerInventorySlot(slot, player.inventory);
                boolean isPhantom = SlotOwnershipInspector.isPhantomSlot(slot);
                String slotGroup = SlotOwnershipInspector.slotGroupName(slot);
                if (isPhantom) {
                    phantomSlotCount++;
                }
                if (isPlayerSlot) {
                    playerSlotCount++;
                } else {
                    containerSlotCount++;
                }
                JsonObject entry = BridgeJson.object();
                entry.addProperty("slotNumber", slot.slotNumber);
                entry.addProperty("slotIndex", slot.getSlotIndex());
                entry.addProperty("isPlayerInventory", isPlayerSlot);
                entry.addProperty("isPhantom", isPhantom);
                if (slotGroup != null) {
                    entry.addProperty("slotGroup", slotGroup);
                }
                JsonObject item = itemToJson(slot.getStack(), Integer.valueOf(slot.slotNumber));
                if (item == null) {
                    entry.add("item", com.google.gson.JsonNull.INSTANCE);
                } else {
                    entry.add("item", item);
                }
                containerSlots.add(entry);
            }
        }
        guiMeta.addProperty("containerSlotCount", containerSlotCount);
        guiMeta.addProperty("playerSlotCount", playerSlotCount);
        guiMeta.addProperty("phantomSlotCount", phantomSlotCount);
        if (isTinkersGui) {
            probeTinkersGuiFields(gui, guiMeta);
        }
        JsonObject ae2Info = Ae2GuiInspector.inspect(screen);
        if (ae2Info != null) {
            guiMeta.add("ae2", ae2Info);
        }
        JsonObject ocInfo = OcGuiInspector.inspect(screen);
        if (ocInfo != null) {
            guiMeta.add("oc", ocInfo);
        }
        openGui.add("guiMeta", guiMeta);
        openGui.add("containerSlots", containerSlots);
        return openGui;
    }

    /**
     * Converts an {@link ItemStack} into a schema compliant {@code ItemInfo} object.
     *
     * @param stack the stack, may be {@code null}
     * @param slot slot index, {@code null} when the stack has no slot (e.g. the cursor item)
     * @return the JSON object or {@code null} when the stack is empty
     */
    public static JsonObject itemToJson(ItemStack stack, Integer slot) {
        if (stack == null || stack.getItem() == null) {
            return null;
        }

        JsonObject item = BridgeJson.object();
        if (slot != null) {
            item.addProperty("slot", slot.intValue());
        }
        String registryId = itemId(stack.getItem());
        item.addProperty("item", registryId);
        item.addProperty("meta", stack.getItemDamage());
        item.addProperty("count", stack.stackSize);
        item.addProperty("displayName", displayName(stack));

        Long damage = null;
        Long maxDamage = null;
        String material = null;
        Integer tinkersHarvest = null;

        NBTTagCompound tag = stack.hasTagCompound() ? stack.getTagCompound() : null;
        if (tag != null) {
            NBTTagCompound stats = toolStats(tag);
            if (stats != null) {
                damage = readLong(stats, KEY_DAMAGE);
                maxDamage = readLong(stats, KEY_MAX_DAMAGE);
                material = readString(stats, KEY_MATERIAL);
                if (material == null) {
                    material = readString(stats, KEY_MATERIAL_FALLBACK);
                }
            }
            ItemNbtInspector.TinkersDurability tic = ItemNbtInspector.inspectTinkersTool(tag, item);
            if (tic != null) {
                if (damage == null) {
                    damage = tic.damage;
                }
                if (maxDamage == null) {
                    maxDamage = tic.maxDamage;
                }
                if (item.has("tinkersHarvestLevel") && !item.get("tinkersHarvestLevel").isJsonNull()) {
                    tinkersHarvest = Integer.valueOf(item.get("tinkersHarvestLevel").getAsInt());
                }
            }
            if (damage == null) {
                damage = readLong(tag, KEY_DAMAGE);
            }
            if (maxDamage == null) {
                maxDamage = readLong(tag, KEY_MAX_DAMAGE);
            }
        }

        if (damage == null && stack.isItemStackDamageable()) {
            damage = Long.valueOf(stack.getItemDamage());
        }
        if (maxDamage == null && stack.isItemStackDamageable() && stack.getMaxDamage() > 0) {
            maxDamage = Long.valueOf(stack.getMaxDamage());
        }

        if (damage == null) {
            item.add("damage", com.google.gson.JsonNull.INSTANCE);
        } else {
            item.addProperty("damage", damage);
        }
        if (maxDamage == null) {
            item.add("maxDamage", com.google.gson.JsonNull.INSTANCE);
        } else {
            item.addProperty("maxDamage", maxDamage);
        }
        if (material == null) {
            item.add("toolMaterial", com.google.gson.JsonNull.INSTANCE);
        } else {
            item.addProperty("toolMaterial", material);
        }
        item.addProperty("hasNbt", stack.hasTagCompound());
        addEnergyAndTravelMetadata(item, stack, registryId, tag);
        addForgeToolClasses(item, stack);
        if (tinkersHarvest != null) {
            ItemNbtInspector.inferTinkersToolClasses(
                    registryId,
                    tinkersHarvest.intValue(),
                    item.getAsJsonArray("toolClasses"),
                    item.getAsJsonObject("harvestLevels"));
        }
        // 1.1.0 + 1.3.1: food metadata & Spice of Life lunchbag / lunchbox support
        Item itemType = stack.getItem();
        boolean isFoodContainer = ItemNbtInspector.isFoodContainerId(registryId);
        item.addProperty("isFoodContainer", isFoodContainer);
        if (isFoodContainer) {
            JsonArray contents = inspectFoodContainer(tag);
            item.add("lunchbagContents", contents);
            boolean hasFoodInside = contents.size() > 0;
            item.addProperty("isFood", hasFoodInside);
            Long bestHeal = bestContainedFoodHeal(contents);
            if (hasFoodInside && bestHeal != null) {
                item.addProperty("foodHeal", bestHeal);
            } else {
                item.add("foodHeal", com.google.gson.JsonNull.INSTANCE);
            }
        } else {
            boolean food = itemType instanceof ItemFood;
            item.addProperty("isFood", food);
            if (food) {
                Long foodHeal = foodHeal((ItemFood) itemType, stack);
                if (foodHeal == null) {
                    item.add("foodHeal", com.google.gson.JsonNull.INSTANCE);
                } else {
                    item.addProperty("foodHeal", foodHeal);
                }
            } else {
                item.add("foodHeal", com.google.gson.JsonNull.INSTANCE);
            }
        }
        return item;
    }

    /**
     * @param food the food item
     * @param stack the stack, used by GTNH food subclasses that vary the heal amount per metadata / NBT
     * @return the hunger points restored, or {@code null} when the item refuses to answer
     */
    private static void addEnergyAndTravelMetadata(
            JsonObject item,
            ItemStack stack,
            String registryId,
            NBTTagCompound tag) {
        Item itemType = stack.getItem();
        if (itemType != null) {
            try {
                java.lang.reflect.Method getStored = itemType.getClass().getMethod("getEnergyStored", ItemStack.class);
                Object stored = getStored.invoke(itemType, stack);
                if (stored instanceof Number) {
                    item.addProperty("energyStored", ((Number) stored).longValue());
                }
            } catch (Throwable ignored) {
                // not a CoFH IEnergyContainerItem
            }
            try {
                java.lang.reflect.Method getMax = itemType.getClass().getMethod("getMaxEnergyStored", ItemStack.class);
                Object max = getMax.invoke(itemType, stack);
                if (max instanceof Number) {
                    item.addProperty("maxEnergyStored", ((Number) max).longValue());
                }
            } catch (Throwable ignored) {
                // not a CoFH IEnergyContainerItem
            }
        }
        ItemNbtInspector.inspectEnergyNbt(tag, registryId, item);
    }

    private static void addForgeToolClasses(JsonObject item, ItemStack stack) {
        JsonArray classes = BridgeJson.array();
        JsonObject levels = BridgeJson.object();
        try {
            Item itemType = stack.getItem();
            java.util.Set<String> toolClasses = itemType.getToolClasses(stack);
            if (toolClasses != null && !toolClasses.isEmpty()) {
                for (String cls : toolClasses) {
                    if (cls == null || cls.trim().isEmpty()) {
                        continue;
                    }
                    classes.add(BridgeJson.primitive(cls));
                    try {
                        int level = itemType.getHarvestLevel(stack, cls);
                        levels.addProperty(cls, level);
                    } catch (Throwable ignored) {
                        // ignore per-class failure
                    }
                }
            }
        } catch (Throwable ignored) {
            // mod tools can throw on synthetic stacks
        }
        item.add("toolClasses", classes);
        item.add("harvestLevels", levels);
    }

    private static ItemStack resolveOffhandStack(EntityPlayer player) {
        if (player == null) {
            return null;
        }
        try {
            Class<?> backhand = Class.forName(
                    "xonin.backhand.api.core.BackhandUtils",
                    false,
                    InventoryScanner.class.getClassLoader());
            java.lang.reflect.Method getter = backhand.getMethod("getOffhandItem", EntityPlayer.class);
            Object result = getter.invoke(null, player);
            if (result instanceof ItemStack) {
                return (ItemStack) result;
            }
        } catch (Throwable ignored) {
            // Backhand not installed or API changed
        }
        return null;
    }

    private static Long foodHeal(ItemFood food, ItemStack stack) {
        try {
            return Long.valueOf((long) food.func_150905_g(stack));
        } catch (Throwable throwable) {
            // a broken GTNH food subclass must never break the inventory scan
            return null;
        }
    }

    private static JsonArray inspectFoodContainer(NBTTagCompound tag) {
        return ItemNbtInspector.inspectFoodContainerNbt(tag, new ItemNbtInspector.FoodEntryResolver() {

            @Override
            public JsonObject resolve(NBTTagCompound entryTag) {
                try {
                    ItemStack sub = ItemStack.loadItemStackFromNBT(entryTag);
                    if (sub == null || sub.getItem() == null) {
                        return null;
                    }
                    JsonObject summary = BridgeJson.object();
                    summary.addProperty("item", itemId(sub.getItem()));
                    summary.addProperty("meta", sub.getItemDamage());
                    summary.addProperty("count", sub.stackSize);
                    summary.addProperty("displayName", displayName(sub));
                    boolean isFood = sub.getItem() instanceof ItemFood;
                    summary.addProperty("isFood", isFood);
                    if (isFood) {
                        Long heal = foodHeal((ItemFood) sub.getItem(), sub);
                        if (heal != null) {
                            summary.addProperty("foodHeal", heal);
                        }
                    }
                    return summary;
                } catch (Throwable ignored) {
                    return null;
                }
            }
        });
    }

    private static Long bestContainedFoodHeal(JsonArray contents) {
        Long best = null;
        if (contents == null) {
            return null;
        }
        for (int index = 0; index < contents.size(); index++) {
            com.google.gson.JsonElement elem = contents.get(index);
            if (!elem.isJsonObject()) {
                continue;
            }
            JsonObject obj = elem.getAsJsonObject();
            if (obj.has("foodHeal") && !obj.get("foodHeal").isJsonNull()) {
                long heal = obj.get("foodHeal").getAsLong();
                if (best == null || heal > best.longValue()) {
                    best = Long.valueOf(heal);
                }
            }
        }
        return best;
    }

    private static void probeTinkersGuiFields(GuiContainer gui, JsonObject guiMeta) {
        if (gui == null || guiMeta == null) {
            return;
        }
        String[] fieldNames = new String[] { "selectedButton", "activeSlot", "toolName", "guiType", "title" };
        for (String fieldName : fieldNames) {
            try {
                java.lang.reflect.Field field = gui.getClass().getDeclaredField(fieldName);
                field.setAccessible(true);
                Object val = field.get(gui);
                if (val instanceof Number) {
                    guiMeta.addProperty(fieldName, (Number) val);
                } else if (val instanceof String && !((String) val).isEmpty()) {
                    guiMeta.addProperty(fieldName, (String) val);
                }
            } catch (Throwable ignored) {
                // ignore absent / unaligned fields across Tinkers versions
            }
        }
    }

    /**
     * @param item item to resolve
     * @return the {@code modid:name} registry id of the item
     */
    public static String itemId(Item item) {
        if (item == null) {
            return "minecraft:air";
        }
        try {
            cpw.mods.fml.common.registry.GameRegistry.UniqueIdentifier identifier =
                    cpw.mods.fml.common.registry.GameRegistry.findUniqueIdentifierFor(item);
            if (identifier != null) {
                return identifier.toString();
            }
        } catch (Throwable ignored) {
            // fall through to the raw registry name
        }
        try {
            Object name = Item.itemRegistry.getNameForObject(item);
            if (name != null) {
                return String.valueOf(name);
            }
        } catch (Throwable ignored) {
            // fall through to the unlocalised name
        }
        String unlocalised = item.getUnlocalizedName();
        return unlocalised == null ? "unknown:unknown" : unlocalised;
    }

    private static String displayName(ItemStack stack) {
        try {
            String name = stack.getDisplayName();
            if (name != null && !name.isEmpty()) {
                return name;
            }
        } catch (Throwable ignored) {
            // GregTech and a few addons can throw while resolving odd NBT driven names
        }
        try {
            String unlocalised = stack.getItem().getUnlocalizedName(stack);
            if (unlocalised != null) {
                return unlocalised;
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return "unknown";
    }

    private static NBTTagCompound toolStats(NBTTagCompound tag) {
        NBTTagCompound stats = compoundOrNull(tag, GT_TOOL_STATS);
        if (stats != null) {
            return stats;
        }
        return compoundOrNull(tag, GT_ITEM_STATS);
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
            // not a numeric tag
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
            if (base instanceof NBTBase.NBTPrimitive) {
                return String.valueOf(((NBTBase.NBTPrimitive) base).func_150291_c());
            }
        } catch (Throwable ignored) {
            // not a string tag
        }
        return null;
    }
}
