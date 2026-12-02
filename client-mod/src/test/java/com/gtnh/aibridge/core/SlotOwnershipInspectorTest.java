package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/**
 * Unit tests for {@link SlotOwnershipInspector} across vanilla, GTNH ModularUI 1 ({@code BaseSlot} /
 * {@code PlayerMainInvWrapper}), and ModularUI 2 ({@code ModularSlot} / phantom / slot groups).
 */
public class SlotOwnershipInspectorTest {

    private static final class FakePlayerInv {
    }

    private static final class FakeMachineInv {
    }

    private static final class FakePlayerMainInvWrapper {
        private final FakePlayerInv playerInv;

        FakePlayerMainInvWrapper(FakePlayerInv playerInv) {
            this.playerInv = playerInv;
        }

        @SuppressWarnings("unused")
        public FakePlayerInv getInventoryPlayer() {
            return playerInv;
        }
    }

    private static final class FakeInvWrapper {
        private final Object source;

        FakeInvWrapper(Object source) {
            this.source = source;
        }

        @SuppressWarnings("unused")
        public Object getInv() {
            return source;
        }
    }

    private static final class FakeRangedWrapper {
        @SuppressWarnings("unused")
        private final Object compose;

        FakeRangedWrapper(Object compose) {
            this.compose = compose;
        }
    }

    private static final class FakeModularUiSlot {
        @SuppressWarnings("unused")
        private final Object inventory;
        private final Object itemHandler;
        private final boolean phantom;
        private final String group;

        FakeModularUiSlot(Object inventory, Object itemHandler, boolean phantom, String group) {
            this.inventory = inventory;
            this.itemHandler = itemHandler;
            this.phantom = phantom;
            this.group = group;
        }

        @SuppressWarnings("unused")
        public Object getItemHandler() {
            return itemHandler;
        }

        @SuppressWarnings("unused")
        public boolean isPhantom() {
            return phantom;
        }

        @SuppressWarnings("unused")
        public String getSlotGroupName() {
            return group;
        }
    }

    @Test
    public void detectsModularUiPlayerInventoryVsMachineSlotsAndPhantomMetadata() {
        FakePlayerInv playerInv = new FakePlayerInv();
        FakeMachineInv machineInv = new FakeMachineInv();

        // Direct vanilla match
        assertTrue(SlotOwnershipInspector.isPlayerInventorySlot(
                new FakeModularUiSlot(playerInv, null, false, null), playerInv));

        // ModularUI 1 / 2 PlayerMainInvWrapper (slot.inventory is null or dummy)
        FakeModularUiSlot muiPlayer = new FakeModularUiSlot(
                null, new FakePlayerMainInvWrapper(playerInv), false, "player_inventory");
        assertTrue(SlotOwnershipInspector.isPlayerInventorySlot(muiPlayer, playerInv));
        assertFalse(SlotOwnershipInspector.isPhantomSlot(muiPlayer));
        assertEquals("player_inventory", SlotOwnershipInspector.slotGroupName(muiPlayer));

        // RangedWrapper -> InvWrapper -> FakePlayerInv
        FakeModularUiSlot rangedPlayer = new FakeModularUiSlot(
                null, new FakeRangedWrapper(new FakeInvWrapper(playerInv)), false, null);
        assertTrue(SlotOwnershipInspector.isPlayerInventorySlot(rangedPlayer, playerInv));
        assertNull(SlotOwnershipInspector.slotGroupName(rangedPlayer));

        // Machine ItemHandler & phantom filter slot
        FakeModularUiSlot machineSlot = new FakeModularUiSlot(
                null, new FakeInvWrapper(machineInv), false, "machine_input");
        assertFalse(SlotOwnershipInspector.isPlayerInventorySlot(machineSlot, playerInv));

        FakeModularUiSlot phantomSlot = new FakeModularUiSlot(
                null, new FakeInvWrapper(machineInv), true, "filter");
        assertFalse(SlotOwnershipInspector.isPlayerInventorySlot(phantomSlot, playerInv));
        assertTrue(SlotOwnershipInspector.isPhantomSlot(phantomSlot));
        assertEquals("gt_modular_ui", ItemNbtInspector.classifyGuiStation(
                "com.gtnewhorizons.modularui.common.internal.wrapper.ModularGui"));
    }
}
