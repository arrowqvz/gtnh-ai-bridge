package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;

/**
 * Unit tests for the §5.1 error propagation rules of {@link MainThreadTaskQueue}.
 *
 * <ul>
 * <li>{@link ActionFailureException} thrown by {@code createAction} / {@code tick} keeps its protocol error code
 * ({@code INVALID_REQUEST}, {@code ACTION_TIMEOUT}, {@code EXECUTION_ERROR}, ...).</li>
 * <li>{@link IllegalArgumentException} thrown while parsing {@code params} becomes {@code INVALID_REQUEST}.</li>
 * <li>Any other {@link Throwable} still degrades to {@code EXECUTION_ERROR}.</li>
 * </ul>
 */
public class MainThreadTaskQueueErrorMappingTest {

    private ErrorContext context;
    private MainThreadTaskQueue queue;

    @Before
    public void setUp() {
        context = new ErrorContext();
        queue = new MainThreadTaskQueue(context);
        context.paused = false;
        context.pauseReason = PauseReason.NONE;
    }

    // ------------------------------------------------------------------
    // createAction failures
    // ------------------------------------------------------------------

    @Test
    public void actionFailureDuringCreationKeepsItsErrorCode() throws Exception {
        context.creationFailure = new ActionFailureException(ActionFailureException.ACTION_TIMEOUT, "too slow");
        JsonObject response = runAction("look_at");
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        JsonObject error = BridgeJson.getObject(response, "error");
        assertNotNull(error);
        assertEquals("ACTION_TIMEOUT", BridgeJson.getString(error, "code", null));
        assertEquals("too slow", BridgeJson.getString(error, "message", null));
        assertFalse(BridgeJson.getBoolean(response, "paused", true));
        assertEquals(PauseReason.NONE.name(), BridgeJson.getString(response, "pauseReason", null));
    }

    @Test
    public void invalidParametersDuringCreationMapToInvalidRequest() throws Exception {
        context.creationFailure = new IllegalArgumentException("params.slot is required");
        JsonObject response = runAction("select_hotbar");
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        JsonObject error = BridgeJson.getObject(response, "error");
        assertEquals(MainThreadTaskQueue.ERROR_INVALID_REQUEST, BridgeJson.getString(error, "code", null));
        assertEquals("params.slot is required", BridgeJson.getString(error, "message", null));
    }

