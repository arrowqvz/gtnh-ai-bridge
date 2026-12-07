package com.gtnh.aibridge.core;

import java.util.Queue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

import com.google.gson.JsonObject;

/**
 * Thread safe bridge between the Netty IO threads and the Minecraft client thread.
 *
 * <p>
 * Netty threads <strong>never</strong> touch {@code Minecraft.getMinecraft().theWorld} / {@code thePlayer}. They only
 * parse JSON and enqueue a {@link Request} here; the request is executed from
 * {@code TickEvent.ClientTickEvent} in {@code Phase.START} by {@link #tick()}.
 * </p>
 *
 * <p>
 * Per {@code protocol/ARCHITECTURE_CONTRACT.md} §3 the queue:
 * </p>
 * <ol>
 * <li>maintains a monotonically increasing client tick counter,</li>
 * <li>executes read only queries ({@code ping}, {@code get_state}, {@code get_quests}, {@code set_paused} and
 * {@code stop_all}) even while the bridge is paused,</li>
 * <li>rejects every other {@code action} with {@code error.code = "NOT_IN_WORLD"} when no world / player is loaded and
 * {@code error.code = "AI_PAUSED"} while paused (the "no world" diagnostic wins, because pressing F8 cannot help
 * there),</li>
 * <li>advances at most one active {@link ITickAction} per tick and only while not paused.</li>
 * </ol>
 *
 * <p>
 * Error propagation follows {@code protocol/ARCHITECTURE_CONTRACT.md} §5.1: an {@link ActionFailureException} thrown
 * while creating or ticking an action is answered with {@code ok = false} and its own
 * {@link ActionFailureException#getErrorCode() error code}, while an {@link IllegalArgumentException} raised during
 * parameter parsing is reported as {@code INVALID_REQUEST}.
 * </p>
 *
 * <p>
 * All Minecraft access is delegated to {@link Context}, which is implemented by {@link AiStateController} and is
 * guaranteed to be called on the client thread only. This keeps the queue itself free of {@code net.minecraft.*}
 * references and therefore unit testable.
 * </p>
 */
public final class MainThreadTaskQueue {

    /** Error code: the bridge is paused. */
    public static final String ERROR_AI_PAUSED = "AI_PAUSED";
    /** Error code: no world / player is loaded. */
    public static final String ERROR_NOT_IN_WORLD = "NOT_IN_WORLD";
    /** Error code: malformed request. */
    public static final String ERROR_INVALID_REQUEST = "INVALID_REQUEST";
    /** Error code: unknown command. */
    public static final String ERROR_UNKNOWN_COMMAND = "UNKNOWN_COMMAND";
    /** Error code: the running action was aborted (usually by a pause). */
    public static final String ERROR_ACTION_ABORTED = "ACTION_ABORTED";
    /** Error code: no response within the configured timeout. */
    public static final String ERROR_ACTION_TIMEOUT = "ACTION_TIMEOUT";
    /** Error code: the target block is outside the player's reach distance. */
    public static final String ERROR_OUT_OF_REACH = "OUT_OF_REACH";
    /** Error code: the action itself failed. */
    public static final String ERROR_EXECUTION_ERROR = "EXECUTION_ERROR";

    /** {@code cmd} value for the liveness probe. */
    public static final String CMD_PING = "ping";
    /** {@code cmd} value for the read only state snapshot. */
    public static final String CMD_GET_STATE = "get_state";
    /** {@code cmd} value for the read only BetterQuesting progress snapshot (1.1.0). */
    public static final String CMD_GET_QUESTS = "get_quests";
    /** {@code cmd} value for the read only NEI recipe lookup (1.3.2). */
    public static final String CMD_GET_RECIPES = "get_recipes";
    /** {@code cmd} value for the built-in self-describing intro document (1.4.0). */
    public static final String CMD_GET_INTRO = "get_intro";
    /** {@code cmd} value to poll recent received chat messages (1.4.0). */
    public static final String CMD_GET_CHAT = "get_chat";
    /** {@code cmd} value to read configured client wakewords (1.4.0). */
    public static final String CMD_GET_WAKEWORDS = "get_wakewords";
    /** {@code cmd} value to add/remove/list configured client wakewords (1.4.0). */
    public static final String CMD_MANAGE_WAKEWORDS = "manage_wakewords";
    /** {@code cmd} value to read queued in-game /ai triggers (1.3.0). */
    public static final String CMD_GET_TRIGGERS = "get_triggers";
    /** {@code cmd} value to acknowledge/clear in-game /ai triggers (1.3.0). */
    public static final String CMD_ACK_TRIGGERS = "ack_triggers";
    /** {@code cmd} value to (de)activate the bridge. */
    public static final String CMD_SET_PAUSED = "set_paused";
    /** {@code cmd} value for every mutating action. */
    public static final String CMD_ACTION = "action";
    /** {@code action} value that is always accepted, even while paused. */
    public static final String ACTION_STOP_ALL = "stop_all";
    /** {@code action} value for read-only framebuffer capture (1.2.0 — allowed while paused or outside a world). */
    public static final String ACTION_SCREENSHOT = "screenshot";

