package betterquesting.questing;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import betterquesting.api.quest.IQuest;

/**
 * <strong>Test only</strong> stub of the BetterQuesting {@code QuestDatabase} singleton.
 *
 * <p>
 * The production scanner reads {@code QuestDatabase.INSTANCE} reflectively and iterates {@code entrySet()}, so the stub
 * exposes exactly that (the real class implements {@code Map<UUID, IQuest>}).
 * </p>
 */
public final class QuestDatabase {

    /** The singleton field the scanner resolves. */
    public static final QuestDatabase INSTANCE = new QuestDatabase();

    private final Map<UUID, IQuest> quests = new LinkedHashMap<UUID, IQuest>();

    private QuestDatabase() {}

    /**
     * @param uuid quest id
     * @param quest quest implementation
     */
    public void put(UUID uuid, IQuest quest) {
        quests.put(uuid, quest);
    }

    /**
     * @return every registered quest
     */
    public Set<Map.Entry<UUID, IQuest>> entrySet() {
        return quests.entrySet();
    }

    /** Empties the database. */
    public void clear() {
        quests.clear();
    }
}
