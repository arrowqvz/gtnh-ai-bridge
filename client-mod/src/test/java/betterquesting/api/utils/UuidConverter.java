package betterquesting.api.utils;

import java.util.UUID;

/**
 * <strong>Test only</strong> stub of the BetterQuesting {@code UuidConverter} helper.
 *
 * <p>
 * The production scanner calls {@code UuidConverter.encodeUuid(UUID)} reflectively for the wire representation of quest
 * / player ids.
 * </p>
 */
public final class UuidConverter {

    private UuidConverter() {}

    /**
     * @param uuid uuid to encode
     * @return the hyphen-less hexadecimal representation
     */
    public static String encodeUuid(UUID uuid) {
        return uuid == null ? "" : uuid.toString().replace("-", "");
    }
}