    /** Upper bound of queued requests, protects the client from a misbehaving local client. */
    private static final int MAX_PENDING_REQUESTS = 64;
    /** Upper bound of requests executed per tick, keeps the frame budget bounded. */
    private static final int MAX_REQUESTS_PER_TICK = 16;

    private final Context context;
    private final Queue<Request> pending = new ConcurrentLinkedQueue<Request>();
    private final AtomicInteger pendingCount = new AtomicInteger();
    private final AtomicLong tickCounter = new AtomicLong();

    private ITickAction activeAction;
    private Request activeRequest;
    private long activeStartTick = -1L;

    /**
     * @param context the Minecraft bound callbacks, must not be {@code null}
     */
    public MainThreadTaskQueue(Context context) {
        if (context == null) {
            throw new IllegalArgumentException("context must not be null");
        }
        this.context = context;
    }

    // ------------------------------------------------------------------
    // Context
    // ------------------------------------------------------------------

    /**
     * Minecraft side callbacks. Every method is invoked from the client thread only.
     */
    public interface Context {

        /**
         * @return {@code true} when {@code mc.thePlayer != null && mc.theWorld != null}
         */
        boolean isInWorld();

        /**
         * @return {@code true} while the bridge is paused
         */
        boolean isPaused();

        /**
         * @return the current pause reason, never {@code null}
         */
        PauseReason getPauseReason();

        /**
         * Builds the full {@code StateSnapshot} document (schema.json) on the client thread.
         *
         * @param tick current monotonic client tick
         * @return the snapshot
         */
        JsonObject buildStateSnapshot(long tick);

        /**
         * Builds the {@code StateSnapshot} with the optional request {@code params} (1.1.0).
         *
         * <p>
         * Implementations may honour {@code params.radius} (nearby block scan radius) and {@code params.maxBlocks}
         * (nearby block budget). The default keeps every existing {@link Context} implementation — including the old
         * unit test fakes — source compatible by simply ignoring the parameters.
         * </p>
         *
         * @param tick current monotonic client tick
         * @param params optional request {@code params} object, may be {@code null}
         * @return the snapshot
         */
        default JsonObject buildStateSnapshot(long tick, JsonObject params) {
            return buildStateSnapshot(tick);
        }

        /**
         * Builds the BetterQuesting progress document answered by {@code get_quests} (1.1.0).
         *
         * <p>
         * The default reports {@code available = false}, which is what a context without the BetterQuesting scanner
         * (unit tests, a client without the mod) must say.
         * </p>
         *
         * @return the quest progress document, never {@code null}
         */
        default JsonObject buildQuestProgress() {
            JsonObject progress = BridgeJson.object();
            progress.addProperty("available", false);
            progress.addProperty("reason", "quest progress is not supported by this context");
            progress.add("quests", BridgeJson.array());
            return progress;
        }

        /**
         * Queries NEI / crafting recipes on the client thread (1.3.2, read only and allowed while paused).
         *
         * @param params optional request {@code params} ({@code query}, {@code meta}, {@code mode}, {@code handler},
         *        {@code maxRecipes})
         * @return recipe lookup document, never {@code null}
         */
        default JsonObject queryRecipes(JsonObject params) {
            JsonObject doc = BridgeJson.object();
            doc.addProperty("available", false);
            doc.addProperty("reason", "recipe lookup is not supported by this context");
            doc.add("recipes", BridgeJson.array());
            return doc;
        }

        /**
         * Returns the built-in structured Intro documentation (1.4.0, read-only and allowed while paused).
         *
         * @return intro JSON document, never {@code null}
         */
        default JsonObject buildIntroDocument() {
            return BridgeIntroDocument.buildIntroJson(17710, WakewordConfigStore.DEFAULT_WAKEWORDS);
        }

