package com.gtnh.aibridge.core;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Locale;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import net.minecraft.item.ItemStack;

/**
 * Reflection-only client inspector for Applied Energistics 2 (GTNH rv3-beta) GUIs (1.4.0).
 *
 * <p>
 * Extracts ME terminal inventory ({@code GuiMEMonitorable.repo}), active search text ({@code searchField}), pattern
 * terminal mode/inputs/outputs ({@code GuiPatternTerm}), crafting confirmation plan including <strong>missing</strong>
 * ingredients ({@code GuiCraftConfirm.storage / pending / missing}), and active Crafting CPU status
 * ({@code GuiCraftingCPU} / {@code GuiCraftingStatus}). Zero compile-time dependency on AE2.
 * </p>
 */
public final class Ae2GuiInspector {

    /** Maximum AE2 network/crafting items exported per snapshot to keep state compact. */
    public static final int MAX_ITEMS_EXPORTED = 64;

    private Ae2GuiInspector() {}

    /**
     * @param screen open screen object (may be {@code null})
     * @return {@code true} when {@code screen} belongs to Applied Energistics 2 or AE2FC
     */
    public static boolean isAe2Gui(Object screen) {
        if (screen == null) {
            return false;
        }
        String name = screen.getClass().getName().toLowerCase(Locale.ROOT);
        return name.startsWith("appeng.client.gui.")
                || name.contains("ae2fc")
                || name.contains("glodblock")
                || name.contains("guimemonitorable")
                || name.contains("guicraftconfirm")
                || name.contains("guicraftingstatus")
                || name.contains("guicraftingcpu")
                || name.contains("guipatternterm")
                || name.contains("guicraftingterm");
    }

    /**
     * Inspects an open AE2 GUI and returns a structured JSON summary, or {@code null} when {@code screen} is not an AE2
     * screen.
     *
     * @param screen open GUI screen object
     * @return AE2 metadata object or {@code null}
     */
    public static JsonObject inspect(Object screen) {
        if (!isAe2Gui(screen)) {
            return null;
        }
        JsonObject ae2 = BridgeJson.object();
        String clsName = screen.getClass().getName();
        String guiKind = ItemNbtInspector.classifyGuiStation(clsName);
        ae2.addProperty("guiKind", guiKind);
        ae2.addProperty("guiClass", clsName);

        String searchText = extractSearchText(screen);
        if (searchText != null) {
            ae2.addProperty("searchText", searchText);
        }

        // 1. GuiMEMonitorable / CraftingTerm / PatternTerm / FluidTerminal: repo + virtual slots
        Object repo = readField(screen, "repo");
        if (repo != null) {
            extractRepo(repo, ae2);
        }
        extractVirtualSlots(screen, "monitorableSlots", "visibleSlots", ae2, 36);

        // 2. GuiPatternTerm: crafting vs processing mode & pattern slots
        Object craftingMode = readField(screen, "craftingMode");
        if (craftingMode instanceof Boolean) {
            ae2.addProperty("patternMode", ((Boolean) craftingMode).booleanValue() ? "crafting" : "processing");
            extractVirtualSlots(screen, "craftingSlots", "patternInputs", ae2, 36);
            extractVirtualSlots(screen, "outputSlots", "patternOutputs", ae2, 16);
        }

        // 3. GuiCraftConfirm: storage / pending / missing lists + CPU bytes/errors
        Object ccc = readField(screen, "ccc");
        if (ccc != null) {
            extractCraftConfirmContainer(ccc, ae2);
        }
        JsonArray missing = extractAeStackCollection(readField(screen, "missing"), MAX_ITEMS_EXPORTED);
        JsonArray pending = extractAeStackCollection(readField(screen, "pending"), MAX_ITEMS_EXPORTED);
        JsonArray storage = extractAeStackCollection(readField(screen, "storage"), MAX_ITEMS_EXPORTED);
        if (missing != null) {
            ae2.add("missing", missing);
            ae2.addProperty("missingCount", missing.size());
        }
        if (pending != null) {
            ae2.add("pending", pending);
            ae2.addProperty("pendingCount", pending.size());
        }
        if (storage != null) {
            ae2.add("storage", storage);
            ae2.addProperty("storageCount", storage.size());
        }

        // 4. GuiCraftingCPU / GuiCraftingStatus: active CPU jobs & remaining operations
        Object remainingOps = readField(screen, "remainingOperations");
        if (remainingOps instanceof Number) {
            ae2.addProperty("remainingOperations", ((Number) remainingOps).intValue());
        }
        Object visualState = readField(screen, "visualState");
        if (visualState != null) {
            extractCraftingCpuEntries(visualState, ae2);
        }
        Object statusContainer = readField(screen, "status");
        if (statusContainer != null) {
            extractCpuList(statusContainer, ae2);
        }

        return ae2;
    }

