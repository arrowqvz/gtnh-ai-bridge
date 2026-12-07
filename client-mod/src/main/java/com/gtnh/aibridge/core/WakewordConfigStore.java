package com.gtnh.aibridge.core;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

/**
 * Pure client-side persistent store for multi-wakeword triggers (1.4.0).
 *
 * <p>
 * Stores configured wakewords in UTF-8 JSON ({@code config/gtnhaibridge.json}) so both ASCII and CJK wakewords survive
 * Windows default encodings cleanly. Managed in-game via {@code /gtnhai wakeword <add|remove|list>} and queryable over
 * the loopback HTTP/WebSocket bridge.
 * </p>
 */
public final class WakewordConfigStore {

    /** Config filename placed under the Forge {@code config/} directory. */
    public static final String CONFIG_FILE_NAME = "gtnhaibridge.json";
    /** Maximum number of wakewords allowed in the client configuration. */
    public static final int MAX_WAKEWORDS = 32;
    /** Default wakewords seeded when no config file exists yet. */
    public static final List<String> DEFAULT_WAKEWORDS = Collections.unmodifiableList(
            Arrays.asList("@ai", "gtnhai"));

    private static final Gson PRETTY_GSON = new GsonBuilder().setPrettyPrinting().create();

    private final Map<String, String> wakewordsByKey = new LinkedHashMap<String, String>();
    private File configFile;

    /**
     * Creates an in-memory store seeded with {@link #DEFAULT_WAKEWORDS}.
     */
    public WakewordConfigStore() {
        for (String word : DEFAULT_WAKEWORDS) {
            String key = normalizeKey(word);
            if (key != null) {
                wakewordsByKey.put(key, word);
            }
        }
    }

    /**
     * Creates a store backed by {@code file} and loads existing entries when present.
     *
     * @param file JSON config file (may be {@code null} for purely in-memory tests)
     */
    public WakewordConfigStore(File file) {
        this();
        attachConfigFile(file);
    }

    /**
     * Binds this store to a config file, loading saved wakewords if the file exists or saving defaults otherwise.
     *
     * @param file JSON config file (or config directory)
     */
    public synchronized void attachConfigFile(File file) {
        if (file == null) {
            this.configFile = null;
            return;
        }
        this.configFile = file.isDirectory() ? new File(file, CONFIG_FILE_NAME) : file;
        if (this.configFile.isFile()) {
            loadFromDisk();
        } else {
            saveToDisk();
        }
    }

    /**
     * @return current backing config file or {@code null} when in-memory only
     */
    public synchronized File getConfigFile() {
        return configFile;
    }

    /**
     * @return unmodifiable snapshot of configured wakewords in insertion order
     */
    public synchronized List<String> list() {
        return Collections.unmodifiableList(new ArrayList<String>(wakewordsByKey.values()));
    }

    /**
     * Adds a wakeword and persists to disk.
     *
     * @param rawWord wakeword string
     * @return {@code true} if newly added, {@code false} if already present (case-insensitive)
     * @throws IllegalArgumentException if invalid or exceeding {@link #MAX_WAKEWORDS}
     */
    public synchronized boolean add(String rawWord) {
        String cleaned = validateWord(rawWord);
        String key = normalizeKey(cleaned);
        if (wakewordsByKey.containsKey(key)) {
            return false;
        }
        if (wakewordsByKey.size() >= MAX_WAKEWORDS) {
            throw new IllegalArgumentException("wakeword limit reached (max " + MAX_WAKEWORDS + ")");
        }
        wakewordsByKey.put(key, cleaned);
        saveToDisk();
        return true;
    }

    /**
     * Removes a wakeword (case-insensitive) and persists to disk.
     *
     * @param rawWord wakeword to remove
     * @return {@code true} if an entry was removed
     */
    public synchronized boolean remove(String rawWord) {
        String key = normalizeKey(rawWord);
        if (key == null) {
            return false;
        }
        boolean removed = wakewordsByKey.remove(key) != null;
        if (removed) {
            saveToDisk();
        }
        return removed;
    }

    /**
     * Matches an incoming stripped chat line against all configured wakewords.
     *
     * <p>
     * Local bridge status messages beginning with {@code [GTNH-AI]} are skipped to avoid self-trigger loops.
     * </p>
     *
     * @param cleanMessage formatting-stripped chat message
     * @return ordered list of matched wakewords (empty when none matched)
     */
    public synchronized List<String> match(String cleanMessage) {
        if (cleanMessage == null) {
            return Collections.emptyList();
        }
        String trimmed = cleanMessage.trim();
        if (trimmed.isEmpty() || trimmed.startsWith("[GTNH-AI]")) {
            return Collections.emptyList();
        }
        String lowered = trimmed.toLowerCase(Locale.ROOT);
        List<String> matched = new ArrayList<String>();
        for (Map.Entry<String, String> entry : wakewordsByKey.entrySet()) {
            if (lowered.contains(entry.getKey())) {
                matched.add(entry.getValue());
            }
        }
        return matched;
    }

