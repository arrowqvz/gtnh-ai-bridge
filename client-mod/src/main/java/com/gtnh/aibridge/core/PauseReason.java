package com.gtnh.aibridge.core;

/**
 * Reason why the AI bridge currently refuses to execute mutating actions.
 *
 * <p>
 * The constant names are part of `protocol/schema.json` ({@code definitions.PauseReason}) and are therefore serialised
 * verbatim into every response / event sent over the loopback bridge. Never rename an existing constant without
 * updating the protocol schema.
 * </p>
 */
public enum PauseReason {

    /** The bridge is active: AI actions are allowed to run. */
    NONE,

    /** Default state right after the mod is loaded, before the user ever pressed F8. */
    INITIAL_SAFE_DEFAULT,

    /** The user pressed the global F8 emergency takeover key. */
    USER_HOTKEY_F8,

    /** The client player died (or the death screen is open). */
    PLAYER_DIED,

    /** The client player changed dimension. */
    DIMENSION_CHANGED,

    /** The client world was unloaded / the local world was left. */
    WORLD_UNLOADED,

    /** The client disconnected from the server (or left the single player world). */
    DISCONNECTED,

    /** Pause requested explicitly through the bridge API ({@code set_paused}). */
    API_PAUSED;

    /**
     * Lenient lookup used when a value arrives over the wire.
     *
     * @param name constant name, case insensitive, may be {@code null}
     * @return the matching constant or {@code null} when the name is unknown
     */
    public static PauseReason fromName(String name) {
        if (name == null) {
            return null;
        }
        String trimmed = name.trim();
        for (PauseReason reason : values()) {
            if (reason.name().equalsIgnoreCase(trimmed)) {
                return reason;
            }
        }
        return null;
    }
}
