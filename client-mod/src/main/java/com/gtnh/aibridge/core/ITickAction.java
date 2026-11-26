package com.gtnh.aibridge.core;

import com.google.gson.JsonObject;

/**
 * A long running AI action that is advanced one tick at a time on the Minecraft client thread.
 *
 * <p>
 * Implementations are created by {@link MainThreadTaskQueue.Context#createAction(String, JsonObject)} while the queue
 * is already running on the client thread, therefore they may freely touch {@code net.minecraft.*} state. They are
 * <strong>never</strong> called from a Netty thread.
 * </p>
 *
 * <p>
 * Contract honoured by {@link MainThreadTaskQueue}: at most <em>one</em> action is advanced per client tick and only
 * while the bridge is not paused. When the bridge pauses, {@link #abort(String)} is invoked and the pending request is
 * answered with {@code error.code = "ACTION_ABORTED"}.
 * </p>
 */
public interface ITickAction {

    /**
     * @return the wire name of the action, e.g. {@code mine_block}
     */
    String name();

    /**
     * Advances the action by exactly one client tick (already on the client thread).
     *
     * @return {@code true} when the action is finished, {@code false} when more ticks are required
     */
    boolean tick();

    /**
     * Aborts the action. Must release every simulated input / in-progress block breaking state it created.
     *
     * @param reason human readable abort reason (never {@code null})
     */
    void abort(String reason);

    /**
     * @return extra JSON merged into the {@code data} object of the final response, never {@code null}
     */
    JsonObject resultData();
}
