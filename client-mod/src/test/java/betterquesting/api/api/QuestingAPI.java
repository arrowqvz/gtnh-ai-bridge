package betterquesting.api.api;

import java.util.UUID;

/**
 * <strong>Test only</strong> stub of the BetterQuesting questing API entry point.
 *
 * <p>
 * It mirrors the shape the production {@link com.gtnh.aibridge.core.QuestProgressScanner} resolves through reflection
 * ({@code betterquesting.api.api.QuestingAPI.getQuestingUUID(player)}), so the scanner can be unit tested without the
 * real mod on the classpath. It is never shipped in the mod jar (test source set only).
 * </p>
 */
public final class QuestingAPI {

    /** Questing uuid reported for any non {@code null} player. */
    public static UUID questingUuid = UUID.fromString("00000000-0000-0000-0000-000000000001");

    /** When {@code true}, {@link #getQuestingUUID(Object)} returns {@code null} (uninitialised API simulation). */
    public static boolean returnNull;

    private QuestingAPI() {}

    /**
     * @param player the client player
     * @return the configured questing uuid
     */
    public static UUID getQuestingUUID(Object player) {
        if (player == null || returnNull) {
            return null;
        }
        return questingUuid;
    }
}
