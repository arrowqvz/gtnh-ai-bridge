package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;

/**
 * Unit tests for {@link SendChatAction} validation, denylist protection, and rate limiting.
 */
public class SendChatActionTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        SendChatAction.resetRateLimitForTests();
    }

    @Test
    public void sendsSafeSlashCommandAndPlainChat() {
        JsonObject homeParams = new JsonObject();
        homeParams.addProperty("message", "  /home  ");
        SendChatAction home = new SendChatAction(host, homeParams, 10_000L);
        assertTrue(home.tick());
        assertEquals("/home", host.lastChatMessage);
        assertTrue(home.resultData().get("sent").getAsBoolean());
        assertTrue(home.resultData().get("isCommand").getAsBoolean());

        JsonObject chatParams = new JsonObject();
        chatParams.addProperty("message", "heading back to base");
        SendChatAction chat = new SendChatAction(host, chatParams, 11_000L);
        assertTrue(chat.tick());
        assertEquals("heading back to base", host.lastChatMessage);
    }

    @Test
    public void rejectsTooLongEmptyOrControlCharacters() {
        JsonObject empty = new JsonObject();
        empty.addProperty("message", "   ");
        try {
            new SendChatAction(host, empty, 10_000L);
            fail("empty message must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("empty"));
        }

        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 101; i++) {
            sb.append('a');
        }
        JsonObject tooLong = new JsonObject();
        tooLong.addProperty("message", sb.toString());
        try {
            new SendChatAction(host, tooLong, 10_000L);
            fail(">100 chars must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("100"));
        }

        JsonObject ctrl = new JsonObject();
        ctrl.addProperty("message", "hello\n/op me");
        try {
            new SendChatAction(host, ctrl, 10_000L);
            fail("control char must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("forbidden"));
        }

        JsonObject section = new JsonObject();
        section.addProperty("message", "bad\u00a7ccolor");
        try {
            new SendChatAction(host, section, 10_000L);
            fail("section sign must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("forbidden"));
        }
    }

    @Test
    public void blocksDangerousCommandsAndEnforcesRateLimit() {
        for (String blocked : new String[] { "/ai pause", "/OP friend", "/minecraft:kill @p", "/delhome main" }) {
            JsonObject params = new JsonObject();
            params.addProperty("message", blocked);
            try {
                new SendChatAction(host, params, 10_000L);
                fail("must block " + blocked);
            } catch (ActionFailureException expected) {
                assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
                assertTrue(expected.getMessage().contains("blocked"));
            }
        }

        JsonObject first = new JsonObject();
        first.addProperty("message", "/home");
        new SendChatAction(host, first, 20_000L);

        JsonObject second = new JsonObject();
        second.addProperty("message", "/home");
        try {
            new SendChatAction(host, second, 20_200L);
            fail("rapid repeat must hit rate limit");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.EXECUTION_ERROR, expected.getErrorCode());
            assertTrue(expected.getMessage().contains("rate limit"));
        }
    }
}
