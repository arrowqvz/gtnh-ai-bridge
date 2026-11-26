package betterquesting.api.quest;

import java.util.UUID;

/**
 * <strong>Test only</strong> stub of the BetterQuesting {@code IQuest} interface.
 *
 * <p>
 * The production scanner only ever touches {@code isComplete(UUID)}, {@code isUnlocked(UUID)} and
 * {@code canClaim(UUID)} through reflection, so this stub pins exactly that surface.
 * </p>
 */
public interface IQuest {

    /**
     * @param uuid questing uuid of the player
     * @return whether the quest is completed
     */
    boolean isComplete(UUID uuid);

    /**
     * @param uuid questing uuid of the player
     * @return whether the quest is unlocked
     */
    boolean isUnlocked(UUID uuid);

    /**
     * @param uuid questing uuid of the player
     * @return whether the reward can be claimed
     */
    boolean canClaim(UUID uuid);
}
