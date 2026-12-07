package com.gtnh.aibridge.core;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Deque;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

/**
 * Thread-safe ring buffer of recent client-received chat messages (1.4.0).
 *
 * <p>
 * Populated purely client-side from Forge's {@code ClientChatReceivedEvent}, strips Minecraft {@code §} formatting
 * codes, heuristically parses the sender name, and records matched wakewords from {@link WakewordConfigStore}.
 * </p>
 */
public final class ChatHistoryBuffer {

    /** Default maximum number of chat lines retained in the ring buffer. */
    public static final int DEFAULT_CAPACITY = 128;
    /** Minimum allowed ring buffer capacity. */
    public static final int MIN_CAPACITY = 16;
    /** Maximum allowed ring buffer capacity. */
    public static final int MAX_CAPACITY = 512;
    /** Default limit returned by {@code GET /chat} when omitted. */
    public static final int DEFAULT_QUERY_LIMIT = 30;

    private static final Pattern FORMATTING_CODES = Pattern.compile("\u00a7[0-9a-fA-Fk-oK-OrR]");
    /** Matches {@code <PlayerName> hello} or {@code [Rank] <PlayerName> hello}. */
    private static final Pattern ANGLE_SENDER = Pattern.compile("^(?:\\[[^\\]]+\\]\\s*)*<([^>\\s]{1,32})>\\s*(.*)$");
    /** Matches {@code PlayerName whispers to you: hello} or {@code PlayerName whispers: hello}. */
    private static final Pattern WHISPER_SENDER = Pattern.compile(
            "^([A-Za-z0-9_]{2,32})\\s+whispers(?:\\s+to\\s+you)?:\\s*(.*)$",
            Pattern.CASE_INSENSITIVE);
    /** Matches {@code [Tag] PlayerName: hello} or {@code PlayerName: hello}. */
    private static final Pattern COLON_SENDER = Pattern.compile(
            "^(?:\\[[^\\]]+\\]\\s*)*([A-Za-z0-9_]{2,32}):\\s+(.+)$");

    /** Immutable recorded chat entry. */
    public static final class Entry {

        public final long id;
        public final long timestampMillis;
        public final String type;
        public final String sender;
        public final String content;
        public final String text;
        public final String rawText;
        public final List<String> matchedWakewords;
        public final boolean selfBridgeMessage;

        Entry(
                long id,
                long timestampMillis,
                String type,
                String sender,
                String content,
                String text,
                String rawText,
                List<String> matchedWakewords,
                boolean selfBridgeMessage) {
            this.id = id;
            this.timestampMillis = timestampMillis;
            this.type = type;
            this.sender = sender;
            this.content = content;
            this.text = text;
            this.rawText = rawText;
            this.matchedWakewords = matchedWakewords;
            this.selfBridgeMessage = selfBridgeMessage;
        }

        public boolean hasWakewordMatch() {
            return !matchedWakewords.isEmpty();
        }

        public JsonObject toJson() {
            JsonObject obj = BridgeJson.object();
            obj.addProperty("id", id);
            obj.addProperty("timestampMillis", timestampMillis);
            obj.addProperty("type", type);
            if (sender == null) {
                obj.add("sender", com.google.gson.JsonNull.INSTANCE);
            } else {
                obj.addProperty("sender", sender);
            }
            obj.addProperty("content", content);
            obj.addProperty("text", text);
            obj.addProperty("wakewordMatched", !matchedWakewords.isEmpty());
            obj.addProperty("selfBridgeMessage", selfBridgeMessage);
            JsonArray matched = BridgeJson.array();
            for (String word : matchedWakewords) {
                matched.add(BridgeJson.primitive(word));
            }
            obj.add("matchedWakewords", matched);
            return obj;
        }
    }

    private final int capacity;
    private final Deque<Entry> entries = new ArrayDeque<Entry>();
    private final AtomicLong sequence = new AtomicLong();

    public ChatHistoryBuffer() {
        this(DEFAULT_CAPACITY);
    }

    public ChatHistoryBuffer(int capacity) {
        this.capacity = Math.max(MIN_CAPACITY, Math.min(MAX_CAPACITY, capacity));
    }

    /**
     * Strips Minecraft {@code §x} formatting codes from a message.
     *
     * @param raw raw chat text
     * @return plain UTF-8 string without color/style codes
     */
    public static String stripFormatting(String raw) {
        if (raw == null) {
            return "";
        }
        return FORMATTING_CODES.matcher(raw).replaceAll("");
    }

