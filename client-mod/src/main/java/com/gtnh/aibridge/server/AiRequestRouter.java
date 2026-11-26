package com.gtnh.aibridge.server;

import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeoutException;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.MainThreadTaskQueue;

/**
 * Routes a parsed bridge request onto the {@link MainThreadTaskQueue} and waits for the answer produced on the
 * Minecraft client thread.
 *
 * <p>
 * This is the only place where a Netty thread blocks. Because the request is answered on
 * {@code TickEvent.ClientTickEvent} ({@code Phase.START}) it never touches game state off-thread, and the bounded wait
 * guarantees that a frozen client cannot pin a Netty thread forever: the request is cancelled and
 * {@code error.code = "ACTION_TIMEOUT"} is returned.
 * </p>
 */
public final class AiRequestRouter implements BridgeRequestHandler {

    private static final Logger LOGGER = LogManager.getLogger("gtnhaibridge");

    /**
     * Default maximum time a request may wait for the client thread.
     *
     * <p>
     * Raised from {@code 5000L} to {@code 30000L} in 1.1.0 so a multi tick action is not answered with a bogus
     * {@code ACTION_TIMEOUT} while it is still progressing. The explicit {@code timeoutMillis} constructor is kept so
     * existing unit tests (and callers that want a shorter budget) stay source compatible.
     * </p>
     */
    public static final long DEFAULT_TIMEOUT_MILLIS = 30000L;

    private final MainThreadTaskQueue queue;
    private final long timeoutMillis;

    /**
     * @param queue the main thread queue, must not be {@code null}
     */
    public AiRequestRouter(MainThreadTaskQueue queue) {
        this(queue, DEFAULT_TIMEOUT_MILLIS);
    }

    /**
     * @param queue the main thread queue, must not be {@code null}
     * @param timeoutMillis maximum time to wait for the client thread
     */
    public AiRequestRouter(MainThreadTaskQueue queue, long timeoutMillis) {
        if (queue == null) {
            throw new IllegalArgumentException("queue must not be null");
        }
        this.queue = queue;
        this.timeoutMillis = timeoutMillis <= 0L ? DEFAULT_TIMEOUT_MILLIS : timeoutMillis;
    }

    @Override
    public JsonObject execute(JsonObject request) {
        if (request == null) {
            return BridgeJson.errorResponse(
                    "",
                    queue.isPaused(),
                    queue.getPauseReason(),
                    MainThreadTaskQueue.ERROR_INVALID_REQUEST,
                    "empty request");
        }
        String reqId = BridgeJson.getString(request, "reqId", "");

        MainThreadTaskQueue.Request queued = queue.submit(request);
        if (queued == null) {
            return BridgeJson.errorResponse(
                    reqId,
                    queue.isPaused(),
                    queue.getPauseReason(),
                    MainThreadTaskQueue.ERROR_INVALID_REQUEST,
                    "bridge request queue is full");
        }

        try {
            return queued.await(timeoutMillis);
        } catch (TimeoutException timeoutException) {
            queued.cancel();
            return BridgeJson.errorResponse(
                    reqId,
                    queue.isPaused(),
                    queue.getPauseReason(),
                    MainThreadTaskQueue.ERROR_ACTION_TIMEOUT,
                    "no answer from the Minecraft client thread within " + timeoutMillis + " ms");
        } catch (InterruptedException interruptedException) {
            queued.cancel();
            Thread.currentThread().interrupt();
            return BridgeJson.errorResponse(
                    reqId,
                    queue.isPaused(),
                    queue.getPauseReason(),
                    MainThreadTaskQueue.ERROR_ACTION_ABORTED,
                    "request was interrupted");
        } catch (ExecutionException executionException) {
            LOGGER.warn("[GTNH-AI] request {} failed", reqId, executionException);
            return BridgeJson.errorResponse(
                    reqId,
                    queue.isPaused(),
                    queue.getPauseReason(),
                    MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                    "request failed: " + executionException.getCause());
        }
    }
}