        /**
         * Queries buffered client chat history (1.4.0, read-only and allowed while paused).
         *
         * @param params optional {@code sinceId}, {@code limit}, {@code wakewordsOnly}
         * @return chat history JSON document, never {@code null}
         */
        default JsonObject getChatHistoryJson(JsonObject params) {
            JsonObject doc = BridgeJson.object();
            doc.addProperty("count", 0);
            doc.addProperty("bufferedCount", 0);
            doc.addProperty("latestId", 0L);
            doc.add("wakewords", BridgeJson.array());
            doc.add("messages", BridgeJson.array());
            return doc;
        }

        /**
         * Returns configured client wakewords (1.4.0, read-only and allowed while paused).
         *
         * @return wakewords JSON document, never {@code null}
         */
        default JsonObject getWakewordsJson() {
            JsonObject doc = BridgeJson.object();
            doc.addProperty("count", 0);
            doc.add("wakewords", BridgeJson.array());
            return doc;
        }

        /**
         * Adds, removes, or lists configured client wakewords (1.4.0, allowed while paused).
         *
         * @param params {@code op} ({@code add|remove|list}), optional {@code word}
         * @return updated wakewords JSON document
         */
        default JsonObject manageWakewordsJson(JsonObject params) {
            return getWakewordsJson();
        }

        /**
         * Returns pending in-game {@code /ai} triggers (1.3.0).
         *
         * @return triggers document, never {@code null}
         */
        default JsonObject getTriggersJson() {
            JsonObject doc = BridgeJson.object();
            doc.addProperty("count", 0);
            doc.add("triggers", BridgeJson.array());
            return doc;
        }

        /**
         * Acknowledges/clears queued in-game {@code /ai} triggers up to {@code upToId} (or all when {@code null})
         * (1.3.0).
         *
         * @param upToId optional trigger id upper bound
         * @return updated triggers document, never {@code null}
         */
        default JsonObject ackTriggersJson(Long upToId) {
            return getTriggersJson();
        }

        /**
         * Applies a {@code set_paused} request. Implementations must run the full safety logic (pause cleanup,
         * {@code playerController.resetBlockRemoving()}, key release, WebSocket broadcast).
         *
         * @param paused {@code true} to pause, {@code false} to resume
         * @return {@code null} when the request was accepted, otherwise a human readable failure reason
         */
        String applyPauseRequest(boolean paused);

        /**
         * Cancels everything the AI started: releases simulated keys, resets block removing and aborts the active
         * action.
         */
        void stopAll();

        /**
         * Creates the action implementation for a wire action name.
         *
         * <p>
         * The implementation may reject the request by throwing an {@link ActionFailureException} (its error code is
         * forwarded verbatim, §5.1) or an {@link IllegalArgumentException} while parsing {@code params} (mapped to
         * {@code INVALID_REQUEST}, §5.1).
         * </p>
         *
         * @param actionName wire name, never {@code null}
         * @param params request {@code params} object, never {@code null}
         * @return the action or {@code null} when the action is not implemented
         */
        ITickAction createAction(String actionName, JsonObject params);
    }

    // ------------------------------------------------------------------
    // Public state accessors (thread safe)
    // ------------------------------------------------------------------

    /**
     * @return the monotonic client tick counter owned by this queue
     */
    public long getTick() {
        return tickCounter.get();
    }

    /**
     * @return {@code true} while no world / player is loaded
     */
    public boolean isInWorld() {
        return context.isInWorld();
    }

    /**
     * @return {@code true} while the bridge is paused
     */
    public boolean isPaused() {
        return context.isPaused();
    }

    /**
     * @return the current pause reason
     */
    public PauseReason getPauseReason() {
        return context.getPauseReason();
    }

    /**
     * @return the wire name of the active action or {@code null}
     */
    public String getActiveActionName() {
        ITickAction action = this.activeAction;
        return action == null ? null : action.name();
    }

    /**
     * @return the number of queued requests
     */
    public int getPendingCount() {
        return pendingCount.get();
    }

    // ------------------------------------------------------------------
    // Submission (any thread)
    // ------------------------------------------------------------------

    /**
     * A queued request plus the future used to answer the caller.
     */
    public static final class Request {

        private final JsonObject payload;
        private final long submittedAtMillis;
        private final CompletableFuture<JsonObject> future = new CompletableFuture<JsonObject>();
        private volatile boolean cancelled;

