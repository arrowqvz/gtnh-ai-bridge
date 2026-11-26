package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code select_hotbar} — selects one of the nine hotbar slots (§5.4.3).
 *
 * <p>
 * Wire defaults: {@code slot} is <strong>required</strong> ({@code 0..8}); no default is omitted by the Python layer
 * because the field has no default there either. On the first tick the slot is written to
 * {@code player.inventory.currentItem} and {@code mc.playerController.updateController()} is called so the server sees
 * the new held item immediately.
 * </p>
 */
public final class SelectHotbarAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "select_hotbar";
    /** Lowest valid hotbar slot. */
    public static final int MIN_SLOT = 0;
    /** Highest valid hotbar slot. */
    public static final int MAX_SLOT = 8;

    private final ActionHost host;
    private final int slot;

    private boolean applied;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params raw {@code params} object
     * @throws IllegalArgumentException when {@code slot} is missing or outside {@code 0..8}
     */
    public SelectHotbarAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        this.slot = ActionParams.of(params).requiredIntInRange("slot", MIN_SLOT, MAX_SLOT);
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        this.host.selectHotbar(this.slot);
        this.host.updateController();
        this.applied = true;
        return true;
    }

    @Override
    public void abort(String reason) {
        // nothing to release: the hotbar selection is a single state write
    }

    @Override
    public JsonObject resultData() {
        JsonObject data = BridgeJson.object();
        data.addProperty("slot", this.slot);
        data.addProperty("heldSlot", this.applied ? this.host.heldSlot() : this.slot);
        return data;
    }

    /**
     * @return the requested hotbar slot
     */
    public int getSlot() {
        return slot;
    }
}
