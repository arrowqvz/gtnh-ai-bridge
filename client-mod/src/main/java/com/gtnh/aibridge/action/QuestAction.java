package com.gtnh.aibridge.action;

import java.util.Locale;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code quest_action} — triggers BetterQuesting {@code checkbox}, {@code claim} or {@code detect} packets via
 * reflection (1.3.0).
 */
public final class QuestAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "quest_action";

    private final ActionHost host;
    private final String op;
    private final String questId;
    private final int taskIndex;

    private boolean performed;
    private JsonObject result;

    /**
     * @param host Minecraft facing host
     * @param params raw {@code params} object
     */
    public QuestAction(ActionHost host, JsonObject params) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        String rawOp = reader.requiredString("op").trim().toLowerCase(Locale.ROOT);
        if (!"checkbox".equals(rawOp) && !"claim".equals(rawOp) && !"detect".equals(rawOp)) {
            throw new IllegalArgumentException("params.op must be one of checkbox, claim, detect");
        }
        this.op = rawOp;
        String rawId = reader.requiredString("questId").trim();
        if (rawId.isEmpty()) {
            throw new IllegalArgumentException("params.questId must not be empty");
        }
        this.questId = rawId;
        this.taskIndex = reader.optIntInRange("taskIndex", 0, 0, 64);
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
        this.result = this.host.questAction(this.op, this.questId, this.taskIndex);
        if (this.result == null) {
            throw ActionFailureException.executionError("quest_action produced no result");
        }
        return true;
    }

    @Override
    public void abort(String reason) {
        // single network packet dispatch
    }

    @Override
    public JsonObject resultData() {
        return this.result == null ? BridgeJson.object() : this.result;
    }

    public String getOp() {
        return op;
    }

    public String getQuestId() {
        return questId;
    }

    public int getTaskIndex() {
        return taskIndex;
    }
}