        private Request(JsonObject payload) {
            this.payload = payload;
            this.submittedAtMillis = System.currentTimeMillis();
        }

        /**
         * @return the raw request document
         */
        public JsonObject getPayload() {
            return payload;
        }

        /**
         * @return the epoch millis at which the request was queued
         */
        public long getSubmittedAtMillis() {
            return submittedAtMillis;
        }

        /**
         * Waits for the response produced on the client thread.
         *
         * @param timeoutMillis maximum wait
         * @return the response document
         * @throws TimeoutException when the client thread did not answer in time
         * @throws ExecutionException when the producer failed
         * @throws InterruptedException when the waiting thread is interrupted
         */
        public JsonObject await(long timeoutMillis) throws TimeoutException, ExecutionException, InterruptedException {
            if (timeoutMillis <= 0L) {
                return future.get();
            }
            return future.get(timeoutMillis, TimeUnit.MILLISECONDS);
        }

        /**
         * Marks the request as cancelled so the client thread skips it if it has not started yet.
         *
         * @return {@code true} when the request was still pending
         */
        public boolean cancel() {
            cancelled = true;
            return future.cancel(false);
        }

        /**
         * @return {@code true} when the caller gave up on the request
         */
        public boolean isCancelled() {
            return cancelled || future.isCancelled();
        }

        private void complete(JsonObject response) {
            future.complete(response);
        }
    }

    /**
     * Enqueues a request for execution on the client thread.
     *
     * @param request raw request document, must not be {@code null}
     * @return the pending request or {@code null} when the queue is saturated
     */
    public Request submit(JsonObject request) {
        if (request == null) {
            return null;
        }
        if (pendingCount.incrementAndGet() > MAX_PENDING_REQUESTS) {
            pendingCount.decrementAndGet();
            return null;
        }
        Request queued = new Request(request);
        pending.add(queued);
        return queued;
    }

    // ------------------------------------------------------------------
    // Client thread execution
    // ------------------------------------------------------------------

    /**
     * Executes queued requests and advances the active action. Must be called from
     * {@code TickEvent.ClientTickEvent} ({@code Phase.START}) only.
     *
     * @return the new monotonic tick value
     */
    public long tick() {
        long tick = tickCounter.incrementAndGet();

        // 1.1.0 anti deadlock: a request whose caller already gave up (AiRequestRouter timeout / interruption) must
        // never keep the single action slot pinned. Drop the action synchronously before anything else runs in this
        // tick, including queue processing and action advancement.
        discardCancelledActive();

        int budget = MAX_REQUESTS_PER_TICK;
        Request request;
        while (budget-- > 0 && (request = pending.poll()) != null) {
            pendingCount.decrementAndGet();
            if (request.isCancelled()) {
                continue;
            }
            try {
                handle(request, tick);
            } catch (Throwable throwable) {
                request.complete(
                        BridgeJson.errorResponse(
                                reqIdOf(request.getPayload()),
                                context.isPaused(),
                                context.getPauseReason(),
                                ERROR_EXECUTION_ERROR,
                                "unhandled bridge error: " + throwable));
            }
        }

        advanceActiveAction();
        return tick;
    }

    /**
     * Drops every queued request, answering each of them with {@code ACTION_ABORTED}. Called by
     * {@code AiStateController.triggerPause(...)}.
     *
     * @param detail abort detail forwarded to the waiting callers
     */
    public void clearPending(String detail) {
        Request request;
        while ((request = pending.poll()) != null) {
            pendingCount.decrementAndGet();
            if (!request.isCancelled()) {
                request.complete(
                        BridgeJson.errorResponse(
                                reqIdOf(request.getPayload()),
                                context.isPaused(),
                                context.getPauseReason(),
                                ERROR_ACTION_ABORTED,
                                detail == null ? "bridge paused" : detail));
            }
        }
    }

    /**
     * Aborts the currently running action (if any) with {@code ACTION_ABORTED}.
     *
     * @param detail abort detail forwarded to the waiting caller
     */
    public void abortActiveAction(String detail) {
        abortActive(ERROR_ACTION_ABORTED, detail == null ? "bridge paused" : detail);
    }

    // ------------------------------------------------------------------
    // Internals
    // ------------------------------------------------------------------

