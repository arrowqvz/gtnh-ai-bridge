package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

import java.io.File;
import java.nio.file.Files;
import java.util.List;

import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

/**
 * Unit tests for v1.4.0 Intro document, multi-wakeword config persistence, chat ring buffer, and task-queue commands.
 */
public class BridgeIntroAndChatTest {

    @Rule
    public final TemporaryFolder tmp = new TemporaryFolder();

    @Test
    public void wakewordStorePersistsUtf8AddRemoveAndSkipsBridgeSelfMessages() throws Exception {
        File configDir = tmp.newFolder("cfg");
        WakewordConfigStore store = new WakewordConfigStore();
        store.attachConfigFile(configDir);

        assertTrue(store.list().contains("@ai"));
        assertTrue(store.list().contains("gtnhai"));
        assertTrue(store.add("小助手"));
        assertFalse("duplicate must be ignored", store.add("小助手"));
        assertTrue(store.add("Antigravity"));

        List<String> matched = store.match("<Steve> 小助手 帮我看看 AE 缺什么材料");
        assertEquals(1, matched.size());
        assertEquals("小助手", matched.get(0));

        // Self bridge chat messages must NEVER trigger wakewords
        assertTrue(store.match("[GTNH-AI] Wakewords: @ai, gtnhai, 小助手").isEmpty());

        // Reload from disk in a fresh instance to verify UTF-8 persistence
        WakewordConfigStore reloaded = new WakewordConfigStore();
        reloaded.attachConfigFile(configDir);
        assertTrue(reloaded.list().contains("小助手"));
        assertTrue(reloaded.list().contains("Antigravity"));

        assertTrue(reloaded.remove("antigravity"));
        assertFalse(reloaded.list().contains("Antigravity"));
        File saved = new File(configDir, WakewordConfigStore.CONFIG_FILE_NAME);
        assertTrue(saved.isFile());
        String raw = new String(Files.readAllBytes(saved.toPath()), "UTF-8");
        assertTrue(raw.contains("小助手"));
    }

    @Test
    public void chatBufferStripsFormattingParsesSendersAndEnforcesRingCapacity() {
        WakewordConfigStore words = new WakewordConfigStore();
        words.add("反重力");
        ChatHistoryBuffer buffer = new ChatHistoryBuffer(16);

        ChatHistoryBuffer.Entry e1 = buffer.record("\u00a7a<Alex> \u00a7f反重力 帮我回城 /home", 1000L, words);
        assertNotNull(e1);
        assertEquals("Alex", e1.sender);
        assertEquals("chat", e1.type);
        assertTrue(e1.hasWakewordMatch());
        assertEquals("反重力", e1.matchedWakewords.get(0));

        ChatHistoryBuffer.Entry e2 = buffer.record("\u00a7eServer restarting in 5 minutes", 1001L, words);
        assertNotNull(e2);
        assertNull(e2.sender);
        assertEquals("system", e2.type);
        assertFalse(e2.hasWakewordMatch());

        for (int i = 0; i < 20; i++) {
            buffer.record("<Bob> filler " + i, 2000L + i, words);
        }
        assertEquals(16, buffer.size());
        assertEquals(22L, buffer.getLatestId());

        JsonObject recent = buffer.queryJson(Long.valueOf(20L), 10, false, words);
        assertEquals(2, recent.get("count").getAsInt());

        ChatHistoryBuffer.Entry eWake = buffer.record("<Steve> @ai check OC screen", 3000L, words);
        assertNotNull(eWake);
        JsonObject wakeOnly = buffer.queryJson(null, 10, true, words);
        assertEquals(1, wakeOnly.get("count").getAsInt());
        assertEquals(eWake.id, wakeOnly.getAsJsonArray("messages").get(0).getAsJsonObject().get("id").getAsLong());
    }

