package com.gtnh.aibridge.core;

import com.google.gson.JsonObject;

/**
 * Factory for {@link ITickAction}s.
 *
 * <p>
 * Every {@code action} request is routed through this factory on the Minecraft client thread. The phase 2
 * implementation is {@code com.gtnh.aibridge.action.ActionRegistry}; returning {@code null} makes the queue answer with
 * {@code error.code = "EXECUTION_ERROR"} and a {@code action is not implemented} message.
 * </p>
 *
 * <p>
 * Rejections raised by the factory are propagated to the Python layer per
 * {@code protocol/ARCHITECTURE_CONTRACT.md} §5.1: an {@link ActionFailureException} keeps its error code, an
 * {@link IllegalArgumentException} becomes {@code INVALID_REQUEST}.
 * </p>
 */
public interface ActionFactory {

    /**
     * @param actionName wire name from the request ({@code look_at}, {@code mine_block}, ...)
     * @param params request {@code params} object, never {@code null}
     * @return the action or {@code null} when it is not supported
     */
    ITickAction create(String actionName, JsonObject params);
}
