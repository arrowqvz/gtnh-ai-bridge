package com.gtnh.aibridge.core;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.google.gson.JsonSyntaxException;

/**
 * Small helpers around the Gson <strong>2.2.4</strong> API that ships with Minecraft 1.7.10.
 *
 * <p>
 * Gson 2.2.4 has no {@code JsonParser.parseString(...)} static method (that was added in 2.8.6) and no
 * {@code JsonObject.keySet()} convenience helpers, so every parsing call goes through
 * {@code new JsonParser().parse(...)}. All accessors are null/type safe because the payload comes from an untrusted
 * local socket.
 * </p>
 */
public final class BridgeJson {

    /** {@code type} value of a request. */
    public static final String TYPE_REQUEST = "request";
    /** {@code type} value of a response. */
    public static final String TYPE_RESPONSE = "response";
    /** {@code type} value of an unsolicited event. */
    public static final String TYPE_EVENT = "event";

    /** Event pushed when the user manually (de)activates the bridge. */
    public static final String EVENT_MANUAL_OVERRIDE_CHANGED = "MANUAL_OVERRIDE_CHANGED";
    /** Event pushed when a safety guard paused the bridge automatically. */
    public static final String EVENT_SAFETY_AUTO_PAUSED = "SAFETY_AUTO_PAUSED";
    /** Event pushed to every freshly connected WebSocket client. */
    public static final String EVENT_BRIDGE_HELLO = "BRIDGE_HELLO";
    /** Event pushed when the player sends an in-game /ai command (1.3.0). */
    public static final String EVENT_IN_GAME_TRIGGER = "IN_GAME_TRIGGER";
    /** Event pushed whenever the client receives a chat/system message (1.4.0). */
    public static final String EVENT_CHAT_MESSAGE = "CHAT_MESSAGE";
    /** Event pushed when an incoming chat message matches a configured client wakeword (1.4.0). */
    public static final String EVENT_WAKEWORD_TRIGGERED = "WAKEWORD_TRIGGERED";

    private BridgeJson() {}

    /**
     * @return a new empty JSON object
     */
    public static JsonObject object() {
        return new JsonObject();
    }

    /**
     * @return a new empty JSON array
     */
    public static JsonArray array() {
        return new JsonArray();
    }

    /**
     * Gson 2.2.4 only exposes {@link JsonArray#add(com.google.gson.JsonElement)} (the {@code add(Number)} overloads
     * arrived later), so numeric array entries are wrapped explicitly here.
     *
     * @param value numeric value
     * @return the primitive element
     */
    public static com.google.gson.JsonPrimitive primitive(double value) {
        return new com.google.gson.JsonPrimitive(Double.valueOf(value));
    }

    /**
     * @param value numeric value
     * @return the primitive element
     */
    public static com.google.gson.JsonPrimitive primitive(long value) {
        return new com.google.gson.JsonPrimitive(Long.valueOf(value));
    }

    /**
     * @param value text value
     * @return the primitive element
     */
    public static com.google.gson.JsonPrimitive primitive(String value) {
        return new com.google.gson.JsonPrimitive(value);
    }

    /**
     * Parses a JSON document with the 1.7.10 Gson API.
     *
     * @param text raw JSON text
     * @return the parsed element
     * @throws JsonSyntaxException when the text is not valid JSON
     */
    public static JsonElement parse(String text) {
        return new JsonParser().parse(text);
    }

    /**
     * Parses a JSON document expected to be an object.
     *
     * @param text raw JSON text
     * @return the parsed object
     * @throws JsonSyntaxException when the text is not a JSON object
     */
    public static JsonObject parseObject(String text) {
        JsonElement element = parse(text);
        if (element == null || !element.isJsonObject()) {
            throw new JsonSyntaxException("expected a JSON object");
        }
        return element.getAsJsonObject();
    }

    /**
     * @param object source object
     * @param key key to read
     * @param fallback value returned when the key is missing or not a primitive
     * @return the string value
     */
    public static String getString(JsonObject object, String key, String fallback) {
        JsonElement element = object == null ? null : object.get(key);
        if (element == null || !element.isJsonPrimitive()) {
            return fallback;
        }
        try {
            return element.getAsString();
        } catch (RuntimeException ignored) {
            return fallback;
        }
    }

    /**
     * @param object source object
     * @param key key to read
     * @param fallback value returned when the key is missing or not a boolean
     * @return the boolean value
     */
    public static boolean getBoolean(JsonObject object, String key, boolean fallback) {
        JsonElement element = object == null ? null : object.get(key);
        if (element == null || !element.isJsonPrimitive()) {
            return fallback;
        }
        try {
            return element.getAsBoolean();
        } catch (RuntimeException ignored) {
            return fallback;
        }
    }

