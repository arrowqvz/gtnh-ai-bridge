package com.gtnh.aibridge.core;

import com.google.gson.JsonObject;

/**
 * Sink used by {@link AiStateController} to push unsolicited protocol events to every connected WebSocket client.
 *
 * <p>
 * The implementation ({@code com.gtnh.aibridge.server.WsProtocolHandler}) is thread safe: events are produced on the
 * Minecraft client thread and are queued onto the Netty event loop of every session.
 * </p>
 */
public interface BridgeEventSink {

    /**
     * Pushes an event document to all connected clients. Implementations must never block or throw.
     *
     * @param event event document built by {@link BridgeJson#event(String, boolean, PauseReason, String, long)}
     */
    void broadcastEvent(JsonObject event);

    /**
     * @return the number of currently connected WebSocket clients
     */
    int getSessionCount();
}