    private static String extractSearchText(Object screen) {
        Object searchField = readField(screen, "searchField");
        if (searchField != null) {
            Object text = invokeNoArg(searchField, "getText");
            if (text == null) {
                text = invokeNoArg(searchField, "func_146179_b");
            }
            if (text instanceof String) {
                return (String) text;
            }
        }
        Object repo = readField(screen, "repo");
        if (repo != null) {
            Object s = readField(repo, "searchString");
            if (s instanceof String) {
                return (String) s;
            }
        }
        return null;
    }

    private static void extractRepo(Object repo, JsonObject ae2) {
        Object viewObj = readField(repo, "view");
        Object listObj = readField(repo, "list");

        int totalVisible = collectionSize(viewObj);
        int totalStored = collectionSize(listObj);
        if (totalVisible >= 0) {
            ae2.addProperty("totalVisibleItems", totalVisible);
        }
        if (totalStored >= 0) {
            ae2.addProperty("totalStoredTypes", totalStored);
        }

        JsonArray items = extractAeStackCollection(viewObj, MAX_ITEMS_EXPORTED);
        if ((items == null || items.size() == 0) && listObj != null) {
            items = extractAeStackCollection(listObj, MAX_ITEMS_EXPORTED);
        }
        if (items != null) {
            ae2.add("items", items);
        }
    }

    private static void extractVirtualSlots(
            Object screen,
            String fieldName,
            String targetKey,
            JsonObject ae2,
            int maxCount) {
        Object raw = readField(screen, fieldName);
        if (raw == null || !raw.getClass().isArray()) {
            return;
        }
        int len = java.lang.reflect.Array.getLength(raw);
        JsonArray out = BridgeJson.array();
        for (int i = 0; i < len && out.size() < maxCount; i++) {
            Object vslot = java.lang.reflect.Array.get(raw, i);
            if (vslot == null) {
                continue;
            }
            Object hidden = invokeNoArg(vslot, "isHidden");
            if (hidden instanceof Boolean && ((Boolean) hidden).booleanValue()) {
                continue;
            }
            Object aeStack = invokeNoArg(vslot, "getAEStack");
            if (aeStack == null) {
                continue;
            }
            JsonObject entry = aeStackToJson(aeStack);
            if (entry == null) {
                continue;
            }
            Object idx = invokeNoArg(vslot, "getSlotIndex");
            if (idx instanceof Number) {
                entry.addProperty("slotIndex", ((Number) idx).intValue());
            }
            Object x = invokeNoArg(vslot, "getX");
            Object y = invokeNoArg(vslot, "getY");
            if (x instanceof Number && y instanceof Number) {
                entry.addProperty("x", ((Number) x).intValue());
                entry.addProperty("y", ((Number) y).intValue());
            }
            out.add(entry);
        }
        if (out.size() > 0) {
            ae2.add(targetKey, out);
        }
    }

    private static void extractCraftConfirmContainer(Object ccc, JsonObject ae2) {
        JsonObject confirm = BridgeJson.object();
        copyNumberField(ccc, "bytesUsed", confirm);
        copyNumberField(ccc, "cpuBytesAvail", confirm);
        copyNumberField(ccc, "cpuCoProcessors", confirm);
        copyBooleanField(ccc, "noCPU", confirm);
        copyBooleanField(ccc, "simulation", confirm);
        copyStringField(ccc, "myName", confirm);
        copyStringField(ccc, "errorMessage", confirm);
        if (confirm.entrySet().size() > 0) {
            ae2.add("craftConfirm", confirm);
        }
    }

