package com.gtnh.aibridge.server;

import com.google.gson.JsonObject;

/**
 * Executes one bridge request (already parsed from JSON) and produces the response document.
 *
 * <p>
 * Implementations are invoked from a Netty dispatch thread and are allowed to block; the production implementation
 * ({@link AiRequestRouter}) blocks until the Minecraft client thread produced the answer. Implementations must never
 * touch Minecraft state themselves.
 * </p>
 */
public interface BridgeRequestHandler {

    /**
     * @param request the parsed request document ({@code schema.json} {@code messages.clientToServer})
     * @return the response document, never {@code null}
     */
    JsonObject execute(JsonObject request);
}