    private void handle(Request request, long tick) {
        JsonObject payload = request.getPayload();
        String reqId = reqIdOf(payload);
        boolean paused = context.isPaused();
        PauseReason reason = context.getPauseReason();

        String type = BridgeJson.getString(payload, "type", BridgeJson.TYPE_REQUEST);
        if (!BridgeJson.TYPE_REQUEST.equals(type)) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            paused,
                            reason,
                            ERROR_INVALID_REQUEST,
                            "unsupported message type: " + type));
            return;
        }
        if (reqId.isEmpty()) {
            request.complete(
                    BridgeJson.errorResponse(reqId, paused, reason, ERROR_INVALID_REQUEST, "reqId is required"));
            return;
        }

        String command = BridgeJson.getString(payload, "cmd", "");
        if (CMD_PING.equals(command)) {
            handlePing(request, reqId, tick);
        } else if (CMD_GET_STATE.equals(command)) {
            handleGetState(request, reqId, tick, BridgeJson.getObject(payload, "params"));
        } else if (CMD_GET_QUESTS.equals(command)) {
            handleGetQuests(request, reqId, tick);
        } else if (CMD_GET_RECIPES.equals(command)) {
            handleGetRecipes(request, reqId, tick, BridgeJson.getObject(payload, "params"));
        } else if (CMD_GET_INTRO.equals(command)) {
            handleGetIntro(request, reqId, tick);
        } else if (CMD_GET_CHAT.equals(command)) {
            handleGetChat(request, reqId, tick, BridgeJson.getObject(payload, "params"));
        } else if (CMD_GET_WAKEWORDS.equals(command)) {
            handleGetWakewords(request, reqId, tick);
        } else if (CMD_MANAGE_WAKEWORDS.equals(command)) {
            handleManageWakewords(request, reqId, tick, BridgeJson.getObject(payload, "params"));
        } else if (CMD_GET_TRIGGERS.equals(command)) {
            handleGetTriggers(request, reqId, tick, BridgeJson.getObject(payload, "params"));
        } else if (CMD_ACK_TRIGGERS.equals(command)) {
            handleAckTriggers(request, reqId, tick, BridgeJson.getObject(payload, "params"));
        } else if (CMD_SET_PAUSED.equals(command)) {
            handleSetPaused(request, reqId, payload);
        } else if (CMD_ACTION.equals(command)) {
            handleAction(request, reqId, payload, tick);
        } else if (command.isEmpty()) {
            request.complete(
                    BridgeJson.errorResponse(reqId, paused, reason, ERROR_INVALID_REQUEST, "cmd is required"));
        } else {
            request.complete(
                    BridgeJson.errorResponse(reqId, paused, reason, ERROR_UNKNOWN_COMMAND, "unknown cmd: " + command));
        }
    }

    private void handlePing(Request request, String reqId, long tick) {
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data = BridgeJson.object();
        data.addProperty("tick", tick);
        data.addProperty("inWorld", context.isInWorld());
        data.addProperty("paused", context.isPaused());
        data.addProperty("pauseReason", context.getPauseReason().name());
        data.addProperty("activeAction", getActiveActionName());
        data.addProperty("pendingRequests", getPendingCount());
        response.add("data", data);
        request.complete(response);
    }

    private void handleGetState(Request request, String reqId, long tick, JsonObject params) {
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject snapshot;
        try {
            // 1.1.0: the optional params let the caller widen / narrow the nearby block scan (radius / maxBlocks)
            snapshot = context.buildStateSnapshot(tick, params);
        } catch (Throwable throwable) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_EXECUTION_ERROR,
                            "failed to scan client state: " + throwable));
            return;
        }
        if (snapshot == null) {
            snapshot = BridgeJson.object();
        }
        snapshot.addProperty("tick", tick);
        snapshot.addProperty("paused", context.isPaused());
        snapshot.addProperty("pauseReason", context.getPauseReason().name());
        response.add("data", snapshot);
        request.complete(response);
    }

    /**
     * Answers the read only {@code get_quests} command (1.1.0). Like {@code ping} / {@code get_state} it is accepted
     * while the bridge is paused, because reading BetterQuesting progress never mutates the game.
     *
     * @param request pending request
     * @param reqId request identifier echoed back
     * @param tick current monotonic client tick
     */
    private void handleGetQuests(Request request, String reqId, long tick) {
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data;
        try {
            data = context.buildQuestProgress();
        } catch (Throwable throwable) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_EXECUTION_ERROR,
                            "failed to scan quest progress: " + throwable));
            return;
        }
        if (data == null) {
            data = BridgeJson.object();
            data.addProperty("available", false);
            data.add("quests", BridgeJson.array());
        }
        data.addProperty("tick", tick);
        data.addProperty("paused", context.isPaused());
        data.addProperty("pauseReason", context.getPauseReason().name());
        response.add("data", data);
        request.complete(response);
    }

    private void handleGetRecipes(Request request, String reqId, long tick, JsonObject params) {
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data;
        try {
            data = context.queryRecipes(params == null ? BridgeJson.object() : params);
        } catch (Throwable throwable) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_EXECUTION_ERROR,
                            "failed to query recipes: " + throwable));
            return;
        }
        if (data == null) {
            data = BridgeJson.object();
            data.addProperty("available", false);
            data.add("recipes", BridgeJson.array());
        }
        data.addProperty("tick", tick);
        data.addProperty("paused", context.isPaused());
        data.addProperty("pauseReason", context.getPauseReason().name());
        response.add("data", data);
        request.complete(response);
    }

    private void handleGetIntro(Request request, String reqId, long tick) {
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data = context.buildIntroDocument();
        if (data == null) {
            data = BridgeIntroDocument.buildIntroJson(17710, WakewordConfigStore.DEFAULT_WAKEWORDS);
        }
        data.addProperty("tick", tick);
        response.add("data", data);
        request.complete(response);
    }

    private void handleGetChat(Request request, String reqId, long tick, JsonObject params) {
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data = context.getChatHistoryJson(params == null ? BridgeJson.object() : params);
        if (data == null) {
            data = BridgeJson.object();
            data.addProperty("count", 0);
            data.add("messages", BridgeJson.array());
        }
        data.addProperty("tick", tick);
        response.add("data", data);
        request.complete(response);
    }

    private void handleGetWakewords(Request request, String reqId, long tick) {
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data = context.getWakewordsJson();
        if (data == null) {
            data = BridgeJson.object();
            data.addProperty("count", 0);
            data.add("wakewords", BridgeJson.array());
        }
        data.addProperty("tick", tick);
        response.add("data", data);
        request.complete(response);
    }

    private void handleManageWakewords(Request request, String reqId, long tick, JsonObject params) {
        try {
            JsonObject data = context.manageWakewordsJson(params == null ? BridgeJson.object() : params);
            if (data == null) {
                data = BridgeJson.object();
            }
            data.addProperty("tick", tick);
            JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
            response.add("data", data);
            request.complete(response);
        } catch (IllegalArgumentException invalid) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_INVALID_REQUEST,
                            describe(invalid, CMD_MANAGE_WAKEWORDS)));
        } catch (Throwable throwable) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_EXECUTION_ERROR,
                            "manage_wakewords failed: " + throwable));
        }
    }

    private void handleGetTriggers(Request request, String reqId, long tick, JsonObject params) {
        boolean ack = BridgeJson.getBoolean(params, "ack", false);
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data = ack ? context.ackTriggersJson(null) : context.getTriggersJson();
        if (data == null) {
            data = BridgeJson.object();
            data.addProperty("count", 0);
            data.add("triggers", BridgeJson.array());
        }
        data.addProperty("tick", tick);
        response.add("data", data);
        request.complete(response);
    }

    private void handleAckTriggers(Request request, String reqId, long tick, JsonObject params) {
        Long upToId = null;
        if (params != null && params.has("upToId") && !params.get("upToId").isJsonNull()) {
            upToId = Long.valueOf(BridgeJson.getLong(params, "upToId", 0L));
        }
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data = context.ackTriggersJson(upToId);
        if (data == null) {
            data = BridgeJson.object();
            data.addProperty("count", 0);
            data.add("triggers", BridgeJson.array());
        }
        data.addProperty("tick", tick);
        response.add("data", data);
        request.complete(response);
    }

    private void handleSetPaused(Request request, String reqId, JsonObject payload) {
        JsonObject params = BridgeJson.getObject(payload, "params");
        if (params == null || !params.has("paused") || !params.get("paused").isJsonPrimitive()) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_INVALID_REQUEST,
                            "params.paused (boolean) is required"));
            return;
        }
        boolean wanted;
        try {
            wanted = params.get("paused").getAsBoolean();
        } catch (RuntimeException runtimeException) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_INVALID_REQUEST,
                            "params.paused must be a boolean"));
            return;
        }
        String failure = context.applyPauseRequest(wanted);
        if (failure != null) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_EXECUTION_ERROR,
                            failure));
            return;
        }
        JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
        JsonObject data = BridgeJson.object();
        data.addProperty("paused", context.isPaused());
        data.addProperty("pauseReason", context.getPauseReason().name());
        data.addProperty("inWorld", context.isInWorld());
        response.add("data", data);
        request.complete(response);
    }

    private void handleAction(Request request, String reqId, JsonObject payload, long tick) {
        // 1.1.0: never queue a new action behind a slot that is only still occupied because its caller gave up
        discardCancelledActive();

        String actionName = BridgeJson.getString(payload, "action", "");
        if (actionName.isEmpty()) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_INVALID_REQUEST,
                            "action is required"));
            return;
        }

        // stop_all is a query-like safety command: always accepted.
        if (ACTION_STOP_ALL.equals(actionName)) {
            clearPending("stop_all");
            abortActive(ERROR_ACTION_ABORTED, "stop_all");
            context.stopAll();
            JsonObject response = BridgeJson.response(reqId, true, context.isPaused(), context.getPauseReason());
            JsonObject data = BridgeJson.object();
            data.addProperty("stopped", true);
            response.add("data", data);
            request.complete(response);
            return;
        }

        // 1.2.0: screenshot is strictly read-only (captures the OpenGL framebuffer to PNG) so it is allowed while
        // paused and even on menu / disconnect screens.
        boolean readOnlyAction = ACTION_SCREENSHOT.equals(actionName);
        if (!readOnlyAction) {
            // No world beats "paused": pressing F8 can never help while no world / player is loaded, so the caller gets
            // the actionable NOT_IN_WORLD diagnostic instead of an AI_PAUSED rejection.
            if (!context.isInWorld()) {
                request.complete(
                        BridgeJson.errorResponse(
                                reqId,
                                context.isPaused(),
                                context.getPauseReason(),
                                ERROR_NOT_IN_WORLD,
                                "no world / player is loaded"));
                return;
            }
            if (context.isPaused()) {
                request.complete(
                        BridgeJson.errorResponse(
                                reqId,
                                true,
                                context.getPauseReason(),
                                ERROR_AI_PAUSED,
                                "bridge is paused (" + context.getPauseReason().name() + "); press F8 to take over"));
                return;
            }
        }
        JsonObject params = BridgeJson.getObject(payload, "params");
        if (params == null) {
            params = BridgeJson.object();
        }

        if (this.activeAction != null) {
            if (BridgeJson.getBoolean(params, "preempt", false)) {
                // 1.1.0: a caller that explicitly asks for preemption may take the slot over. The old action is
                // aborted safely (its implementation releases every simulated key and resets block breaking) and its
                // caller is answered with ACTION_ABORTED, so the slot never stays occupied.
                abortActive(ERROR_ACTION_ABORTED, "preempted by " + actionName);
            } else {
                request.complete(
                        BridgeJson.errorResponse(
                                reqId,
                                context.isPaused(),
                                context.getPauseReason(),
                                ERROR_EXECUTION_ERROR,
                                "another action is still running: " + this.activeAction.name()));
                return;
            }
        }

        ITickAction action;
        try {
            action = context.createAction(actionName, params);
        } catch (ActionFailureException failure) {
            // §5.1: an ActionFailureException raised while building the action keeps its own protocol error code.
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            failure.getErrorCode(),
                            describe(failure, actionName)));
            return;
        } catch (IllegalArgumentException invalidParameters) {
            // §5.1: parameter parsing is expressed with IllegalArgumentException -> INVALID_REQUEST.
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_INVALID_REQUEST,
                            describe(invalidParameters, actionName)));
            return;
        }
        if (action == null) {
            request.complete(
                    BridgeJson.errorResponse(
                            reqId,
                            context.isPaused(),
                            context.getPauseReason(),
                            ERROR_EXECUTION_ERROR,
                            "action is not implemented: " + actionName));
            return;
        }
        this.activeAction = action;
        this.activeRequest = request;
        this.activeStartTick = tick;
    }

    private void advanceActiveAction() {
        // 1.1.0: if the caller of the running action already cancelled its request (transport timeout), drop the
        // action before it is advanced again. context.stopAll() resets block removing and releases every simulated key.
        if (discardCancelledActive()) {
            return;
        }
        ITickAction action = this.activeAction;
        if (action == null) {
            return;
        }
        long currentTick = tickCounter.get();
        if (currentTick <= this.activeStartTick) {
            // the action was created during this very tick: it is advanced starting with the next tick
            return;
        }
        boolean readOnlyAction = ACTION_SCREENSHOT.equals(action.name());
        if (!readOnlyAction) {
            if (context.isPaused()) {
                abortActive(ERROR_AI_PAUSED, "bridge paused before the action finished");
                return;
            }
            if (!context.isInWorld()) {
                abortActive(ERROR_NOT_IN_WORLD, "player or world disappeared");
                return;
            }
        }
        boolean finished;
        try {
            finished = action.tick();
        } catch (ActionFailureException failure) {
            // §5.1: multi tick failures (e.g. mine_block reached maxTicks) keep their protocol error code.
            abortActive(failure.getErrorCode(), describe(failure, action.name()));
            return;
        } catch (Throwable throwable) {
            abortActive(ERROR_EXECUTION_ERROR, "action threw: " + throwable);
            return;
        }
        if (finished) {
            JsonObject data = action.resultData();
            finishActive(data);
        }
    }

    /**
     * @param throwable failure raised by the action layer
     * @param actionName wire name of the action
     * @return a non empty detail message
     */
    private static String describe(Throwable throwable, String actionName) {
        String message = throwable.getMessage();
        if (message != null && !message.trim().isEmpty()) {
            return message;
        }
        return actionName + " failed: " + throwable.getClass().getSimpleName();
    }

    private void finishActive(JsonObject data) {
        Request request = this.activeRequest;
        this.activeAction = null;
        this.activeRequest = null;
        this.activeStartTick = -1L;
        if (request == null || request.isCancelled()) {
            return;
        }
        JsonObject response = BridgeJson.response(reqIdOf(request.getPayload()), true, context.isPaused(),
                context.getPauseReason());
        response.add("data", data == null ? BridgeJson.object() : data);
        request.complete(response);
    }

    private void abortActive(String errorCode, String detail) {
        ITickAction action = this.activeAction;
        Request request = this.activeRequest;
        this.activeAction = null;
        this.activeRequest = null;
        this.activeStartTick = -1L;
        if (action != null) {
            try {
                action.abort(detail);
            } catch (Throwable ignored) {
                // best effort only
            }
        }
        if (request == null || request.isCancelled()) {
            return;
        }
        request.complete(
                BridgeJson.errorResponse(
                        reqIdOf(request.getPayload()),
                        context.isPaused(),
                        context.getPauseReason(),
                        errorCode,
                        detail));
    }

    /**
     * Drops the active action when the request that started it has been cancelled by its caller (1.1.0).
     *
     * <p>
     * This is the root fix of the {@code "timeout occupies the slot"} deadlock: {@link com.gtnh.aibridge.server.AiRequestRouter}
     * cancels a request when its transport timeout expires, but the multi tick action kept running and
     * {@code activeAction} stayed non {@code null}, so every later {@code action} request was rejected with
     * {@code "another action is still running"} forever. The cancellation is now observed on the client thread and the
     * action is torn down synchronously: the slot is cleared first, then {@link ITickAction#abort(String)} runs (it
     * resets block removing and the simulated keys of the concrete action) and finally {@link Context#stopAll()} runs
     * the global cleanup ({@code playerController.resetBlockRemoving()} plus releasing every simulated key binding).
     * </p>
     *
     * @return {@code true} when an abandoned action was discarded
     */
    private boolean discardCancelledActive() {
        Request request = this.activeRequest;
        if (request == null || !request.isCancelled()) {
            return false;
        }
        ITickAction action = this.activeAction;
        // 1) clear the slot first so no later code path can observe a lingering action
        this.activeAction = null;
        this.activeRequest = null;
        this.activeStartTick = -1L;
        // 2) let the action clean up its own in-progress state (block breaking, held keys, sneak, ...)
        if (action != null) {
            try {
                action.abort("request was cancelled by the caller (timeout / interrupted)");
            } catch (Throwable ignored) {
                // best effort only: the global cleanup below still runs
            }
        }
        // 3) global safety cleanup: resetBlockRemoving() + release every simulated key binding
        try {
            context.stopAll();
        } catch (Throwable ignored) {
            // never let a safety cleanup break the tick loop
        }
        return true;
    }

    private static String reqIdOf(JsonObject payload) {
        return BridgeJson.getString(payload, "reqId", "");
    }
}