    /**
     * Appends one chat line to the ring buffer and evaluates wakewords.
     *
     * @param rawText unformatted text from Minecraft's {@code IChatComponent}
     * @param wakewords optional wakeword store for matching
     * @return the newly stored entry, or {@code null} if {@code rawText} is blank
     */
    public Entry record(String rawText, WakewordConfigStore wakewords) {
        return record(rawText, System.currentTimeMillis(), wakewords);
    }

    /**
     * Deterministic overload with explicit timestamp for unit tests.
     *
     * @param rawText raw text
     * @param timestampMillis event timestamp
     * @param wakewords optional wakeword store
     * @return recorded entry or {@code null} when blank
     */
    public Entry record(String rawText, long timestampMillis, WakewordConfigStore wakewords) {
        if (rawText == null) {
            return null;
        }
        String clean = stripFormatting(rawText).trim();
        if (clean.isEmpty()) {
            return null;
        }
        boolean selfBridge = clean.startsWith("[GTNH-AI]");
        String sender = null;
        String content = clean;
        String type = "system";

        if (!selfBridge) {
            Matcher m = ANGLE_SENDER.matcher(clean);
            if (m.matches()) {
                sender = m.group(1);
                content = m.group(2).trim();
                type = "chat";
            } else {
                Matcher whisper = WHISPER_SENDER.matcher(clean);
                if (whisper.matches()) {
                    sender = whisper.group(1);
                    content = whisper.group(2).trim();
                    type = "whisper";
                } else {
                    Matcher colon = COLON_SENDER.matcher(clean);
                    if (colon.matches()) {
                        String candidate = colon.group(1);
                        if (!"Server".equalsIgnoreCase(candidate) && !"Warning".equalsIgnoreCase(candidate)) {
                            sender = candidate;
                            content = colon.group(2).trim();
                            type = "chat";
                        }
                    }
                }
            }
        }

        List<String> matched = (wakewords == null || selfBridge)
                ? Collections.<String>emptyList()
                : Collections.unmodifiableList(new ArrayList<String>(wakewords.match(clean)));

        long id = sequence.incrementAndGet();
        Entry entry = new Entry(id, timestampMillis, type, sender, content, clean, rawText, matched, selfBridge);
        synchronized (entries) {
            while (entries.size() >= capacity) {
                entries.removeFirst();
            }
            entries.addLast(entry);
        }
        return entry;
    }

    /**
     * Queries buffered chat history.
     *
     * @param sinceId optional lower bound (exclusive): returns entries with {@code id > sinceId}
     * @param limit maximum number of most recent matching entries returned ({@code 1..capacity})
     * @param wakewordsOnly when {@code true}, only returns messages that matched at least one wakeword
     * @param wakewords optional wakeword store to include configured wakewords in the response
     * @return schema-compatible JSON document
     */
    public JsonObject queryJson(Long sinceId, int limit, boolean wakewordsOnly, WakewordConfigStore wakewords) {
        int cappedLimit = Math.max(1, Math.min(capacity, limit <= 0 ? DEFAULT_QUERY_LIMIT : limit));
        long minId = sinceId == null ? 0L : sinceId.longValue();
        List<Entry> matched = new ArrayList<Entry>();
        long latestId;
        int bufferedCount;
        synchronized (entries) {
            latestId = sequence.get();
            bufferedCount = entries.size();
            for (Entry entry : entries) {
                if (entry.id <= minId) {
                    continue;
                }
                if (wakewordsOnly && !entry.hasWakewordMatch()) {
                    continue;
                }
                matched.add(entry);
            }
        }
        int start = Math.max(0, matched.size() - cappedLimit);
        JsonArray arr = BridgeJson.array();
        for (int index = start; index < matched.size(); index++) {
            arr.add(matched.get(index).toJson());
        }

        JsonObject doc = BridgeJson.object();
        doc.addProperty("count", arr.size());
        doc.addProperty("bufferedCount", bufferedCount);
        doc.addProperty("capacity", capacity);
        doc.addProperty("latestId", latestId);
        doc.addProperty("wakewordsOnly", wakewordsOnly);
        JsonArray configuredWords = BridgeJson.array();
        if (wakewords != null) {
            for (String word : wakewords.list()) {
                configuredWords.add(BridgeJson.primitive(word));
            }
        }
        doc.add("wakewords", configuredWords);
        doc.add("messages", arr);
        return doc;
    }

    /**
     * @return current number of messages held in the ring buffer
     */
    public int size() {
        synchronized (entries) {
            return entries.size();
        }
    }

    /**
     * @return monotonic latest chat sequence id
     */
    public long getLatestId() {
        return sequence.get();
    }
}
