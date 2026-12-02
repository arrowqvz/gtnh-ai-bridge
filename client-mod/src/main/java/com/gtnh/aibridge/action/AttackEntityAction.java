package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code attack_entity} — aims at and attacks a nearby entity (or crosshair target) (1.3.0).
 */
public final class AttackEntityAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "attack_entity";
    /** Default melee attack range. */
    public static final double DEFAULT_MAX_RANGE = 4.5D;
    public static final double MIN_RANGE = 1.0D;
    public static final double MAX_RANGE = 6.0D;

    private final ActionHost host;
    private final Integer entityId;
    private final double maxRange;

    private boolean performed;
    private JsonObject result;

    /**
     * @param host Minecraft facing host
     * @param params raw {@code params} object
     */
    public AttackEntityAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        this.entityId = reader.optionalInt("entityId");
        this.maxRange = reader.optDoubleInRange("maxRange", DEFAULT_MAX_RANGE, MIN_RANGE, MAX_RANGE);
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        if (this.performed) {
            return true;
        }
        this.performed = true;
        this.result = this.host.attackEntity(this.entityId, this.maxRange);
        if (this.result == null) {
            throw ActionFailureException.executionError("attack_entity produced no result");
        }
        return true;
    }

    @Override
    public void abort(String reason) {
        // single melee hit
    }

    @Override
    public JsonObject resultData() {
        return this.result == null ? BridgeJson.object() : this.result;
    }

    public Integer getEntityId() {
        return entityId;
    }

    public double getMaxRange() {
        return maxRange;
    }
}
