package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import java.util.UUID;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import betterquesting.api.api.QuestingAPI;
import betterquesting.api.quest.IQuest;
import betterquesting.questing.QuestDatabase;

/**
 * Unit tests for the reflection based {@link QuestProgressScanner} (1.1.0).
 *
 * <p>
 * The {@code betterquesting.*} classes used here are <strong>test only stubs</strong> in the test source set that mirror
 * the surface the scanner resolves at runtime; the production code has zero compile time dependency on BetterQuesting.
 * </p>
 */
public class QuestProgressScannerTest {

    private static final UUID PLAYER = UUID.fromString("11111111-2222-3333-4444-555555555555");
    private static final UUID QUEST_A = UUID.fromString("aaaaaaaa-0000-0000-0000-000000000001");
    private static final UUID QUEST_B = UUID.fromString("bbbbbbbb-0000-0000-0000-000000000002");

    private QuestProgressScanner scanner;

    @Before
    public void setUp() {
        scanner = new QuestProgressScanner();
        QuestDatabase.INSTANCE.clear();
        QuestingAPI.questingUuid = PLAYER;
        QuestingAPI.returnNull = false;
    }

    @Test
    public void reportsTheQuestProgressOfThePlayer() {
        QuestDatabase.INSTANCE.put(QUEST_A, new FixedQuest(true, true, false));
        QuestDatabase.INSTANCE.put(QUEST_B, new FixedQuest(false, true, true));

        JsonObject progress = scanner.scan(new Object());

        assertTrue(progress.get("available").getAsBoolean());
        assertEquals("betterquesting", progress.get("mod").getAsString());
        assertEquals(PLAYER.toString().replace("-", ""), progress.get("playerUuid").getAsString());
        assertEquals(2, progress.get("questCount").getAsInt());
        assertEquals(1, progress.get("completedCount").getAsInt());
        assertEquals(2, progress.get("unlockedCount").getAsInt());
        assertEquals(1, progress.get("claimableCount").getAsInt());

        JsonArray quests = progress.getAsJsonArray("quests");
        assertEquals(2, quests.size());
        // sorted by id so consecutive snapshots stay diff friendly
        JsonObject first = quests.get(0).getAsJsonObject();
        assertEquals(QUEST_A.toString().replace("-", ""), first.get("id").getAsString());
        assertTrue(first.get("isComplete").getAsBoolean());
        assertTrue(first.get("isUnlocked").getAsBoolean());
        assertFalse(first.get("canClaim").getAsBoolean());

        JsonObject second = quests.get(1).getAsJsonObject();
        assertEquals(QUEST_B.toString().replace("-", ""), second.get("id").getAsString());
        assertFalse(second.get("isComplete").getAsBoolean());
        assertTrue(second.get("canClaim").getAsBoolean());
    }

    @Test
    public void aThrowingQuestOnlyNullsItsOwnFlag() {
        QuestDatabase.INSTANCE.put(QUEST_A, new ThrowingQuest());

        JsonObject progress = scanner.scan(new Object());

        assertTrue(progress.get("available").getAsBoolean());
        JsonObject quest = progress.getAsJsonArray("quests").get(0).getAsJsonObject();
        assertEquals(QUEST_A.toString().replace("-", ""), quest.get("id").getAsString());
        assertTrue(quest.get("isComplete").isJsonNull());
        assertTrue(quest.get("isUnlocked").isJsonNull());
        assertTrue(quest.get("canClaim").isJsonNull());
    }

    @Test
    public void missingPlayerIsUnavailable() {
        JsonObject progress = scanner.scan(null);
        assertFalse(progress.get("available").getAsBoolean());
        assertTrue(progress.get("reason").getAsString().contains("player"));
        assertEquals(0, progress.getAsJsonArray("quests").size());
    }

    @Test
    public void anUninitialisedQuestingApiIsUnavailable() {
        QuestingAPI.returnNull = true;
        JsonObject progress = scanner.scan(new Object());
        assertFalse(progress.get("available").getAsBoolean());
        assertTrue(progress.get("reason").getAsString().contains("getQuestingUUID"));
    }

    @Test
    public void anEmptyDatabaseIsStillAvailable() {
        JsonObject progress = scanner.scan(new Object());
        assertTrue(progress.get("available").getAsBoolean());
        assertEquals(0, progress.get("questCount").getAsInt());
        assertEquals(0, progress.getAsJsonArray("quests").size());
    }

    @Test
    public void theQuestListIsBounded() {
        for (int index = 0; index < QuestProgressScanner.MAX_QUESTS + 10; index++) {
            QuestDatabase.INSTANCE
                    .put(new UUID(0L, index + 1L), new FixedQuest(index % 2 == 0, true, false));
        }
        JsonObject progress = scanner.scan(new Object());
        assertTrue(progress.get("available").getAsBoolean());
        assertEquals(QuestProgressScanner.MAX_QUESTS, progress.getAsJsonArray("quests").size());
    }

    @Test
    public void betterQuestingIsDetectedThroughTheStubClasspath() {
        assertTrue("the test source set provides the API stubs", QuestProgressScanner.isModPresent());
    }

    @Test
    public void documentIsNeverNull() {
        assertNotNull(scanner.scan(null));
        assertNotNull(scanner.scan(new Object()));
    }

    /** Quest with fixed answers. */
    private static final class FixedQuest implements IQuest {

        private final boolean complete;
        private final boolean unlocked;
        private final boolean claimable;

        private FixedQuest(boolean complete, boolean unlocked, boolean claimable) {
            this.complete = complete;
            this.unlocked = unlocked;
            this.claimable = claimable;
        }

        @Override
        public boolean isComplete(UUID uuid) {
            return complete;
        }

        @Override
        public boolean isUnlocked(UUID uuid) {
            return unlocked;
        }

        @Override
        public boolean canClaim(UUID uuid) {
            return claimable;
        }
    }

    /** Quest whose answers always throw. */
    private static final class ThrowingQuest implements IQuest {

        @Override
        public boolean isComplete(UUID uuid) {
            throw new IllegalStateException("broken quest");
        }

        @Override
        public boolean isUnlocked(UUID uuid) {
            throw new IllegalStateException("broken quest");
        }

        @Override
        public boolean canClaim(UUID uuid) {
            throw new IllegalStateException("broken quest");
        }
    }
}