    /**
     * @param object source object
     * @param key key to read
     * @param fallback value returned when the key is missing or not a number
     * @return the integer value
     */
    public static int getInt(JsonObject object, String key, int fallback) {
        JsonElement element = object == null ? null : object.get(key);
        if (element == null || !element.isJsonPrimitive()) {
            return fallback;
        }
        try {
            return element.getAsInt();
        } catch (RuntimeException ignored) {
            return fallback;
        }
    }

    /**
     * @param object source object
     * @param key key to read
     * @param fallback value returned when the key is missing or not a number
     * @return the long value
     */
    public static long getLong(JsonObject object, String key, long fallback) {
        JsonElement element = object == null ? null : object.get(key);
        if (element == null || !element.isJsonPrimitive()) {
            return fallback;
        }
        try {
            return element.getAsLong();
        } catch (RuntimeException ignored) {
            return fallback;
        }
    }

    /**
     * @param object source object
     * @param key key to read
     * @param fallback value returned when the key is missing or not a number
     * @return the double value
     */
    public static double getDouble(JsonObject object, String key, double fallback) {
        JsonElement element = object == null ? null : object.get(key);
        if (element == null || !element.isJsonPrimitive()) {
            return fallback;
        }
        try {
            return element.getAsDouble();
        } catch (RuntimeException ignored) {
            return fallback;
        }
    }

    /**
     * @param object source object
     * @param key key to read
     * @return the nested object or {@code null} when absent / not an object
     */
    public static JsonObject getObject(JsonObject object, String key) {
        JsonElement element = object == null ? null : object.get(key);
        if (element == null || !element.isJsonObject()) {
            return null;
        }
        return element.getAsJsonObject();
    }

    /**
     * Builds the mandatory envelope of a response.
     *
     * @param reqId request identifier echoed back to the caller
     * @param ok success flag
     * @param paused current pause flag
     * @param pauseReason current pause reason
     * @return the response envelope
     */
    public static JsonObject response(String reqId, boolean ok, boolean paused, PauseReason pauseReason) {
        JsonObject response = object();
        response.addProperty("type", TYPE_RESPONSE);
        response.addProperty("reqId", reqId == null ? "" : reqId);
        response.addProperty("ok", ok);
        response.addProperty("paused", paused);
        response.addProperty("pauseReason", (pauseReason == null ? PauseReason.INITIAL_SAFE_DEFAULT : pauseReason).name());
        return response;
    }

    /**
     * Builds a failed response envelope.
     *
     * @param reqId request identifier echoed back to the caller
     * @param paused current pause flag
     * @param pauseReason current pause reason
     * @param code protocol error code (see schema.json)
     * @param message human readable message
     * @return the response envelope with the {@code error} object attached
     */
    public static JsonObject errorResponse(String reqId, boolean paused, PauseReason pauseReason, String code,
            String message) {
        JsonObject response = response(reqId, false, paused, pauseReason);
        JsonObject error = object();
        error.addProperty("code", code);
        error.addProperty("message", message == null ? "" : message);
        response.add("error", error);
        return response;
    }

    /**
     * Builds an unsolicited event document.
     *
     * @param event event name (schema.json {@code serverToClientEvent.event})
     * @param paused current pause flag
     * @param pauseReason current pause reason
     * @param detail free form detail
     * @param tick monotonic client tick of the emitting thread
     * @return the event document
     */
    public static JsonObject event(String event, boolean paused, PauseReason pauseReason, String detail, long tick) {
        return eventWithData(event, paused, pauseReason, detail, tick, null);
    }

    /**
     * Builds an unsolicited event document with an optional structured {@code data} object (1.4.0).
     *
     * @param event event name
     * @param paused current pause flag
     * @param pauseReason current pause reason
     * @param detail free form detail
     * @param tick monotonic client tick
     * @param data optional structured event payload
     * @return the event document
     */
    public static JsonObject eventWithData(
            String event,
            boolean paused,
            PauseReason pauseReason,
            String detail,
            long tick,
            JsonObject data) {
        JsonObject document = object();
        document.addProperty("type", TYPE_EVENT);
        document.addProperty("event", event);
        document.addProperty("paused", paused);
        document.addProperty("pauseReason", (pauseReason == null ? PauseReason.INITIAL_SAFE_DEFAULT : pauseReason).name());
        if (detail != null) {
            document.addProperty("detail", detail);
        }
        document.addProperty("tick", tick);
        if (data != null) {
            document.add("data", data);
        }
        return document;
    }
}