    /**
     * @return schema-compatible JSON document describing configured wakewords
     */
    public synchronized JsonObject toJson() {
        JsonObject doc = BridgeJson.object();
        JsonArray words = BridgeJson.array();
        for (String word : wakewordsByKey.values()) {
            words.add(BridgeJson.primitive(word));
        }
        doc.addProperty("count", wakewordsByKey.size());
        doc.add("wakewords", words);
        if (configFile != null) {
            doc.addProperty("configPath", configFile.getAbsolutePath());
        }
        return doc;
    }

    /**
     * Validates a candidate wakeword. Single-character CJK/non-ASCII words are allowed, while pure ASCII words must be
     * at least 2 characters so accidental single-letter matches do not spam wakeups.
     *
     * @param rawWord user input
     * @return trimmed wakeword
     */
    public static String validateWord(String rawWord) {
        if (rawWord == null) {
            throw new IllegalArgumentException("wakeword must not be empty");
        }
        String trimmed = rawWord.trim();
        if (trimmed.isEmpty()) {
            throw new IllegalArgumentException("wakeword must not be empty");
        }
        if (trimmed.length() > 40) {
            throw new IllegalArgumentException("wakeword length must be <= 40 characters");
        }
        boolean hasNonAscii = false;
        for (int index = 0; index < trimmed.length(); index++) {
            char ch = trimmed.charAt(index);
            if (ch < 0x20 || ch == 0x7F || ch == '\u00a7') {
                throw new IllegalArgumentException("wakeword contains forbidden control or formatting characters");
            }
            if (ch > 0x7E) {
                hasNonAscii = true;
            }
        }
        if (!hasNonAscii && trimmed.length() < 2) {
            throw new IllegalArgumentException("ASCII wakeword must be at least 2 characters");
        }
        return trimmed;
    }

    private static String normalizeKey(String word) {
        if (word == null) {
            return null;
        }
        String trimmed = word.trim();
        return trimmed.isEmpty() ? null : trimmed.toLowerCase(Locale.ROOT);
    }

    private void loadFromDisk() {
        if (configFile == null || !configFile.isFile()) {
            return;
        }
        try (InputStreamReader reader = new InputStreamReader(new FileInputStream(configFile), StandardCharsets.UTF_8)) {
            StringBuilder sb = new StringBuilder();
            char[] buf = new char[1024];
            int n;
            while ((n = reader.read(buf)) >= 0) {
                sb.append(buf, 0, n);
            }
            JsonObject doc = BridgeJson.parseObject(sb.toString());
            JsonElement elem = doc.get("wakewords");
            if (elem != null && elem.isJsonArray()) {
                wakewordsByKey.clear();
                JsonArray arr = elem.getAsJsonArray();
                for (int i = 0; i < arr.size() && wakewordsByKey.size() < MAX_WAKEWORDS; i++) {
                    JsonElement item = arr.get(i);
                    if (item != null && item.isJsonPrimitive()) {
                        try {
                            String valid = validateWord(item.getAsString());
                            wakewordsByKey.put(normalizeKey(valid), valid);
                        } catch (IllegalArgumentException ignored) {
                            // skip invalid user-edited entries
                        }
                    }
                }
            }
        } catch (Throwable ignored) {
            // keep defaults if config file is corrupt or unreadable
        }
    }

    private void saveToDisk() {
        if (configFile == null) {
            return;
        }
        try {
            File parent = configFile.getParentFile();
            if (parent != null && !parent.exists()) {
                parent.mkdirs();
            }
            JsonObject doc = BridgeJson.object();
            JsonArray arr = BridgeJson.array();
            for (String word : wakewordsByKey.values()) {
                arr.add(BridgeJson.primitive(word));
            }
            doc.add("wakewords", arr);
            try (OutputStreamWriter writer = new OutputStreamWriter(
                    new FileOutputStream(configFile), StandardCharsets.UTF_8)) {
                writer.write(PRETTY_GSON.toJson(doc));
            }
        } catch (IOException ignored) {
            // non-fatal: keep in-memory state working even on read-only paths
        }
    }
}
