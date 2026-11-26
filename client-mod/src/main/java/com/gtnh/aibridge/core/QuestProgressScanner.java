package com.gtnh.aibridge.core;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.UUID;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;

/**
 * Reads BetterQuesting progress through <strong>pure reflection</strong> (1.1.0).
 *
 * <p>
 * BetterQuesting is not a compile time dependency of this mod (GTNH instances are free to run without it, and pinning a
 * compile time API version would break every other pack), so nothing here imports a {@code betterquesting.*} type.
 * Instead the scanner resolves, at call time:
 * </p>
 *
 * <ol>
 * <li>{@code betterquesting.api.api.QuestingAPI.getQuestingUUID(player)} — the questing {@link UUID} of the client
 * player,</li>
 * <li>{@code betterquesting.questing.QuestDatabase.INSTANCE} — the quest database, a {@code Map<UUID, IQuest>},</li>
 * <li>{@code IQuest.isComplete(UUID)}, {@code IQuest.isUnlocked(UUID)} and {@code IQuest.canClaim(UUID)} on every
 * entry,</li>
 * <li>{@code betterquesting.api.utils.UuidConverter.encodeUuid(UUID)} for the wire representation of the quest / player
 * ids.</li>
 * </ol>
 *
 * <p>
 * Every failure mode degrades gracefully to {@code available = false} with a human readable {@code reason} instead of
 * throwing: the mod is absent, the classes were renamed by a fork, the database is not initialised yet (world still
 * loading) or a single quest implementation throws. The wire command {@code get_quests} and the
 * {@code GET /quests} HTTP endpoint both return this document.
 * </p>
 *
 * <p>
 * The scan is read only and may run while the bridge is paused.
 * </p>
 */
@SideOnly(Side.CLIENT)
public final class QuestProgressScanner {

    /** Fully qualified BetterQuesting questing API entry point. */
    public static final String QUESTING_API_CLASS = "betterquesting.api.api.QuestingAPI";
    /** Fully qualified BetterQuesting quest database singleton holder. */
    public static final String QUEST_DATABASE_CLASS = "betterquesting.questing.QuestDatabase";
    /** Fully qualified BetterQuesting UUID converter. */
    public static final String UUID_CONVERTER_CLASS = "betterquesting.api.utils.UuidConverter";
    /** Public static field exposing the quest database. */
    public static final String QUEST_DATABASE_FIELD = "INSTANCE";

    /** Upper bound of quests reported in one document; keeps the WebSocket / HTTP payload bounded. */
    public static final int MAX_QUESTS = 512;

    /**
     * Scans the BetterQuesting progress of the given player.
     *
     * @param player the client player ({@code mc.thePlayer}); deliberately typed {@link Object} so this scanner has no
     *        {@code net.minecraft.*} dependency and stays unit testable. {@code null} yields
     *        {@code available = false}.
     * @return the quest progress document, never {@code null}
     */
    public JsonObject scan(Object player) {
        JsonObject result = BridgeJson.object();
        result.add("quests", BridgeJson.array());
        if (player == null) {
            return unavailable(result, "no client player is loaded");
        }
        try {
            Object rawUuid = invokeStatic(QUESTING_API_CLASS, "getQuestingUUID", player);
            if (!(rawUuid instanceof UUID)) {
                return unavailable(
                        result,
                        "QuestingAPI.getQuestingUUID(player) returned "
                                + (rawUuid == null ? "null" : rawUuid.getClass().getName()));
            }
            UUID questingUuid = (UUID) rawUuid;

            Object database = staticField(QUEST_DATABASE_CLASS, QUEST_DATABASE_FIELD);
            if (database == null) {
                return unavailable(result, "QuestDatabase.INSTANCE is not initialised yet");
            }

            List<QuestEntry> entries = readEntries(database, player, questingUuid);
            if (entries == null) {
                return unavailable(result, "QuestDatabase.INSTANCE is not iterable as a Map<UUID, IQuest>");
            }
            Collections.sort(entries, QUEST_ORDER);

            JsonArray quests = BridgeJson.array();
            JsonArray completedIds = BridgeJson.array();
            JsonArray unlockedIds = BridgeJson.array();
            JsonArray claimableIds = BridgeJson.array();
            int completed = 0;
            int unlocked = 0;
            int claimable = 0;
            for (int index = 0; index < entries.size(); index++) {
                QuestEntry entry = entries.get(index);
                if (quests.size() < MAX_QUESTS) {
                    JsonObject quest = BridgeJson.object();
                    quest.addProperty("id", entry.id);
                    addBoolean(quest, "isComplete", entry.complete);
                    addBoolean(quest, "isUnlocked", entry.unlocked);
                    addBoolean(quest, "canClaim", entry.canClaim);
                    quests.add(quest);
                }
                if (Boolean.TRUE.equals(entry.complete)) {
                    completed++;
                    completedIds.add(BridgeJson.primitive(entry.id));
                }
                if (Boolean.TRUE.equals(entry.unlocked)) {
                    unlocked++;
                    if (!Boolean.TRUE.equals(entry.complete)) {
                        unlockedIds.add(BridgeJson.primitive(entry.id));
                    }
                }
                if (Boolean.TRUE.equals(entry.canClaim)) {
                    claimable++;
                    claimableIds.add(BridgeJson.primitive(entry.id));
                }
            }

            result.addProperty("available", true);
            result.addProperty("mod", "betterquesting");
            result.addProperty("playerUuid", encodeUuid(questingUuid));
            result.addProperty("questCount", entries.size());
            result.addProperty("completedCount", completed);
            result.addProperty("unlockedCount", unlocked);
            result.addProperty("claimableCount", claimable);
            result.add("completedIds", completedIds);
            result.add("unlockedIds", unlockedIds);
            result.add("claimableIds", claimableIds);
            result.add("quests", quests);
            return result;
        } catch (Throwable throwable) {
            // a missing mod / a renamed API / a partially loaded world must never break get_state or get_quests
            return unavailable(result, "quest scan failed: " + throwable);
        }
    }