    private static void extractCraftingCpuEntries(Object visualState, JsonObject ae2) {
        Object filtered = invokeNoArg(visualState, "filteredEntries");
        if (!(filtered instanceof Iterable<?>)) {
            filtered = readField(visualState, "filteredEntries");
        }
        if (!(filtered instanceof Iterable<?>)) {
            return;
        }
        JsonArray entries = BridgeJson.array();
        for (Object item : (Iterable<?>) filtered) {
            if (item == null || entries.size() >= MAX_ITEMS_EXPORTED) {
                break;
            }
            Object stack = invokeNoArg(item, "getStack");
            if (stack == null) {
                stack = invokeNoArg(item, "getVisualStack");
            }
            JsonObject row = stack != null ? aeStackToJson(stack) : BridgeJson.object();
            if (row == null) {
                row = BridgeJson.object();
            }
            Object stored = invokeNoArg(item, "getStoredAmount");
            Object active = invokeNoArg(item, "getActiveAmount");
            Object pending = invokeNoArg(item, "getPendingAmount");
            Object reason = invokeNoArg(item, "getScheduledReason");
            if (stored instanceof Number) {
                row.addProperty("storedAmount", ((Number) stored).longValue());
            }
            if (active instanceof Number) {
                row.addProperty("activeAmount", ((Number) active).longValue());
            }
            if (pending instanceof Number) {
                row.addProperty("pendingAmount", ((Number) pending).longValue());
            }
            if (reason != null) {
                row.addProperty("scheduledReason", String.valueOf(reason));
            }
            entries.add(row);
        }
        ae2.add("craftingEntries", entries);
    }

    private static void extractCpuList(Object statusContainer, JsonObject ae2) {
        Object cpus = invokeNoArg(statusContainer, "getCPUs");
        if (!(cpus instanceof Iterable<?>)) {
            return;
        }
        JsonArray list = BridgeJson.array();
        for (Object cpu : (Iterable<?>) cpus) {
            if (cpu == null || list.size() >= 32) {
                break;
            }
            JsonObject entry = BridgeJson.object();
            Object name = invokeNoArg(cpu, "getName");
            if (name != null) {
                entry.addProperty("name", String.valueOf(name));
            }
            Object storage = invokeNoArg(cpu, "getStorage");
            if (storage instanceof Number) {
                entry.addProperty("storageBytes", ((Number) storage).longValue());
            }
            Object coProc = invokeNoArg(cpu, "getCoprocessors");
            if (coProc instanceof Number) {
                entry.addProperty("coprocessors", ((Number) coProc).intValue());
            }
            Object busy = invokeNoArg(cpu, "isBusy");
            if (busy instanceof Boolean) {
                entry.addProperty("busy", ((Boolean) busy).booleanValue());
            }
            Object crafting = invokeNoArg(cpu, "getCrafting");
            if (crafting != null) {
                JsonObject craftJson = aeStackToJson(crafting);
                if (craftJson != null) {
                    entry.add("crafting", craftJson);
                }
            }
            list.add(entry);
        }
        if (list.size() > 0) {
            ae2.add("cpus", list);
        }
    }

    private static JsonArray extractAeStackCollection(Object source, int maxCount) {
        if (source == null) {
            return null;
        }
        Iterable<?> iterable = null;
        if (source instanceof Iterable<?>) {
            iterable = (Iterable<?>) source;
        } else {
            Object iterObj = invokeNoArg(source, "iterator");
            if (iterObj instanceof java.util.Iterator<?>) {
                final java.util.Iterator<?> iterator = (java.util.Iterator<?>) iterObj;
                List<Object> tmp = new ArrayList<Object>();
                while (iterator.hasNext() && tmp.size() < maxCount) {
                    tmp.add(iterator.next());
                }
                iterable = tmp;
            }
        }
        if (iterable == null) {
            return null;
        }
        JsonArray out = BridgeJson.array();
        for (Object elem : iterable) {
            if (elem == null) {
                continue;
            }
            if (out.size() >= maxCount) {
                break;
            }
            JsonObject json = aeStackToJson(elem);
            if (json != null) {
                out.add(json);
            }
        }
        return out;
    }

