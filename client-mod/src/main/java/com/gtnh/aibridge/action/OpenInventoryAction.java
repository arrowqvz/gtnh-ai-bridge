package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code open_inventory} — opens the player's own survival 2x2 inventory container ({@code GuiInventory}) so 2x2
 * crafting (planks, sticks, crafting table, flint, torches) and hotbar slot swaps work via {@code window_click} without
 * needing a placed Crafting Table.
 */
public final class OpenInventoryAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "open_inventory";

    private final ActionHost host;
    private int ticks;
    private boolean opened;

    public OpenInventoryAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        ActionParams.of(params);
        this.host = host;
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.ticks++;
        if (!this.host.isInWorld()) {
            throw ActionFailureException.notInWorld("cannot open inventory outside a world");
        }
        this.host.openInventory();
        this.opened = this.host.isGuiContainerOpen();
        return true;
    }

    @Override
    public void abort(String reason) {
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        data.addProperty("opened", this.opened);
        data.addProperty("windowId", this.host.currentWindowId());
        data.addProperty("slotCount", this.host.containerSlotCount());
        data.addProperty("ticks", this.ticks);
        return data;
    }
}
