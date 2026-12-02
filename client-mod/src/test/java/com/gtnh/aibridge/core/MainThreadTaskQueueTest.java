package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeoutException;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;

/**
 * Unit tests for the main thread task queue: monotonic tick counter, pause/world gating, {@code stop_all} handling,
 * single-tick action advancement and pause driven aborts.
 *
 * <p>
 * No Minecraft class is touched: the queue only talks to {@link MainThreadTaskQueue.Context}, which is faked here with
 * {@link FakeContext}.
 * </p>
 */
public class MainThreadTaskQueueTest {

    private FakeContext context;
    private MainThreadTaskQueue queue;

    @Before
    public void setUp() {
        context = new FakeContext();
        queue = new MainThreadTaskQueue(context);
    }

    // ------------------------------------------------------------------
    // tick counter
    // ------------------------------------------------------------------

    @Test
    public void tickCounterIsMonotonic() {
        assertEquals(0L, queue.getTick());
        assertEquals(1L, queue.tick());
        assertEquals(2L, queue.tick());
        assertEquals(3L, queue.tick());
        assertEquals(3L, queue.getTick());
    }

    // ------------------------------------------------------------------
    // read only commands are allowed while paused
    // ------------------------------------------------------------------

    @Test
    public void pingIsAnsweredWhilePaused() throws Exception {
        JsonObject response = run(request("ping", null, null));
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertTrue(BridgeJson.getBoolean(response, "paused", false));
        JsonObject data = BridgeJson.getObject(response, "data");
        assertNotNull(data);
        assertFalse(BridgeJson.getBoolean(data, "inWorld", true));
        assertEquals(1L, BridgeJson.getLong(data, "tick", -1L));
    }

    @Test
    public void getStateIsAnsweredWhilePaused() throws Exception {
        context.inWorld = true;
        JsonObject response = run(request("get_state", null, null));
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        JsonObject data = BridgeJson.getObject(response, "data");
        assertNotNull(data);
        assertTrue(BridgeJson.getBoolean(data, "inWorld", false));
        assertEquals(PauseReason.INITIAL_SAFE_DEFAULT.name(), BridgeJson.getString(data, "pauseReason", null));
        assertEquals(1L, BridgeJson.getLong(data, "tick", -1L));
    }

    @Test
    public void setPausedIsAnsweredWhilePaused() throws Exception {
        context.inWorld = true;
        JsonObject params = BridgeJson.object();
        params.addProperty("paused", false);
        JsonObject response = run(request("set_paused", null, params));
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertTrue(context.applyPauseCalls == 1);
        assertFalse(context.paused);
        assertFalse(BridgeJson.getBoolean(response, "paused", true));
    }

