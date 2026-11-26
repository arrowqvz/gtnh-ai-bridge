package com.gtnh.aibridge.server;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import org.junit.Test;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;
import com.gtnh.aibridge.core.MainThreadTaskQueue;
import com.gtnh.aibridge.core.PauseReason;

/**
 * Tests for {@link AiRequestRouter}: a request is answered once the client tick loop runs, and a request that nobody
 * ever executes fails with {@code ACTION_TIMEOUT} instead of hanging the Netty thread forever.
 */
public class AiRequestRouterTest {

    @Test
    public void unansweredRequestTimesOut() {
        MainThreadTaskQueue queue = new MainThreadTaskQueue(new NoopContext());
        AiRequestRouter router = new AiRequestRouter(queue, 100L);

        long startedAt = System.currentTimeMillis();
        JsonObject response = router.execute(pingRequest("timeout-1"));
        long elapsed = System.currentTimeMillis() - startedAt;

        assertFalse(BridgeJson.getBoolean(response, "ok", true));
        assertEquals(
                MainThreadTaskQueue.ERROR_ACTION_TIMEOUT,
                BridgeJson.getString(BridgeJson.getObject(response, "error"), "code", null));
        assertEquals("timeout-1", BridgeJson.getString(response, "reqId", null));
        assertTrue("the router should give up quickly, took " + elapsed + " ms", elapsed < 5000L);
    }

    @Test
    public void requestIsAnsweredFromTheClientTickLoop() throws Exception {
        MainThreadTaskQueue queue = new MainThreadTaskQueue(new NoopContext());
        AiRequestRouter router = new AiRequestRouter(queue, 5000L);

        final CountDownLatch stopped = new CountDownLatch(1);
        Thread clientThread = new Thread(new Runnable() {

            @Override
            public void run() {
                while (stopped.getCount() > 0L) {
                    queue.tick();
                    try {
                        Thread.sleep(5L);
                    } catch (InterruptedException interruptedException) {
                        Thread.currentThread().interrupt();
                        return;
                    }
                }
            }
        }, "fake-client-tick-loop");
        clientThread.setDaemon(true);
        clientThread.start();
        try {
            JsonObject response = router.execute(pingRequest("live-1"));
            assertTrue(BridgeJson.getBoolean(response, "ok", false));
            assertEquals("live-1", BridgeJson.getString(response, "reqId", null));
            JsonObject data = BridgeJson.getObject(response, "data");
            assertTrue(BridgeJson.getLong(data, "tick", -1L) >= 1L);
        } finally {
            stopped.countDown();
            clientThread.join(TimeUnit.SECONDS.toMillis(5L));
        }
    }

    private static JsonObject pingRequest(String reqId) {
        JsonObject request = BridgeJson.object();
        request.addProperty("type", "request");
        request.addProperty("reqId", reqId);
        request.addProperty("cmd", MainThreadTaskQueue.CMD_PING);
        return request;
    }

    /** Minimal paused context; nothing is in world and no action is implemented. */
    private static final class NoopContext implements MainThreadTaskQueue.Context {

        @Override
        public boolean isInWorld() {
            return false;
        }

        @Override
        public boolean isPaused() {
            return true;
        }

        @Override
        public PauseReason getPauseReason() {
            return PauseReason.INITIAL_SAFE_DEFAULT;
        }

        @Override
        public JsonObject buildStateSnapshot(long tick) {
            JsonObject snapshot = BridgeJson.object();
            snapshot.addProperty("inWorld", false);
            snapshot.addProperty("tick", tick);
            snapshot.addProperty("paused", true);
            snapshot.addProperty("pauseReason", PauseReason.INITIAL_SAFE_DEFAULT.name());
            return snapshot;
        }

        @Override
        public String applyPauseRequest(boolean paused) {
            return "not supported in this test";
        }

        @Override
        public void stopAll() {
            // nothing to stop
        }

        @Override
        public ITickAction createAction(String actionName, JsonObject params) {
            return null;
        }
    }
}