    @Test
    public void unknownErrorCodeIsNormalisedToExecutionError() throws Exception {
        context.creationFailure = new ActionFailureException("SOMETHING_ELSE", "weird");
        JsonObject response = runAction("look_at");
        assertEquals(
                MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    @Test
    public void notInWorldCodeFromTheActionLayerIsForwarded() throws Exception {
        context.creationFailure = ActionFailureException.notInWorld("player disappeared");
        JsonObject response = runAction("mine_block");
        assertEquals(
                MainThreadTaskQueue.ERROR_NOT_IN_WORLD,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    @Test
    public void blockedActionKeepsTheQueueResponsive() throws Exception {
        context.creationFailure = ActionFailureException.invalidRequest("nope");
        assertFalse(BridgeJson.getBoolean(runAction("look_at"), "ok", true));
        assertNull(queue.getActiveActionName());
        assertEquals("look_at", context.lastCreated);

        // the next request must still be accepted and executed
        context.creationFailure = null;
        context.nextAction = new ImmediateAction("look_at");
        MainThreadTaskQueue.Request request = queue.submit(request("look_at"));
        queue.tick();
        assertEquals("look_at", queue.getActiveActionName());
        queue.tick();
        assertTrue(BridgeJson.getBoolean(request.await(0L), "ok", false));
        assertNull(queue.getActiveActionName());
    }

    // ------------------------------------------------------------------
    // tick failures
    // ------------------------------------------------------------------

    @Test
    public void actionFailureDuringTickKeepsItsErrorCode() throws Exception {
        ThrowingAction action = new ThrowingAction(
                "mine_block",
                2,
                new ActionFailureException(ActionFailureException.ACTION_TIMEOUT, "did not break within 3 ticks"));
        context.nextAction = action;
        MainThreadTaskQueue.Request request = queue.submit(request("mine_block"));
        queue.tick();
        queue.tick();
        queue.tick();

        JsonObject response = request.await(0L);
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        JsonObject error = BridgeJson.getObject(response, "error");
        assertEquals("ACTION_TIMEOUT", BridgeJson.getString(error, "code", null));
        assertEquals("did not break within 3 ticks", BridgeJson.getString(error, "message", null));
        assertEquals(1, action.abortCalls);
        assertNull(queue.getActiveActionName());
    }

    @Test
    public void illegalArgumentDuringTickMapsToExecutionError() throws Exception {
        context.nextAction = new ThrowingAction("look_at", 1, new IllegalArgumentException("bad state"));
        MainThreadTaskQueue.Request request = queue.submit(request("look_at"));
        queue.tick();
        queue.tick();

        assertEquals(
                MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                BridgeJson.getString(BridgeJson.getObject(request.await(0L), "error"), "code", null));
    }

    @Test
    public void unexpectedRuntimeExceptionDuringTickMapsToExecutionError() throws Exception {
        context.nextAction = new ThrowingAction("use_item", 1, new IllegalStateException("boom"));
        MainThreadTaskQueue.Request request = queue.submit(request("use_item"));
        queue.tick();
        queue.tick();

        JsonObject error = BridgeJson.getObject(request.await(0L), "error");
        assertEquals(MainThreadTaskQueue.ERROR_EXECUTION_ERROR, BridgeJson.getString(error, "code", null));
        assertTrue(BridgeJson.getString(error, "message", "").contains("action threw"));
    }

    // ------------------------------------------------------------------
    // ActionFailureException contract
    // ------------------------------------------------------------------

    @Test
    public void errorCodeNormalisationIsCaseInsensitiveAndSafe() {
        assertEquals(
                ActionFailureException.ACTION_TIMEOUT,
                ActionFailureException.normalizeErrorCode(" action_timeout "));
        assertEquals(
                ActionFailureException.INVALID_REQUEST,
                ActionFailureException.normalizeErrorCode("INVALID_REQUEST"));
        assertEquals(ActionFailureException.EXECUTION_ERROR, ActionFailureException.normalizeErrorCode(null));
        assertEquals(ActionFailureException.EXECUTION_ERROR, ActionFailureException.normalizeErrorCode("  "));
        assertEquals(ActionFailureException.EXECUTION_ERROR, ActionFailureException.normalizeErrorCode("NOPE"));
        assertEquals(
                ActionFailureException.EXECUTION_ERROR,
                new ActionFailureException(null, null).getErrorCode());
        assertEquals("", new ActionFailureException(null, null).getMessage());
    }

    @Test
    public void factoriesUseTheDocumentedCodes() {
        assertEquals(ActionFailureException.INVALID_REQUEST, ActionFailureException.invalidRequest("x").getErrorCode());
        assertEquals(ActionFailureException.ACTION_TIMEOUT, ActionFailureException.timeout("x").getErrorCode());
        assertEquals(ActionFailureException.EXECUTION_ERROR, ActionFailureException.executionError("x").getErrorCode());
        assertEquals(ActionFailureException.NOT_IN_WORLD, ActionFailureException.notInWorld("x").getErrorCode());
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private JsonObject runAction(String action) throws Exception {
        MainThreadTaskQueue.Request request = queue.submit(request(action));
        queue.tick();
        return request.await(0L);
    }

    private static JsonObject request(String action) {
        JsonObject request = BridgeJson.object();
        request.addProperty("type", "request");
        request.addProperty("reqId", "test-req");
        request.addProperty("cmd", "action");
        request.addProperty("action", action);
        return request;
    }

    /** Context whose action factory throws on demand. */
    private static final class ErrorContext implements MainThreadTaskQueue.Context {

        private boolean paused;
        private PauseReason pauseReason = PauseReason.NONE;
        private RuntimeException creationFailure;
        private ITickAction nextAction;
        private String lastCreated;

        @Override
        public boolean isInWorld() {
            return true;
        }

        @Override
        public boolean isPaused() {
            return paused;
        }

        @Override
        public PauseReason getPauseReason() {
            return pauseReason;
        }

        @Override
        public JsonObject buildStateSnapshot(long tick) {
            return BridgeJson.object();
        }

        @Override
        public String applyPauseRequest(boolean wanted) {
            paused = wanted;
            return null;
        }

        @Override
        public void stopAll() {
            // no-op
        }

        @Override
        public ITickAction createAction(String actionName, JsonObject params) {
            lastCreated = actionName;
            if (creationFailure != null) {
                throw creationFailure;
            }
            return nextAction;
        }
    }

    /** Multi tick action that throws on a configured tick. */
    private static final class ThrowingAction implements ITickAction {
        private final String name;
        private final int throwOnTick;
        private final RuntimeException failure;
        private int ticks;
        private int abortCalls;

        private ThrowingAction(String name, int throwOnTick, RuntimeException failure) {
            this.name = name;
            this.throwOnTick = throwOnTick;
            this.failure = failure;
        }

        @Override
        public String name() {
            return name;
        }

        @Override
        public boolean tick() {
            ticks++;
            if (ticks >= throwOnTick) {
                throw failure;
            }
            return false;
        }

        @Override
        public void abort(String reason) {
            abortCalls++;
        }

        @Override
        public JsonObject resultData() {
            return BridgeJson.object();
        }
    }

    /** Action that finishes on its first tick. */
    private static final class ImmediateAction implements ITickAction {

        private final String name;

        private ImmediateAction(String name) {
            this.name = name;
        }

        @Override
        public String name() {
            return name;
        }

        @Override
        public boolean tick() {
            return true;
        }

        @Override
        public void abort(String reason) {
            // no-op
        }

        @Override
        public JsonObject resultData() {
            JsonObject data = BridgeJson.object();
            data.addProperty("action", name);
            return data;
        }
    }
}