    @Test
    public void setPausedWithoutParamsIsInvalid() throws Exception {
        JsonObject response = run(request("set_paused", null, null));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_INVALID_REQUEST,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    @Test
    public void setPausedFailureIsReported() throws Exception {
        context.pauseFailure = "cannot resume: the player is dead";
        JsonObject params = BridgeJson.object();
        params.addProperty("paused", false);
        JsonObject response = run(request("set_paused", null, params));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        JsonObject error = BridgeJson.getObject(response, "error");
        assertEquals(MainThreadTaskQueue.ERROR_EXECUTION_ERROR, BridgeJson.getString(error, "code", null));
        assertEquals("cannot resume: the player is dead", BridgeJson.getString(error, "message", null));
    }

    // ------------------------------------------------------------------
    // mutating actions are gated
    // ------------------------------------------------------------------

    @Test
    public void actionIsRejectedWithAiPausedWhilePaused() throws Exception {
        context.inWorld = true;
        JsonObject response = run(request("action", "mine_block", null));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        JsonObject error = BridgeJson.getObject(response, "error");
        assertEquals(MainThreadTaskQueue.ERROR_AI_PAUSED, BridgeJson.getString(error, "code", null));
        assertNull(context.lastFactoryCall);
    }

    @Test
    public void actionOutsideAWorldIsRejectedWithNotInWorldEvenWhenPaused() throws Exception {
        JsonObject response = run(request("action", "mine_block", null));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_NOT_IN_WORLD,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    @Test
    public void actionIsRejectedWithNotInWorldWhenNotPausedButNoWorld() throws Exception {
        context.paused = false;
        context.pauseReason = PauseReason.NONE;
        context.inWorld = false;
        JsonObject response = run(request("action", "mine_block", null));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_NOT_IN_WORLD,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    @Test
    public void actionIsRejectedWhenTheFactoryDoesNotKnowIt() throws Exception {
        context.paused = false;
        context.pauseReason = PauseReason.NONE;
        context.inWorld = true;
        JsonObject response = run(request("action", "teleport", null));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    @Test
    public void stopAllIsAlwaysAccepted() throws Exception {
        JsonObject response = run(request("action", "stop_all", null));
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertEquals(1, context.stopAllCalls);
        assertTrue(BridgeJson.getBoolean(BridgeJson.getObject(response, "data"), "stopped", false));
    }

    @Test
    public void unknownCommandIsRejected() throws Exception {
        JsonObject response = run(request("teleport_me", null, null));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_UNKNOWN_COMMAND,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    @Test
    public void missingReqIdIsRejected() throws Exception {
        JsonObject request = BridgeJson.object();
        request.addProperty("type", "request");
        request.addProperty("cmd", "ping");
        JsonObject response = run(request);
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_INVALID_REQUEST,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    // ------------------------------------------------------------------
    // ITickAction handling
    // ------------------------------------------------------------------

    @Test
    public void actionIsAdvancedAtMostOncePerTick() throws Exception {
        context.paused = false;
        context.pauseReason = PauseReason.NONE;
        context.inWorld = true;
        FakeAction action = new FakeAction("look_at", 3);
        context.nextAction = action;

        MainThreadTaskQueue.Request req = queue.submit(request("action", "look_at", null));
        queue.tick();
        assertNull("action must not be advanced in the tick that started it", action.tickCalls == 0 ? null : "ticked");
        assertFalse(req.isCancelled());

        queue.tick();
        assertEquals(1, action.tickCalls);
        queue.tick();
        assertEquals(2, action.tickCalls);
        queue.tick();
        assertEquals(3, action.tickCalls);

        JsonObject response = req.await(0L);
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertEquals("look_at", BridgeJson.getString(BridgeJson.getObject(response, "data"), "action", null));
        assertEquals(1, action.completedCalls);
    }

    @Test
    public void pausingAbortsTheRunningAction() throws Exception {
        context.paused = false;
        context.pauseReason = PauseReason.NONE;
        context.inWorld = true;
        FakeAction action = new FakeAction("mine_block", 10);
        context.nextAction = action;

        MainThreadTaskQueue.Request req = queue.submit(request("action", "mine_block", null));
        queue.tick();
        queue.tick();
        assertEquals(1, action.tickCalls);

        context.paused = true;
        context.pauseReason = PauseReason.USER_HOTKEY_F8;
        queue.tick();

        JsonObject response = req.await(0L);
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_AI_PAUSED,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
        assertEquals(1, action.abortCalls);
        assertEquals("bridge paused before the action finished", action.lastAbortReason);
    }

    @Test
    public void clearPendingAnswersQueuedRequestsWithActionAborted() throws Exception {
        MainThreadTaskQueue.Request first = queue.submit(request("get_state", null, null));
        MainThreadTaskQueue.Request second = queue.submit(request("ping", null, null));
        assertEquals(2, queue.getPendingCount());

        queue.clearPending("bridge paused");

        assertEquals(0, queue.getPendingCount());
        assertEquals(
                MainThreadTaskQueue.ERROR_ACTION_ABORTED,
                BridgeJson.getString(BridgeJson.getObject(first.await(0L), "error"), "code", null));
        assertEquals(
                MainThreadTaskQueue.ERROR_ACTION_ABORTED,
                BridgeJson.getString(BridgeJson.getObject(second.await(0L), "error"), "code", null));
    }

    @Test
    public void cancelledRequestsAreSkipped() throws Exception {
        MainThreadTaskQueue.Request req = queue.submit(request("ping", null, null));
        assertTrue(req.cancel());
        queue.tick();
        assertNull(context.snapshotCalls == 0 ? null : "unexpected");
        try {
            req.await(10L);
            assertTrue("a cancelled request must not produce a response", false);
        } catch (java.util.concurrent.CancellationException expected) {
            // expected
        }
    }

    @Test
    public void queuedActionStartsInTheNextTick() throws Exception {
        context.paused = false;
        context.pauseReason = PauseReason.NONE;
        context.inWorld = true;
        FakeAction action = new FakeAction("select_hotbar", 1);
        context.nextAction = action;

        MainThreadTaskQueue.Request req = queue.submit(request("action", "select_hotbar", null));
        queue.tick();
        assertEquals(0, action.tickCalls);
        queue.tick();
        assertEquals(1, action.tickCalls);
        assertTrue(BridgeJson.getBoolean(req.await(0L), "ok", false));
    }

    @Test
    public void getTriggersAndAckTriggersWorkWhilePaused() throws Exception {
        context.triggerCount = 2;
        JsonObject getResp = run(request("get_triggers", null, null));
        assertTrue(BridgeJson.getBoolean(getResp, "ok", false));
        assertEquals(2, BridgeJson.getInt(BridgeJson.getObject(getResp, "data"), "count", -1));

        JsonObject ackResp = run(request("ack_triggers", null, null));
        assertTrue(BridgeJson.getBoolean(ackResp, "ok", false));
        assertEquals(0, BridgeJson.getInt(BridgeJson.getObject(ackResp, "data"), "count", -1));
        assertEquals(0, context.triggerCount);
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private JsonObject run(JsonObject request) throws InterruptedException, ExecutionException, TimeoutException {
        MainThreadTaskQueue.Request queued = queue.submit(request);
        assertNotNull("request should have been queued", queued);
        queue.tick();
        return queued.await(0L);
    }

    private static JsonObject request(String cmd, String action, JsonObject params) {
        JsonObject request = BridgeJson.object();
        request.addProperty("type", "request");
        request.addProperty("reqId", "test-req");
        request.addProperty("cmd", cmd);
        if (action != null) {
            request.addProperty("action", action);
        }
        if (params != null) {
            request.add("params", params);
        }
        return request;
    }

    /** Fake {@link MainThreadTaskQueue.Context}. */
    private static final class FakeContext implements MainThreadTaskQueue.Context {

        private boolean inWorld;
        private boolean paused = true;
        private PauseReason pauseReason = PauseReason.INITIAL_SAFE_DEFAULT;
        private int applyPauseCalls;
        private int stopAllCalls;
        private int snapshotCalls;
        private String pauseFailure;
        private String lastFactoryCall;
        private FakeAction nextAction;
        private int triggerCount;

        @Override
        public JsonObject getTriggersJson() {
            JsonObject doc = BridgeJson.object();
            doc.addProperty("count", triggerCount);
            doc.add("triggers", BridgeJson.array());
            return doc;
        }

        @Override
        public JsonObject ackTriggersJson(Long upToId) {
            triggerCount = 0;
            return getTriggersJson();
        }

        @Override
        public boolean isInWorld() {
            return inWorld;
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
            snapshotCalls++;
            JsonObject snapshot = BridgeJson.object();
            snapshot.addProperty("inWorld", inWorld);
            snapshot.addProperty("tick", tick);
            snapshot.addProperty("paused", paused);
            snapshot.addProperty("pauseReason", pauseReason.name());
            return snapshot;
        }

        @Override
        public String applyPauseRequest(boolean wanted) {
            applyPauseCalls++;
            if (pauseFailure != null) {
                return pauseFailure;
            }
            paused = wanted;
            pauseReason = wanted ? PauseReason.API_PAUSED : PauseReason.NONE;
            return null;
        }

        @Override
        public void stopAll() {
            stopAllCalls++;
        }

        @Override
        public ITickAction createAction(String actionName, JsonObject params) {
            lastFactoryCall = actionName;
            return nextAction;
        }
    }

    /** Fake multi tick action. */
    private static final class FakeAction implements ITickAction {

        private final String name;
        private final int requiredTicks;
        private int tickCalls;
        private int abortCalls;
        private int completedCalls;
        private String lastAbortReason;

        private FakeAction(String name, int requiredTicks) {
            this.name = name;
            this.requiredTicks = requiredTicks;
        }

        @Override
        public String name() {
            return name;
        }

        @Override
        public boolean tick() {
            tickCalls++;
            if (tickCalls >= requiredTicks) {
                completedCalls++;
                return true;
            }
            return false;
        }

        @Override
        public void abort(String reason) {
            abortCalls++;
            lastAbortReason = reason;
        }

        @Override
        public JsonObject resultData() {
            JsonObject data = BridgeJson.object();
            data.addProperty("action", name);
            data.addProperty("ticks", tickCalls);
            return data;
        }
    }
}
