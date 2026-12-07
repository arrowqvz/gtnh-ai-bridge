package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import org.junit.Test;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import net.minecraft.entity.player.EntityPlayer;
import net.minecraft.nbt.NBTTagCompound;

/**
 * Unit tests for v1.4.0 AE2 GUI inspector, OpenComputers screen/input inspector, AE2 phantom slots, and Travel Staff
 * energy NBT inspection without starting Minecraft.
 */
public class Ae2AndOcInspectorTest {

    // -- Synthetic AE2 reflection stubs --

    public static final class StubAeStack {
        private final String itemId;
        private final int meta;
        private final String displayName;
        private final long stackSize;
        private final boolean craftable;

        public StubAeStack(String itemId, int meta, String displayName, long stackSize, boolean craftable) {
            this.itemId = itemId;
            this.meta = meta;
            this.displayName = displayName;
            this.stackSize = stackSize;
            this.craftable = craftable;
        }

        public String getItemId() {
            return itemId;
        }

        public int getItemDamage() {
            return meta;
        }

        public String getDisplayName() {
            return displayName;
        }

        public long getStackSize() {
            return stackSize;
        }

        public boolean isCraftable() {
            return craftable;
        }

        public long getCountRequestable() {
            return craftable ? 64L : 0L;
        }
    }

    public static final class StubSearchField {
        private final String text;

        public StubSearchField(String text) {
            this.text = text;
        }

        public String getText() {
            return text;
        }
    }

    public static final class StubItemRepo {
        private final List<StubAeStack> view;
        private final List<StubAeStack> list;
        private final String searchString;

        public StubItemRepo(List<StubAeStack> view, List<StubAeStack> list, String searchString) {
            this.view = view;
            this.list = list;
            this.searchString = searchString;
        }
    }

    public static final class FakeGuiMEMonitorable {
        private final StubItemRepo repo;
        private final StubSearchField searchField;

        public FakeGuiMEMonitorable(StubItemRepo repo, String search) {
            this.repo = repo;
            this.searchField = new StubSearchField(search);
        }
    }

    public static final class FakeContainerCraftConfirm {
        public long bytesUsed = 4096L;
        public long cpuBytesAvail = 65536L;
        public int cpuCoProcessors = 4;
        public boolean noCPU = false;
        public String errorMessage = "";
    }

    public static final class FakeGuiCraftConfirm {
        private final FakeContainerCraftConfirm ccc = new FakeContainerCraftConfirm();
        private final List<StubAeStack> storage = Arrays.asList(
                new StubAeStack("minecraft:iron_ingot", 0, "Iron Ingot", 128L, false));
        private final List<StubAeStack> pending = Arrays.asList(
                new StubAeStack("gregtech:gt.metaitem.01", 17032, "Iron Plate", 16L, true));
        private final List<StubAeStack> missing = Arrays.asList(
                new StubAeStack("minecraft:redstone", 0, "Redstone", 32L, false));
    }

    public static final class FakeSlotFakeCraftingMatrix {
    }

    // -- Synthetic OpenComputers reflection stubs --

    public static final class FakeOcTextBuffer {
        private final char[][] grid;
        private final int width;
        private final int height;
        public final List<String> pasted = new ArrayList<String>();
        public final List<Integer> keyDownCodes = new ArrayList<Integer>();

        public FakeOcTextBuffer(int width, int height, String... lines) {
            this.width = width;
            this.height = height;
            this.grid = new char[height][width];
            for (int r = 0; r < height; r++) {
                for (int c = 0; c < width; c++) {
                    grid[r][c] = ' ';
                }
                if (r < lines.length && lines[r] != null) {
                    for (int c = 0; c < Math.min(width, lines[r].length()); c++) {
                        grid[r][c] = lines[r].charAt(c);
                    }
                }
            }
        }

        public int getViewportWidth() {
            return width;
        }

        public int getViewportHeight() {
            return height;
        }

        public boolean getPowerState() {
            return true;
        }

        public char get(int col, int row) {
            return grid[row][col];
        }

        public void clipboard(String text, EntityPlayer player) {
            pasted.add(text);
        }

        public void keyDown(char ch, int code, EntityPlayer player) {
            keyDownCodes.add(Integer.valueOf(code));
        }

        public void keyUp(char ch, int code, EntityPlayer player) {
            // recorded on keyDown
        }
    }

    public static final class FakeOcScreen {
        private final FakeOcTextBuffer buffer;

        public FakeOcScreen(FakeOcTextBuffer buffer) {
            this.buffer = buffer;
        }

        public FakeOcTextBuffer buffer() {
            return buffer;
        }

        public int bufferColumns() {
            return buffer.getViewportWidth();
        }

        public int bufferRows() {
            return buffer.getViewportHeight();
        }

