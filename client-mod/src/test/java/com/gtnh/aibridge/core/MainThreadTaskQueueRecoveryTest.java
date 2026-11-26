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
 * 1.1.0 regression tests for the {@code "timeout occupies the slot"} deadlock and for the extended read only commands.
 *
 * <ul>
 * <li>A request cancelled by its caller ({@code AiRequestRouter} timeout / interruption) must be dropped from the
 * single action slot on the next client tick: the action is aborted, {@code Context.stopAll()} runs (block removing +
 * every simulated key released) and the slot is free again.</li>
 * <li>An explicit {@code params.preempt = true} request may abort the running action and take the slot over, while a
 * plain request is still rejected while another action runs.</li>
 * <li>{@code get_state} forwards the optional {@code params} (radius / maxBlocks) to
 * {@link MainThreadTaskQueue.Context#buildStateSnapshot(long, JsonObject)}.</li>
 * <li>{@code get_quests} is a read only command and is answered while paused.</li>
 * </ul>
 */
public class MainThreadTaskQueueRecoveryTest {

    private RecoveryContext context;
    private MainThreadTaskQueue queue;

    @Before
    public void setUp() {
        context = new RecoveryContext();
        queue = new MainThreadTaskQueue(context);
        context.paused = false;
        context.pauseReason = PauseReason.NONE;
        context.inWorld = true;
    }

    // ------------------------------------------------------------------
    // cancelled request must not pin the slot
    // ------------------------------------------------------------------

    @Test
    public void cancelledRequestIsDroppedOnTheNextTick() throws Exception {
        FakeAction action = new FakeAction("mine_block", 100);
        context.nextAction = action;

        MainThreadTaskQueue.Request request = queue.submit(actionRequest("mine_block", null));
        queue.tick();
        queue.tick();
        assertEquals(1, action.tickCalls);
        assertEquals("mine_block", queue.getActiveActionName());

        // the transport of the caller gave up: AiRequestRouter cancels the pending request
        assertTrue(request.cancel());

        queue.tick();

        assertNull("a cancelled request must never leave an active action behind", queue.getActiveActionName());
        assertEquals("the abandoned action must be aborted", 1, action.abortCalls);
        assertEquals("the global cleanup must run", 1, context.stopAllCalls);
        assertEquals("the abandoned action must not be advanced again", 1, action.tickCalls);
    }

    @Test
    public void aNewActionIsAcceptedAfterTheAbandonedOneWasDropped() throws Exception {
        FakeAction abandoned = new FakeAction("mine_block", 100);
        context.nextAction = abandoned;
        MainThreadTaskQueue.Request first = queue.submit(actionRequest("mine_block", null));
        queue.tick();
        queue.tick();
        first.cancel();
        queue.tick();
        assertNull(queue.getActiveActionName());

        FakeAction next = new FakeAction("look_at", 1);
        context.nextAction = next;
        MainThreadTaskQueue.Request second = queue.submit(actionRequest("look_at", null));
        queue.tick();
        assertEquals("look_at", queue.getActiveActionName());
        queue.tick();

        JsonObject response = second.await(0L);
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertEquals(1, next.completedCalls);
    }

    @Test
    public void cancelledRequestIsDroppedEvenWhenThatTickAlsoQueuesARequest() throws Exception {
        FakeAction abandoned = new FakeAction("mine_block", 100);
        context.nextAction = abandoned;
        MainThreadTaskQueue.Request first = queue.submit(actionRequest("mine_block", null));
        queue.tick();
        queue.tick();
        first.cancel();

        // the same tick handles the new request: the cancelled slot must already be free
        FakeAction next = new FakeAction("look_at", 1);
        context.nextAction = next;
        MainThreadTaskQueue.Request second = queue.submit(actionRequest("look_at", null));
        queue.tick();
        queue.tick();

        JsonObject response = second.await(0L);
        assertTrue("the new request must have been accepted", BridgeJson.getBoolean(response, "ok", false));
        assertEquals(1, abandoned.abortCalls);
        assertEquals(1, next.completedCalls);
    }

    // ------------------------------------------------------------------
    // preemption
    // ------------------------------------------------------------------

    @Test
    public void preemptAbortsTheRunningActionAndAcceptsTheNewOne() throws Exception {
        FakeAction running = new FakeAction("mine_block", 100);
        context.nextAction = running;
        MainThreadTaskQueue.Request first = queue.submit(actionRequest("mine_block", null));
        queue.tick();
        queue.tick();
        assertEquals(1, running.tickCalls);

        JsonObject params = BridgeJson.object();
        params.addProperty("preempt", true);
        FakeAction replacement = new FakeAction("look_at", 1);
        context.nextAction = replacement;
        MainThreadTaskQueue.Request second = queue.submit(actionRequest("look_at", params));
        queue.tick();

        assertEquals("the old action must be aborted", 1, running.abortCalls);
        JsonObject firstResponse = first.await(0L);
        assertFalse(BridgeJson.getBoolean(firstResponse, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_ACTION_ABORTED,
                BridgeJson.getString(BridgeJson.getObject(firstResponse, "error"), "code", null));
        assertEquals("look_at", queue.getActiveActionName());

        queue.tick();
        assertTrue(BridgeJson.getBoolean(second.await(0L), "ok", false));
        assertEquals(1, replacement.completedCalls);
    }

    @Test
    public void withoutPreemptARunningActionStillRejectsTheNewRequest() throws Exception {
        FakeAction running = new FakeAction("mine_block", 100);
        context.nextAction = running;
        queue.submit(actionRequest("mine_block", null));
        queue.tick();
        queue.tick();

        JsonObject response = run(actionRequest("look_at", null));
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
        assertEquals("mine_block", queue.getActiveActionName());
        assertEquals(0, running.abortCalls);
    }

    @Test
    public void preemptIsIgnoredWhenNothingRuns() throws Exception {
        JsonObject params = BridgeJson.object();
        params.addProperty("preempt", true);
        FakeAction action = new FakeAction("look_at", 1);
        context.nextAction = action;

        queue.submit(actionRequest("look_at", params));
        queue.tick();
        assertEquals("look_at", queue.getActiveActionName());
        queue.tick();
        assertNull(queue.getActiveActionName());
        assertEquals(0, action.abortCalls);
    }

    // ------------------------------------------------------------------
    // get_state params (1.1.0)
    // ------------------------------------------------------------------

    @Test
    public void getStateForwardsTheOptionalParams() throws Exception {
        JsonObject params = BridgeJson.object();
        params.addProperty("radius", 12);
        params.addProperty("maxBlocks", 99);

        JsonObject response = run("get_state", params);
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertNotNull(context.lastSnapshotParams);
        assertEquals(12, BridgeJson.getInt(context.lastSnapshotParams, "radius", -1));
        assertEquals(99, BridgeJson.getInt(context.lastSnapshotParams, "maxBlocks", -1));

        JsonObject data = BridgeJson.getObject(response, "data");
        assertNotNull(data);
        assertEquals(12L, BridgeJson.getLong(data, "radius", -1L));
        assertEquals(99L, BridgeJson.getLong(data, "maxBlocks", -1L));
    }

    @Test
    public void getStateWithoutParamsStillWorks() throws Exception {
        JsonObject response = run("get_state", null);
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertNull(context.lastSnapshotParams);
        assertEquals(8L, BridgeJson.getLong(BridgeJson.getObject(response, "data"), "radius", -1L));
    }

    @Test
    public void getStateFailureIsReportedAsExecutionError() throws Exception {
        context.snapshotFailure = new IllegalStateException("scan exploded");
        JsonObject response = run("get_state", null);
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    // ------------------------------------------------------------------
    // get_quests (1.1.0)
    // ------------------------------------------------------------------

    @Test
    public void getQuestsIsAnsweredWhilePaused() throws Exception {
        context.paused = true;
        context.pauseReason = PauseReason.USER_HOTKEY_F8;
        JsonObject response = run("get_quests", null);

        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        JsonObject data = BridgeJson.getObject(response, "data");
        assertNotNull(data);
        assertTrue(BridgeJson.getBoolean(data, "available", false));
        assertEquals(2L, BridgeJson.getLong(data, "questCount", -1L));
        JsonObject firstQuest = data.getAsJsonArray("quests").get(0).getAsJsonObject();
        assertEquals("q1", BridgeJson.getString(firstQuest, "id", null));
        assertTrue(BridgeJson.getBoolean(firstQuest, "isComplete", false));
        assertEquals(1L, BridgeJson.getLong(data, "tick", -1L));
        assertEquals(PauseReason.USER_HOTKEY_F8.name(), BridgeJson.getString(data, "pauseReason", null));
    }

    @Test
    public void getQuestsFallsBackToUnavailableWithoutAScanner() throws Exception {
        MainThreadTaskQueue plainQueue = new MainThreadTaskQueue(new PlainContext());
        MainThreadTaskQueue.Request request = plainQueue.submit(commandRequest("get_quests", null));
        plainQueue.tick();

        JsonObject response = request.await(0L);
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        JsonObject data = BridgeJson.getObject(response, "data");
        assertNotNull(data);
        assertFalse(BridgeJson.getBoolean(data, "available", true));
        assertEquals(0, data.getAsJsonArray("quests").size());
    }

    @Test
    public void getQuestsFailureIsReportedAsExecutionError() throws Exception {
        context.questFailure = new IllegalStateException("reflection exploded");
        JsonObject response = run("get_quests", null);
        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
    }

    // ------------------------------------------------------------------
    // screenshot read-only action (1.2.0)
    // ------------------------------------------------------------------

    @Test
    public void screenshotActionIsAcceptedAndCompletedWhilePausedAndOutsideWorld() throws Exception {
        context.paused = true;
        context.pauseReason = PauseReason.USER_HOTKEY_F8;
        context.inWorld = false;
        FakeAction shot = new FakeAction("screenshot", 2);
        context.nextAction = shot;

        MainThreadTaskQueue.Request req = queue.submit(actionRequest("screenshot", null));
        queue.tick();
        assertEquals("screenshot", queue.getActiveActionName());
        queue.tick();
        assertEquals(1, shot.tickCalls);
        queue.tick();
        assertEquals(2, shot.tickCalls);

        JsonObject response = req.await(0L);
        assertTrue(BridgeJson.getBoolean(response, "ok", false));
        assertTrue(BridgeJson.getBoolean(response, "paused", false));
        assertEquals(1, shot.completedCalls);
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private JsonObject run(String cmd, JsonObject params) throws Exception {
        MainThreadTaskQueue.Request request = queue.submit(commandRequest(cmd, params));
        queue.tick();
        return request.await(0L);
    }

    private JsonObject run(JsonObject request) throws Exception {
        MainThreadTaskQueue.Request queued = queue.submit(request);
        assertNotNull(queued);
        queue.tick();
        return queued.await(0L);
    }

    private static JsonObject commandRequest(String cmd, JsonObject params) {
        JsonObject request = BridgeJson.object();
        request.addProperty("type", "request");
        request.addProperty("reqId", "test-req");
        request.addProperty("cmd", cmd);
        if (params != null) {
            request.add("params", params);
        }
        return request;
    }

    private static JsonObject actionRequest(String action, JsonObject params) {
        JsonObject request = commandRequest(MainThreadTaskQueue.CMD_ACTION, params);
        request.addProperty("action", action);
        return request;
    }

    /** Context with a configurable action factory / snapshot builder. */
    private static final class RecoveryContext implements MainThreadTaskQueue.Context {

        private boolean inWorld;
        private boolean paused;
        private PauseReason pauseReason = PauseReason.NONE;
        private int stopAllCalls;
        private ITickAction nextAction;
        private JsonObject lastSnapshotParams;
        private RuntimeException snapshotFailure;
        private RuntimeException questFailure;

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
            return buildStateSnapshot(tick, null);
        }

        @Override
        public JsonObject buildStateSnapshot(long tick, JsonObject params) {
            if (snapshotFailure != null) {
                throw snapshotFailure;
            }
            lastSnapshotParams = params;
            JsonObject snapshot = BridgeJson.object();
            snapshot.addProperty("inWorld", inWorld);
            snapshot.addProperty("radius", params == null ? 8 : BridgeJson.getInt(params, "radius", 8));
            snapshot.addProperty("maxBlocks", params == null ? 64 : BridgeJson.getInt(params, "maxBlocks", 64));
            return snapshot;
        }

        @Override
        public JsonObject buildQuestProgress() {
            if (questFailure != null) {
                throw questFailure;
            }
            JsonObject progress = BridgeJson.object();
            progress.addProperty("available", true);
            progress.addProperty("questCount", 2);
            com.google.gson.JsonArray quests = BridgeJson.array();
            JsonObject first = BridgeJson.object();
            first.addProperty("id", "q1");
            first.addProperty("isComplete", true);
            quests.add(first);
            progress.add("quests", quests);
            return progress;
        }

        @Override
        public String applyPauseRequest(boolean wanted) {
            paused = wanted;
            return null;
        }

        @Override
        public void stopAll() {
            stopAllCalls++;
        }

        @Override
        public ITickAction createAction(String actionName, JsonObject params) {
            return nextAction;
        }
    }

    /** Context that only implements the mandatory methods (the 1.1.0 defaults must answer). */
    private static final class PlainContext implements MainThreadTaskQueue.Context {

        @Override
        public boolean isInWorld() {
            return true;
        }

        @Override
        public boolean isPaused() {
            return false;
        }

        @Override
        public PauseReason getPauseReason() {
            return PauseReason.NONE;
        }

        @Override
        public JsonObject buildStateSnapshot(long tick) {
            return BridgeJson.object();
        }

        @Override
        public String applyPauseRequest(boolean wanted) {
            return null;
        }

        @Override
        public void stopAll() {
            // no-op
        }

        @Override
        public ITickAction createAction(String actionName, JsonObject params) {
            return null;
        }
    }

    /** Fake multi tick action. */
    private static final class FakeAction implements ITickAction {

        private final String name;
        private final int requiredTicks;
        private int tickCalls;
        private int abortCalls;
        private int completedCalls;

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
