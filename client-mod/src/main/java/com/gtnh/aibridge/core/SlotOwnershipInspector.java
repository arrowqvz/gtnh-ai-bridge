package com.gtnh.aibridge.core;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.Locale;
import java.util.Set;

import net.minecraft.entity.player.InventoryPlayer;
import net.minecraft.inventory.IInventory;
import net.minecraft.inventory.Slot;

/**
 * Resolves container slot ownership and phantom/group metadata across Vanilla {@link Slot}, GTNH ModularUI 1
 * ({@code BaseSlot} / {@code SlotItemHandler} / {@code PlayerMainInvWrapper}), and ModularUI 2
 * ({@code ModularSlot.isPlayerSlot} / {@code PlayerMainInvWrapper}).
 */
public final class SlotOwnershipInspector {

    private static final String[] HANDLER_METHODS = new String[] {
            "getInventoryPlayer",
            "getSourceInventory",
            "getInv"
    };

    private static final String[] UNWRAP_FIELDS = new String[] {
            "inventoryPlayer",
            "inv",
            "inventory",
            "compose",
            "itemHandler",
            "handler",
            "delegate"
    };

    private SlotOwnershipInspector() {
    }

    /**
     * Determines whether {@code slotObj} belongs to {@code playerInventory} (including ModularUI 1/2 wrappers).
     *
     * @param slotObj container {@link Slot} or test stub
     * @param playerInventory the client player's {@code InventoryPlayer} (or stub)
     * @return {@code true} when this slot maps to the player's own inventory / hotbar / armor
     */
    public static boolean isPlayerInventorySlot(Object slotObj, Object playerInventory) {
        if (slotObj == null || playerInventory == null) {
            return false;
        }

        // 1) Vanilla Slot.inventory direct identity
        if (slotObj instanceof Slot) {
            Slot slot = (Slot) slotObj;
            if (slot.inventory == playerInventory) {
                return true;
            }
            // ModularUI 1 BaseSlot overrides Slot.isSlotInInventory(IInventory, int)
            if (playerInventory instanceof IInventory) {
                try {
                    if (slot.isSlotInInventory((IInventory) playerInventory, slot.getSlotIndex())) {
                        return true;
                    }
                } catch (Throwable ignored) {
                    // ignore buggy addon slots
                }
            }
        } else {
            Object rawInv = readField(slotObj, "inventory");
            if (rawInv == playerInventory) {
                return true;
            }
        }

        // 2) ModularUI 2 official ModularSlot.isPlayerSlot(Slot) helper
        if (slotObj instanceof Slot) {
            Boolean mui2Player = invokeModularUi2IsPlayerSlot((Slot) slotObj);
            if (mui2Player != null) {
                return mui2Player.booleanValue();
            }
        }

        // 3) Reflective check on generic IItemHandler / SlotItemHandler wrappers (MUI1 & MUI2)
        Object handler = invokeNoArg(slotObj, "getItemHandler");
        if (handler == null) {
            handler = readField(slotObj, "itemHandler");
        }
        if (handler != null) {
            Set<Object> visited = Collections.newSetFromMap(new IdentityHashMap<Object, Boolean>());
            if (referencesPlayerInventory(handler, playerInventory, visited, 0)) {
                return true;
            }
        }

        return false;
    }

    /**
     * @param slotObj container {@link Slot} or test stub
     * @return {@code true} for ModularUI 1/2 phantom/ghost filter slots and AE2 {@code SlotFake} variants
     */
    public static boolean isPhantomSlot(Object slotObj) {
        if (slotObj == null) {
            return false;
        }
        Object result = invokeNoArg(slotObj, "isPhantom");
        if (result instanceof Boolean) {
            return ((Boolean) result).booleanValue();
        }
        Object field = readField(slotObj, "phantom");
        if (field instanceof Boolean && ((Boolean) field).booleanValue()) {
            return true;
        }
        String name = slotObj.getClass().getName().toLowerCase(Locale.ROOT);
        return name.contains("slotfake")
                || name.contains("slotpatternterm")
                || name.contains("phantomslot")
                || name.contains("ghostslot");
    }

    /**
     * @param slotObj container {@link Slot} or test stub
     * @return optional slot group name (exposed by ModularUI 2 {@code ModularSlot.getSlotGroupName()})
     */
    public static String slotGroupName(Object slotObj) {
        if (slotObj == null) {
            return null;
        }
        Object result = invokeNoArg(slotObj, "getSlotGroupName");
        if (result instanceof String) {
            String trimmed = ((String) result).trim();
            return trimmed.isEmpty() ? null : trimmed;
        }
        return null;
    }

    private static Boolean invokeModularUi2IsPlayerSlot(Slot slot) {
        try {
            Class<?> modularSlotClass = Class.forName(
                    "com.cleanroommc.modularui.widgets.slot.ModularSlot",
                    false,
                    SlotOwnershipInspector.class.getClassLoader());
            if (!modularSlotClass.isInstance(slot)) {
                return null;
            }
            Method method = modularSlotClass.getMethod("isPlayerSlot", Slot.class);
            Object res = method.invoke(null, slot);
            return res instanceof Boolean ? (Boolean) res : null;
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static boolean referencesPlayerInventory(
            Object candidate,
            Object playerInventory,
            Set<Object> visited,
            int depth) {
        if (candidate == null || depth > 5 || !visited.add(candidate)) {
            return false;
        }
        if (candidate == playerInventory || candidate instanceof InventoryPlayer) {
            return true;
        }
        String simpleName = candidate.getClass().getSimpleName().toLowerCase(Locale.ROOT);
        if (simpleName.contains("playermaininv")
                || simpleName.contains("playerinvwrapper")
                || simpleName.contains("playerarmorinv")) {
            return true;
        }

        for (String methodName : HANDLER_METHODS) {
            Object inner = invokeNoArg(candidate, methodName);
            if (inner != null && referencesPlayerInventory(inner, playerInventory, visited, depth + 1)) {
                return true;
            }
        }
        for (String fieldName : UNWRAP_FIELDS) {
            Object inner = readField(candidate, fieldName);
            if (inner != null && referencesPlayerInventory(inner, playerInventory, visited, depth + 1)) {
                return true;
            }
        }
        return false;
    }

    private static Object invokeNoArg(Object target, String methodName) {
        try {
            Method method = target.getClass().getMethod(methodName);
            return method.invoke(target);
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static Object readField(Object target, String fieldName) {
        Class<?> current = target.getClass();
        while (current != null && current != Object.class) {
            try {
                Field field = current.getDeclaredField(fieldName);
                field.setAccessible(true);
                return field.get(target);
            } catch (NoSuchFieldException ignored) {
                current = current.getSuperclass();
            } catch (Throwable ignored) {
                return null;
            }
        }
        return null;
    }
}