    /**
     * Converts an AE2 {@code IAEStack} / {@code IAEItemStack} (or test stub) into a compact JSON entry.
     *
     * @param aeStack AE2 stack object
     * @return JSON object or {@code null}
     */
    public static JsonObject aeStackToJson(Object aeStack) {
        if (aeStack == null) {
            return null;
        }
        JsonObject out = BridgeJson.object();
        Object stackSize = invokeNoArg(aeStack, "getStackSize");
        long count = stackSize instanceof Number ? ((Number) stackSize).longValue() : 0L;
        out.addProperty("count", count);

        Object craftable = invokeNoArg(aeStack, "isCraftable");
        if (craftable instanceof Boolean) {
            out.addProperty("craftable", ((Boolean) craftable).booleanValue());
        }
        Object requestable = invokeNoArg(aeStack, "getCountRequestable");
        if (requestable instanceof Number) {
            long req = ((Number) requestable).longValue();
            if (req > 0L) {
                out.addProperty("requestable", req);
            }
        }
        Object isFluid = invokeNoArg(aeStack, "isFluid");
        if (isFluid instanceof Boolean && ((Boolean) isFluid).booleanValue()) {
            out.addProperty("isFluid", true);
        }

        Object itemStackObj = invokeNoArg(aeStack, "getItemStack");
        if (itemStackObj instanceof ItemStack) {
            ItemStack mcStack = (ItemStack) itemStackObj;
            if (mcStack.getItem() != null) {
                out.addProperty("item", InventoryScanner.itemId(mcStack.getItem()));
                out.addProperty("meta", mcStack.getItemDamage());
            }
        } else {
            Object itemIdObj = invokeNoArg(aeStack, "getItemId");
            if (itemIdObj instanceof String) {
                out.addProperty("item", (String) itemIdObj);
            }
            Object metaObj = invokeNoArg(aeStack, "getItemDamage");
            if (metaObj instanceof Number) {
                out.addProperty("meta", ((Number) metaObj).intValue());
            }
        }

        Object display = invokeNoArg(aeStack, "getDisplayName");
        if (display == null) {
            display = invokeNoArg(aeStack, "getLocalizedName");
        }
        if (display instanceof String && !((String) display).isEmpty()) {
            out.addProperty("displayName", (String) display);
        } else if (itemStackObj instanceof ItemStack) {
            try {
                out.addProperty("displayName", ((ItemStack) itemStackObj).getDisplayName());
            } catch (Throwable ignored) {
                // ignore
            }
        }
        Object modId = invokeNoArg(aeStack, "getModId");
        if (modId instanceof String && !((String) modId).isEmpty()) {
            out.addProperty("modId", (String) modId);
        }
        return out;
    }

    private static int collectionSize(Object obj) {
        if (obj == null) {
            return -1;
        }
        if (obj instanceof Collection<?>) {
            return ((Collection<?>) obj).size();
        }
        Object size = invokeNoArg(obj, "size");
        return size instanceof Number ? ((Number) size).intValue() : -1;
    }

    private static void copyNumberField(Object target, String name, JsonObject out) {
        Object val = readField(target, name);
        if (val instanceof Number) {
            out.addProperty(name, (Number) val);
        }
    }

    private static void copyBooleanField(Object target, String name, JsonObject out) {
        Object val = readField(target, name);
        if (val instanceof Boolean) {
            out.addProperty(name, (Boolean) val);
        }
    }

    private static void copyStringField(Object target, String name, JsonObject out) {
        Object val = readField(target, name);
        if (val instanceof String && !((String) val).isEmpty()) {
            out.addProperty(name, (String) val);
        }
    }

    static Object readField(Object obj, String name) {
        if (obj == null || name == null) {
            return null;
        }
        Class<?> current = obj.getClass();
        while (current != null && current != Object.class) {
            try {
                Field f = current.getDeclaredField(name);
                f.setAccessible(true);
                return f.get(obj);
            } catch (NoSuchFieldException ignored) {
                current = current.getSuperclass();
            } catch (Throwable ignored) {
                return null;
            }
        }
        return null;
    }

    static Object invokeNoArg(Object obj, String methodName) {
        if (obj == null || methodName == null) {
            return null;
        }
        try {
            Method m = obj.getClass().getMethod(methodName);
            m.setAccessible(true);
            return m.invoke(obj);
        } catch (Throwable ignored) {
            // try declared methods walking superclass hierarchy
        }
        Class<?> current = obj.getClass();
        while (current != null && current != Object.class) {
            try {
                Method m = current.getDeclaredMethod(methodName);
                m.setAccessible(true);
                return m.invoke(obj);
            } catch (NoSuchMethodException ignored) {
                current = current.getSuperclass();
            } catch (Throwable ignored) {
                return null;
            }
        }
        return null;
    }
}
