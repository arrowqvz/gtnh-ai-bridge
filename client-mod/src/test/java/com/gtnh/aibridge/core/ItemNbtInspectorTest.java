package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import net.minecraft.nbt.NBTTagCompound;
import net.minecraft.nbt.NBTTagList;

/**
 * Unit tests for {@link ItemNbtInspector}: Tinkers' Construct {@code InfiTool} NBT, Spice of Life
 * {@code lunchbag}/{@code lunchbox} container extraction, and GUI station classification.
 */
public class ItemNbtInspectorTest {

    @Test
    public void extractsTinkersInfiToolMetadataAndDurability() {
        NBTTagCompound infi = new NBTTagCompound();
        infi.setInteger("HarvestLevel", 3);
        infi.setInteger("ToolLevel", 2);
        infi.setLong("ToolXP", 145L);
        infi.setInteger("Modifiers", 3);
        infi.setByte("Broken", (byte) 1);
        infi.setInteger("Damage", 40);
        infi.setInteger("TotalDurability", 500);

        NBTTagCompound root = new NBTTagCompound();
        root.setTag("InfiTool", infi);

        JsonObject target = BridgeJson.object();
        ItemNbtInspector.TinkersDurability durability = ItemNbtInspector.inspectTinkersTool(root, target);
        assertNotNull(durability);
        assertEquals(Long.valueOf(40L), durability.damage);
        assertEquals(Long.valueOf(500L), durability.maxDamage);
        assertEquals(3, target.get("tinkersHarvestLevel").getAsInt());
        assertEquals(2, target.get("tinkersToolLevel").getAsInt());
        assertEquals(145L, target.get("tinkersToolXp").getAsLong());
        assertEquals(3, target.get("tinkersModifiers").getAsInt());
        assertTrue(target.get("tinkersBroken").getAsBoolean());

        JsonArray classes = BridgeJson.array();
        JsonObject levels = BridgeJson.object();
        ItemNbtInspector.inferTinkersToolClasses("TConstruct:pickaxe", 3, classes, levels);
        assertEquals(1, classes.size());
        assertEquals("pickaxe", classes.get(0).getAsString());
        assertEquals(3, levels.get("pickaxe").getAsInt());
    }

    @Test
    public void usesBaseDurabilityFallbackWhenTotalDurabilityMissing() {
        NBTTagCompound infi = new NBTTagCompound();
        infi.setInteger("HarvestLevel", 1);
        infi.setInteger("Damage", 10);
        infi.setInteger("BaseDurability", 180);

        NBTTagCompound root = new NBTTagCompound();
        root.setTag("InfiTool", infi);

        JsonObject target = BridgeJson.object();
        ItemNbtInspector.TinkersDurability durability = ItemNbtInspector.inspectTinkersTool(root, target);
        assertNotNull(durability);
        assertEquals(Long.valueOf(10L), durability.damage);
        assertEquals(Long.valueOf(180L), durability.maxDamage);
        assertFalse(target.get("tinkersBroken").getAsBoolean());
    }

    @Test
    public void identifiesAndExtractsSpiceOfLifeLunchbagContents() {
        assertTrue(ItemNbtInspector.isFoodContainerId("SpiceOfLife:lunchbag"));
        assertTrue(ItemNbtInspector.isFoodContainerId("SpiceOfLife:lunchbox"));
        assertFalse(ItemNbtInspector.isFoodContainerId("minecraft:apple"));

        NBTTagCompound emptyRoot = new NBTTagCompound();
        emptyRoot.setTag("Inventory", new NBTTagList());
        assertEquals(0, ItemNbtInspector.inspectFoodContainerNbt(emptyRoot, null).size());

        NBTTagCompound display = new NBTTagCompound();
        display.setString("Name", "Baked Potato");
        NBTTagCompound itemTag = new NBTTagCompound();
        itemTag.setTag("display", display);

        NBTTagCompound entry = new NBTTagCompound();
        entry.setString("ItemId", "minecraft:baked_potato");
        entry.setShort("Damage", (short) 0);
        entry.setByte("Count", (byte) 3);
        entry.setTag("tag", itemTag);

        NBTTagList list = new NBTTagList();
        list.appendTag(entry);
        NBTTagCompound bagRoot = new NBTTagCompound();
        bagRoot.setTag("Inventory", list);

        JsonArray contents = ItemNbtInspector.inspectFoodContainerNbt(bagRoot, null);
        assertEquals(1, contents.size());
        JsonObject first = contents.get(0).getAsJsonObject();
        assertEquals("minecraft:baked_potato", first.get("item").getAsString());
        assertEquals(3, first.get("count").getAsInt());
        assertEquals("Baked Potato", first.get("displayName").getAsString());

        NBTTagList itemsFallback = new NBTTagList();
        itemsFallback.appendTag(entry.copy());
        NBTTagCompound boxRoot = new NBTTagCompound();
        boxRoot.setTag("Items", itemsFallback);
        assertEquals(1, ItemNbtInspector.inspectFoodContainerNbt(boxRoot, null).size());
        assertNull(ItemNbtInspector.inspectTinkersTool(boxRoot, BridgeJson.object()));
    }

    @Test
    public void classifiesTinkersAndVanillaContainerGuis() {
        assertEquals("tinkers_part_builder", ItemNbtInspector.classifyGuiStation("tconstruct.tools.gui.PartCrafterGui"));
        assertEquals("tinkers_tool_station", ItemNbtInspector.classifyGuiStation("tconstruct.tools.gui.ToolStationGui"));
        assertEquals("tinkers_tool_forge", ItemNbtInspector.classifyGuiStation("tconstruct.tools.gui.ToolForgeGui"));
        assertEquals("crafting_table", ItemNbtInspector.classifyGuiStation("net.minecraft.client.gui.inventory.GuiCrafting"));
        assertEquals("chest", ItemNbtInspector.classifyGuiStation("net.minecraft.client.gui.inventory.GuiChest"));
        assertEquals("furnace", ItemNbtInspector.classifyGuiStation("net.minecraft.client.gui.inventory.GuiFurnace"));
        assertEquals("inventory", ItemNbtInspector.classifyGuiStation("net.minecraft.client.gui.inventory.GuiInventory"));
    }
}