        public boolean hasKeyboard() {
            return true;
        }
    }

    @Test
    public void inspectsAe2TerminalRepoAndCraftConfirmMissingItems() {
        List<StubAeStack> items = Arrays.asList(
                new StubAeStack("minecraft:iron_ingot", 0, "Iron Ingot", 512L, true),
                new StubAeStack("gregtech:gt.metaitem.01", 32701, "Electronic Circuit", 8L, true));
        FakeGuiMEMonitorable term = new FakeGuiMEMonitorable(new StubItemRepo(items, items, "iron"), "iron");
        JsonObject ae2 = Ae2GuiInspector.inspect(term);
        assertNotNull(ae2);
        assertEquals("ae2_terminal", ae2.get("guiKind").getAsString());
        assertEquals("iron", ae2.get("searchText").getAsString());
        assertEquals(2, ae2.get("totalVisibleItems").getAsInt());
        JsonArray outItems = ae2.getAsJsonArray("items");
        assertEquals(2, outItems.size());
        assertEquals(512L, outItems.get(0).getAsJsonObject().get("count").getAsLong());
        assertTrue(outItems.get(0).getAsJsonObject().get("craftable").getAsBoolean());

        FakeGuiCraftConfirm confirm = new FakeGuiCraftConfirm();
        JsonObject confJson = Ae2GuiInspector.inspect(confirm);
        assertNotNull(confJson);
        assertEquals("ae2_craft_confirm", confJson.get("guiKind").getAsString());
        assertEquals(1, confJson.get("missingCount").getAsInt());
        assertEquals("Redstone",
                confJson.getAsJsonArray("missing").get(0).getAsJsonObject().get("displayName").getAsString());
        assertEquals(4096L, confJson.getAsJsonObject("craftConfirm").get("bytesUsed").getAsLong());
    }

    @Test
    public void flagsAe2FakeSlotsAsPhantom() {
        assertTrue(SlotOwnershipInspector.isPhantomSlot(new FakeSlotFakeCraftingMatrix()));
        assertFalse(SlotOwnershipInspector.isPhantomSlot(new Object()));
    }

    @Test
    public void inspectsOpenComputersScreenAndDispatchesClipboardAndEnter() {
        FakeOcTextBuffer buf = new FakeOcTextBuffer(40, 10, "OpenOS 1.7.5", "/home # ls", "autorun.lua  miner.lua");
        FakeOcScreen screen = new FakeOcScreen(buf);

        JsonObject oc = OcGuiInspector.inspect(screen);
        assertNotNull(oc);
        assertTrue(oc.get("hasBuffer").getAsBoolean());
        assertEquals(40, oc.get("width").getAsInt());
        assertEquals(10, oc.get("height").getAsInt());
        assertEquals(3, oc.get("lineCount").getAsInt());
        assertEquals("OpenOS 1.7.5", oc.getAsJsonArray("lines").get(0).getAsString());
        assertEquals("autorun.lua  miner.lua", oc.getAsJsonArray("lines").get(2).getAsString());

        boolean sent = OcGuiInspector.dispatchToTextBuffer(screen, null, "miner.lua", true, true, null);
        assertTrue(sent);
        assertEquals(1, buf.pasted.size());
        assertEquals("miner.lua", buf.pasted.get(0));
        assertTrue(buf.keyDownCodes.contains(Integer.valueOf(OcGuiInspector.KEY_LCONTROL)));
        assertTrue(buf.keyDownCodes.contains(Integer.valueOf(OcGuiInspector.KEY_C)));
        assertTrue(buf.keyDownCodes.contains(Integer.valueOf(OcGuiInspector.KEY_RETURN)));
    }

    @Test
    public void detectsTravelStaffEnergyNbtAndGuiClassifications() {
        NBTTagCompound tag = new NBTTagCompound();
        tag.setInteger("Energy", 250000);
        JsonObject item = BridgeJson.object();
        ItemNbtInspector.inspectEnergyNbt(tag, "EnderIO:itemTravelStaff", item);

        assertTrue(item.get("isTravelStaff").getAsBoolean());
        assertEquals(250000L, item.get("energyStored").getAsLong());
        assertEquals("oc_screen", ItemNbtInspector.classifyGuiStation("li.cil.oc.client.gui.Screen"));
        assertEquals("oc_case", ItemNbtInspector.classifyGuiStation("li.cil.oc.client.gui.Case"));
        assertEquals("ae2_pattern_terminal",
                ItemNbtInspector.classifyGuiStation("appeng.client.gui.implementations.GuiPatternTerm"));
        assertEquals("ae2_craft_confirm",
                ItemNbtInspector.classifyGuiStation("appeng.client.gui.implementations.GuiCraftConfirm"));
    }
}