    /**
     * @return {@code true} when BetterQuesting's quest database class is on the classpath
     */
    public static boolean isModPresent() {
        return loadClass(QUEST_DATABASE_CLASS) != null;
    }

    // ------------------------------------------------------------------
    // Internals
    // ------------------------------------------------------------------

    private static JsonObject unavailable(JsonObject result, String reason) {
        result.addProperty("available", false);
        result.addProperty("reason", reason == null ? "" : reason);
        if (!result.has("quests")) {
            result.add("quests", BridgeJson.array());
        }
        return result;
    }

    private static void addBoolean(JsonObject object, String key, Boolean value) {
        if (value == null) {
            object.add(key, JsonNull.INSTANCE);
        } else {
            object.addProperty(key, value.booleanValue());
        }
    }

    /**
     * @param database the {@code QuestDatabase} instance
     * @param questingUuid the questing uuid of the player
     * @return the readable entries, or {@code null} when the database is not an iterable map
     */
    private static List<QuestEntry> readEntries(Object database, Object player, UUID questingUuid) {
        Object entrySet = invokeNoArg(database, "entrySet");
        if (!(entrySet instanceof Iterable)) {
            return null;
        }
        List<QuestEntry> entries = new ArrayList<QuestEntry>();
        for (Object element : (Iterable<?>) entrySet) {
            if (element == null) {
                continue;
            }
            Object key = invokeNoArg(element, "getKey");
            Object quest = invokeNoArg(element, "getValue");
            if (quest == null) {
                continue;
            }
            String id = encodeUuid(key);
            entries.add(
                    new QuestEntry(
                            id,
                            invokeBoolean(quest, "isComplete", questingUuid),
                            invokeBoolean(quest, "isUnlocked", questingUuid),
                            invokeCanClaim(quest, player, questingUuid)));
        }
        return entries;
    }

    private static Boolean invokeCanClaim(Object quest, Object player, UUID questingUuid) {
        if (quest == null) {
            return null;
        }
        // BetterQuesting 3.8.x-GTNH defines IQuest.canClaim(EntityPlayer), while test stubs may define canClaim(UUID).
        Boolean byPlayer = invokeBooleanWithArg(quest, "canClaim", player);
        if (byPlayer != null) {
            return byPlayer;
        }
        return invokeBoolean(quest, "canClaim", questingUuid);
    }

    private static Boolean invokeBooleanWithArg(Object target, String name, Object arg) {
        if (target == null || arg == null) {
            return null;
        }
        try {
            Method[] methods = target.getClass().getMethods();
            for (int index = 0; index < methods.length; index++) {
                Method candidate = methods[index];
                if (!candidate.getName().equals(name)) {
                    continue;
                }
                Class<?>[] params = candidate.getParameterTypes();
                if (params.length == 1 && params[0].isAssignableFrom(arg.getClass())) {
                    try {
                        candidate.setAccessible(true);
                    } catch (Throwable ignored) {
                    }
                    Object value = candidate.invoke(target, arg);
                    if (value instanceof Boolean) {
                        return (Boolean) value;
                    }
                }
            }
        } catch (Throwable ignored) {
        }
        return null;
    }