    @Test
    public void introDocumentContainsEndpointsActionsProhibitionsAndMarkdown() {
        WakewordConfigStore words = new WakewordConfigStore();
        words.add("助手");
        JsonObject intro = BridgeIntroDocument.buildIntroJson(17710, words.list());

        assertEquals("1.4.0", intro.get("version").getAsString());
        assertTrue(intro.getAsJsonObject("endpoints").has("intro"));
        assertTrue(intro.getAsJsonObject("endpoints").has("chat"));
        assertTrue(intro.getAsJsonObject("endpoints").has("wakewords"));
        JsonArray actions = intro.getAsJsonArray("actions");
        assertTrue(actions.size() >= 18);

        String md = BridgeIntroDocument.buildIntroMarkdown(17710, words.list());
        assertTrue(md.contains("GET /intro"));
        assertTrue(md.contains("set_flight"));
        assertTrue(md.contains("oc_input"));
        assertTrue(md.contains("助手"));
    }

    @Test
    public void mainThreadQueueServesIntroChatAndWakewordsWhilePaused() throws Exception {
        final WakewordConfigStore words = new WakewordConfigStore();
        final ChatHistoryBuffer chat = new ChatHistoryBuffer(32);
        chat.record("<Player1> @ai status please", 1234L, words);

        MainThreadTaskQueue queue = new MainThreadTaskQueue(new MainThreadTaskQueue.Context() {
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
                return BridgeJson.object();
            }

            @Override
            public JsonObject buildIntroDocument() {
                return BridgeIntroDocument.buildIntroJson(17710, words.list());
            }

            @Override
            public JsonObject getChatHistoryJson(JsonObject params) {
                boolean onlyWake = BridgeJson.getBoolean(params, "wakewordsOnly", false);
                return chat.queryJson(null, 10, onlyWake, words);
            }

            @Override
            public JsonObject getWakewordsJson() {
                return words.toJson();
            }

            @Override
            public JsonObject manageWakewordsJson(JsonObject params) {
                String op = BridgeJson.getString(params, "op", "list");
                String w = BridgeJson.getString(params, "word", null);
                boolean changed = "add".equals(op) ? words.add(w) : ("remove".equals(op) && words.remove(w));
                JsonObject res = words.toJson();
                res.addProperty("op", op);
                res.addProperty("changed", changed);
                return res;
            }

            @Override
            public String applyPauseRequest(boolean paused) {
                return null;
            }

            @Override
            public void stopAll() {}

            @Override
            public ITickAction createAction(String actionName, JsonObject params) {
                return null;
            }
        });

        JsonObject introReq = BridgeJson.object();
        introReq.addProperty("type", "request");
        introReq.addProperty("reqId", "r-intro");
        introReq.addProperty("cmd", MainThreadTaskQueue.CMD_GET_INTRO);
        MainThreadTaskQueue.Request r1 = queue.submit(introReq);

        JsonObject chatReq = BridgeJson.object();
        chatReq.addProperty("type", "request");
        chatReq.addProperty("reqId", "r-chat");
        chatReq.addProperty("cmd", MainThreadTaskQueue.CMD_GET_CHAT);
        MainThreadTaskQueue.Request r2 = queue.submit(chatReq);

        JsonObject wakeReq = BridgeJson.object();
        wakeReq.addProperty("type", "request");
        wakeReq.addProperty("reqId", "r-wake");
        wakeReq.addProperty("cmd", MainThreadTaskQueue.CMD_MANAGE_WAKEWORDS);
        JsonObject wp = BridgeJson.object();
        wp.addProperty("op", "add");
        wp.addProperty("word", "管家");
        wakeReq.add("params", wp);
        MainThreadTaskQueue.Request r3 = queue.submit(wakeReq);

        queue.tick();

        JsonObject introResp = r1.await(1000L);
        assertTrue(introResp.get("ok").getAsBoolean());
        assertEquals("1.4.0", introResp.getAsJsonObject("data").get("version").getAsString());

        JsonObject chatResp = r2.await(1000L);
        assertTrue(chatResp.get("ok").getAsBoolean());
        assertEquals(1, chatResp.getAsJsonObject("data").get("count").getAsInt());

        JsonObject wakeResp = r3.await(1000L);
        assertTrue(wakeResp.get("ok").getAsBoolean());
        assertTrue(wakeResp.getAsJsonObject("data").get("changed").getAsBoolean());
        assertTrue(words.list().contains("管家"));
    }
}
