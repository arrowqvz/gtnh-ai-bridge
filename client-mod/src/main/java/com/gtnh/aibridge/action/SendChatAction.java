package com.gtnh.aibridge.action;

import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.ITickAction;

/**
 * {@code send_chat} — sends a controlled chat message or slash command (e.g. {@code /home}) on the client thread
 * (1.3.2). Enforces length, control-character, dangerous-command denylist and rate-limit protections.
 */
public final class SendChatAction implements ITickAction {

    /** Wire name of the action. */
    public static final String NAME = "send_chat";
    /** Minecraft 1.7.10 chat packet hard cap. */
    public static final int MAX_LENGTH = 100;
    /** Minimum interval between accepted {@code send_chat} dispatches. */
    public static final long MIN_INTERVAL_MILLIS = 800L;

    private static final Set<String> BLOCKED_COMMANDS = Collections.unmodifiableSet(new HashSet<String>(Arrays.asList(
            "/ai",
            "/op",
            "/deop",
            "/stop",
            "/ban",
            "/ban-ip",
            "/pardon",
            "/kick",
            "/kill",
            "/clear",
            "/gamemode",
            "/gm",
            "/give",
            "/setblock",
            "/fill",
            "/summon",
            "/gamerule",
            "/difficulty",
            "/whitelist",
            "/save-off",
            "/reload",
            "/restart",
            "/delete",
            "/delhome")));

    private static volatile long lastSentMillis;

    private final ActionHost host;
    private final String message;
    private boolean done;
    private JsonObject result;

    /**
     * @param host Minecraft facing host, must not be {@code null}
     * @param params request parameters containing required {@code message}
     */
    public SendChatAction(ActionHost host, JsonObject params) {
        this(host, params, System.currentTimeMillis());
    }

    SendChatAction(ActionHost host, JsonObject params, long nowMillis) {
        if (host == null) {
            throw new IllegalArgumentException("host must not be null");
        }
        this.host = host;
        ActionParams reader = ActionParams.of(params);
        String raw = reader.optString("message", null);
        if (raw == null) {
            throw new IllegalArgumentException("params.message must not be empty");
        }
        String trimmed = raw.trim();
        if (trimmed.isEmpty()) {
            throw new IllegalArgumentException("params.message must not be empty");
        }
        if (trimmed.length() > MAX_LENGTH) {
            throw new IllegalArgumentException("params.message must be <= " + MAX_LENGTH + " characters");
        }
        for (int index = 0; index < trimmed.length(); index++) {
            char ch = trimmed.charAt(index);
            if (ch < 0x20 || ch == 0x7F || ch == '\u00a7') {
                throw new IllegalArgumentException(
                        "params.message contains forbidden control or formatting character");
            }
        }
        if (trimmed.startsWith("/")) {
            int spaceIdx = trimmed.indexOf(' ');
            String cmdToken = (spaceIdx >= 0 ? trimmed.substring(0, spaceIdx) : trimmed).toLowerCase(Locale.ROOT);
            int colonIdx = cmdToken.indexOf(':');
            String normalizedToken = colonIdx >= 0 ? "/" + cmdToken.substring(colonIdx + 1) : cmdToken;
            if (BLOCKED_COMMANDS.contains(cmdToken) || BLOCKED_COMMANDS.contains(normalizedToken)) {
                throw ActionFailureException.executionError("blocked unsafe command: " + cmdToken);
            }
        }
        long elapsed = nowMillis - lastSentMillis;
        if (lastSentMillis > 0L && elapsed >= 0L && elapsed < MIN_INTERVAL_MILLIS) {
            throw ActionFailureException.executionError(
                    "send_chat rate limit exceeded (" + elapsed + "ms < " + MIN_INTERVAL_MILLIS + "ms)");
        }
        lastSentMillis = nowMillis;
        this.message = trimmed;
    }

    /** Clears rate-limit state for deterministic JUnit runs. */
    static void resetRateLimitForTests() {
        lastSentMillis = 0L;
    }

    @Override
    public String name() {
        return NAME;
    }

    @Override
    public boolean tick() {
        if (!done) {
            done = true;
            this.result = host.sendChatMessage(message);
        }
        return true;
    }

    @Override
    public void abort(String reason) {
        done = true;
    }

    @Override
    public JsonObject resultData() {
        if (result != null) {
            return result;
        }
        JsonObject data = BridgeJson.object();
        data.addProperty("sent", false);
        data.addProperty("message", message);
        return data;
    }

    /**
     * @return the validated chat or command string
     */
    public String getMessage() {
        return message;
    }
}