    /**
     * @param value the UUID object reported by BetterQuesting, may be {@code null}
     * @return the {@code UuidConverter.encodeUuid(...)} representation, or {@link String#valueOf(Object)}
     */
    private static String encodeUuid(Object value) {
        if (value == null) {
            return "";
        }
        try {
            Object encoded = invokeStatic(UUID_CONVERTER_CLASS, "encodeUuid", value);
            if (encoded != null) {
                return String.valueOf(encoded);
            }
        } catch (Throwable ignored) {
            // fall through to toString()
        }
        return String.valueOf(value);
    }

    /**
     * @param target reflective target
     * @param name method name of a one argument {@code boolean} method taking the questing UUID
     * @param uuid questing uuid
     * @return the result, or {@code null} when the method is missing / threw
     */
    private static Boolean invokeBoolean(Object target, String name, UUID uuid) {
        if (target == null) {
            return null;
        }
        try {
            Method method = findMethod(target.getClass(), name, 1);
            if (method == null) {
                return null;
            }
            Object value = method.invoke(target, uuid);
            if (value instanceof Boolean) {
                return (Boolean) value;
            }
            return null;
        } catch (Throwable throwable) {
            // a single broken quest implementation must not hide the whole document
            return null;
        }
    }

    private static Object invokeNoArg(Object target, String name) {
        if (target == null) {
            return null;
        }
        try {
            Method method = findMethod(target.getClass(), name, 0);
            if (method == null) {
                return null;
            }
            return method.invoke(target);
        } catch (Throwable throwable) {
            return null;
        }
    }

    private static Object invokeStatic(String className, String methodName, Object argument) throws Exception {
        Class<?> type = loadClass(className);
        if (type == null) {
            throw new ClassNotFoundException(className);
        }
        Method method = findMethod(type, methodName, 1);
        if (method == null) {
            throw new NoSuchMethodException(className + "#" + methodName);
        }
        return method.invoke(null, argument);
    }

    /**
     * @param type the type to inspect, never {@code null}
     * @param name method name
     * @param parameterCount expected number of parameters
     * @return the first matching method (already accessible), or {@code null}
     */
    private static Method findMethod(Class<?> type, String name, int parameterCount) {
        Method[] methods;
        try {
            methods = type.getMethods();
        } catch (Throwable throwable) {
            return null;
        }
        for (int index = 0; index < methods.length; index++) {
            Method candidate = methods[index];
            if (!candidate.getName().equals(name)) {
                continue;
            }
            Class<?>[] parameters = candidate.getParameterTypes();
            if (parameters.length != parameterCount) {
                continue;
            }
            try {
                candidate.setAccessible(true);
            } catch (Throwable ignored) {
                // public methods do not need it; an inaccessible one will fail at invoke() time
            }
            return candidate;
        }
        return null;
    }

    private static Object staticField(String className, String fieldName) throws Exception {
        Class<?> type = loadClass(className);
        if (type == null) {
            throw new ClassNotFoundException(className);
        }
        Field field;
        try {
            field = type.getField(fieldName);
        } catch (NoSuchFieldException missing) {
            field = type.getDeclaredField(fieldName);
            try {
                field.setAccessible(true);
            } catch (Throwable ignored) {
                // the invoke below reports the real problem
            }
        }
        return field.get(null);
    }

    /**
     * @param className fully qualified class name
     * @return the class, or {@code null} when it is not on the classpath
     */
    private static Class<?> loadClass(String className) {
        try {
            return Class.forName(className, true, QuestProgressScanner.class.getClassLoader());
        } catch (Throwable throwable) {
            return null;
        }
    }

    /** One quest before it is turned into JSON. */
    private static final class QuestEntry {

        private final String id;
        private final Boolean complete;
        private final Boolean unlocked;
        private final Boolean canClaim;

        private QuestEntry(String id, Boolean complete, Boolean unlocked, Boolean canClaim) {
            this.id = id;
            this.complete = complete;
            this.unlocked = unlocked;
            this.canClaim = canClaim;
        }
    }

    /** Stable ordering by quest id so two consecutive snapshots stay diff friendly. */
    private static final Comparator<QuestEntry> QUEST_ORDER = new Comparator<QuestEntry>() {

        @Override
        public int compare(QuestEntry left, QuestEntry right) {
            return left.id.compareTo(right.id);
        }
    };
}
