package com.gtnh.aibridge.core;

import java.lang.reflect.Method;
import java.nio.ByteBuffer;
import java.util.Base64;
import java.util.Collection;
import java.util.Collections;
import java.util.UUID;

import com.google.gson.JsonObject;

/**
 * Pure-reflection BetterQuesting packet helper for {@code checkbox}, {@code claim} and {@code detect} (1.3.0).
 *
 * <p>
 * Keeps zero compile-time dependency on BetterQuesting / {@code bq_standard} so the mod runs even when BetterQuesting
 * is absent or modified across pack versions.
 * </p>
 */
public final class QuestActionHelper {

    private static final String UUID_CONVERTER_CLASS = "betterquesting.api.utils.UuidConverter";
    private static final String NET_QUEST_ACTION_CLASS = "betterquesting.network.handlers.NetQuestAction";
    private static final String NET_TASK_CHECKBOX_CLASS = "bq_standard.network.handlers.NetTaskCheckbox";

    private QuestActionHelper() {}

    /**
     * Decodes a Base64-URL / unpadded / dashed BetterQuesting quest identifier into a {@link UUID}.
     *
     * @param questId encoded quest UUID string
     * @return decoded UUID
     */
    public static UUID decodeQuestUuid(String questId) {
        if (questId == null || questId.trim().isEmpty()) {
            throw new IllegalArgumentException("questId must not be empty");
        }
        String trimmed = questId.trim();
        try {
            Class<?> converter = Class.forName(UUID_CONVERTER_CLASS, true, QuestActionHelper.class.getClassLoader());
            Method decode = converter.getMethod("decodeUuid", String.class);
            Object result = decode.invoke(null, trimmed);
            if (result instanceof UUID) {
                return (UUID) result;
            }
        } catch (Throwable ignored) {
            // fall through to manual decode
        }
        try {
            if (trimmed.contains("-") && trimmed.length() >= 32) {
                return UUID.fromString(trimmed);
            }
            if (trimmed.length() == 32 && trimmed.matches("[0-9a-fA-F]+")) {
                long high = Long.parseUnsignedLong(trimmed.substring(0, 16), 16);
                long low = Long.parseUnsignedLong(trimmed.substring(16, 32), 16);
                return new UUID(high, low);
            }
            String padded = trimmed;
            int rem = padded.length() % 4;
            if (rem != 0) {
                padded = padded + "====".substring(rem);
            }
            byte[] raw = Base64.getUrlDecoder().decode(padded);
            if (raw.length == 16) {
                ByteBuffer buf = ByteBuffer.wrap(raw);
                return new UUID(buf.getLong(), buf.getLong());
            }
        } catch (Throwable throwable) {
            throw new IllegalArgumentException("invalid questId: " + questId, throwable);
        }
        throw new IllegalArgumentException("unsupported questId format: " + questId);
    }

    /**
     * Dispatches a BetterQuesting client-to-server quest packet ({@code checkbox}, {@code claim}, {@code detect}).
     *
     * @param op operation name
     * @param questId quest UUID string
     * @param taskIndex task index for {@code checkbox}
     * @return summary JSON payload
     */
    public static JsonObject execute(String op, String questId, int taskIndex) {
        UUID uuid = decodeQuestUuid(questId);
        try {
            if ("checkbox".equals(op)) {
                Class<?> netCheckbox = Class.forName(
                        NET_TASK_CHECKBOX_CLASS,
                        true,
                        QuestActionHelper.class.getClassLoader());
                Method method = findCheckboxMethod(netCheckbox);
                if (method == null) {
                    throw ActionFailureException.executionError(
                            "NetTaskCheckbox.requestClick(UUID, int) method not found");
                }
                method.invoke(null, uuid, Integer.valueOf(taskIndex));
            } else if ("claim".equals(op) || "detect".equals(op)) {
                String methodName = "claim".equals(op) ? "requestClaim" : "requestDetect";
                Class<?> netQuestAction = Class.forName(
                        NET_QUEST_ACTION_CLASS,
                        true,
                        QuestActionHelper.class.getClassLoader());
                Method method = findCollectionMethod(netQuestAction, methodName);
                if (method == null) {
                    throw ActionFailureException.executionError(
                            "NetQuestAction." + methodName + "(Collection<UUID>) method not found");
                }
                method.invoke(null, Collections.singletonList(uuid));
            } else {
                throw new IllegalArgumentException("unsupported quest_action op: " + op);
            }
        } catch (ActionFailureException failure) {
            throw failure;
        } catch (ClassNotFoundException missing) {
            throw ActionFailureException.executionError(
                    "BetterQuesting handler class missing: " + missing.getMessage());
        } catch (Throwable throwable) {
            Throwable cause = throwable.getCause() != null ? throwable.getCause() : throwable;
            throw ActionFailureException.executionError("quest_action failed: " + cause);
        }

        JsonObject out = BridgeJson.object();
        out.addProperty("op", op);
        out.addProperty("questId", questId);
        out.addProperty("uuid", uuid.toString());
        out.addProperty("taskIndex", taskIndex);
        out.addProperty("dispatched", true);
        return out;
    }

    private static Method findCheckboxMethod(Class<?> type) {
        for (Method candidate : type.getMethods()) {
            if (!"requestClick".equals(candidate.getName())) {
                continue;
            }
            Class<?>[] params = candidate.getParameterTypes();
            if (params.length == 2 && UUID.class.isAssignableFrom(params[0])
                    && (params[1] == int.class || params[1] == Integer.class)) {
                candidate.setAccessible(true);
                return candidate;
            }
        }
        return null;
    }

    private static Method findCollectionMethod(Class<?> type, String name) {
        for (Method candidate : type.getMethods()) {
            if (!name.equals(candidate.getName())) {
                continue;
            }
            Class<?>[] params = candidate.getParameterTypes();
            if (params.length == 1 && Collection.class.isAssignableFrom(params[0])) {
                candidate.setAccessible(true);
                return candidate;
            }
        }
        return null;
    }
}
