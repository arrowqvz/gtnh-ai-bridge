package com.gtnh.aibridge.core;

/**
 * Structured failure raised by an atomic action so the bridge can answer with the exact protocol error code.
 *
 * <p>
 * Per {@code protocol/ARCHITECTURE_CONTRACT.md} §5.1 an {@code ActionFailureException} carries a
 * {@link #getErrorCode() error code} that {@link MainThreadTaskQueue} copies verbatim into
 * {@code response.error.code}. The code <strong>must</strong> stay inside the {@code schema.json}
 * {@code serverToClientResponse.error.code} enum ({@code ACTION_TIMEOUT}, {@code EXECUTION_ERROR},
 * {@code INVALID_REQUEST}, {@code NOT_IN_WORLD}, ...), therefore every constructor value is normalised through
 * {@link #normalizeErrorCode(String)} and unknown values degrade to {@link #EXECUTION_ERROR} instead of leaking an
 * out-of-schema string to the Python layer.
 * </p>
 *
 * <p>
 * The exception deliberately extends {@link RuntimeException} and <strong>not</strong>
 * {@link IllegalArgumentException}: {@link MainThreadTaskQueue} maps a plain {@code IllegalArgumentException} thrown
 * while parsing {@code params} to {@code INVALID_REQUEST}, while an {@code ActionFailureException} keeps the code the
 * action author chose.
 * </p>
 */
public class ActionFailureException extends RuntimeException {

    /** Error code: malformed / missing action parameters. */
    public static final String INVALID_REQUEST = "INVALID_REQUEST";
    /** Error code: the target block is outside the player's reach distance. */
    public static final String OUT_OF_REACH = "OUT_OF_REACH";
    /** Error code: the action did not finish in the allotted ticks. */
    public static final String ACTION_TIMEOUT = "ACTION_TIMEOUT";
    /** Error code: the action itself failed (missing target, unexpected state). */
    public static final String EXECUTION_ERROR = "EXECUTION_ERROR";
    /** Error code: no world / player is loaded any more. */
    public static final String NOT_IN_WORLD = "NOT_IN_WORLD";
    /** Error code: the bridge is paused. */
    public static final String AI_PAUSED = "AI_PAUSED";
    /** Error code: the action was aborted (stop_all / pause). */
    public static final String ACTION_ABORTED = "ACTION_ABORTED";
    /** Error code: the command is not known. */
    public static final String UNKNOWN_COMMAND = "UNKNOWN_COMMAND";

    /** Every error code accepted by {@code protocol/schema.json}. */
    private static final String[] KNOWN_ERROR_CODES = { AI_PAUSED, NOT_IN_WORLD, INVALID_REQUEST, UNKNOWN_COMMAND,
            ACTION_ABORTED, ACTION_TIMEOUT, OUT_OF_REACH, EXECUTION_ERROR };

    private static final long serialVersionUID = 1L;

    private final String errorCode;

    /**
     * @param errorCode protocol error code (see {@code schema.json}); {@code null} / unknown values fall back to
     *        {@link #EXECUTION_ERROR}
     * @param message human readable detail forwarded to the AI client
     */
    public ActionFailureException(String errorCode, String message) {
        this(errorCode, message, null);
    }

    /**
     * @param errorCode protocol error code (see {@code schema.json})
     * @param message human readable detail forwarded to the AI client
     * @param cause optional cause
     */
    public ActionFailureException(String errorCode, String message, Throwable cause) {
        super(message == null ? "" : message, cause);
        this.errorCode = normalizeErrorCode(errorCode);
    }

    /**
     * @return the protocol error code, never {@code null} and always inside the {@code schema.json} enum
     */
    public String getErrorCode() {
        return errorCode;
    }

    // ------------------------------------------------------------------
    // Factories
    // ------------------------------------------------------------------

    /**
     * @param message detail
     * @return a failure answered with {@code INVALID_REQUEST}
     */
    public static ActionFailureException invalidRequest(String message) {
        return new ActionFailureException(INVALID_REQUEST, message);
    }

    /**
     * @param message detail
     * @return a failure answered with {@code ACTION_TIMEOUT}
     */
    public static ActionFailureException timeout(String message) {
        return new ActionFailureException(ACTION_TIMEOUT, message);
    }

    /**
     * @param message detail
     * @return a failure answered with {@code EXECUTION_ERROR}
     */
    public static ActionFailureException executionError(String message) {
        return new ActionFailureException(EXECUTION_ERROR, message);
    }

    /**
     * @param message detail
     * @return a failure answered with {@code OUT_OF_REACH}
     */
    public static ActionFailureException outOfReach(String message) {
        return new ActionFailureException(OUT_OF_REACH, message);
    }

    /**
     * @param message detail
     * @return a failure answered with {@code NOT_IN_WORLD}
     */
    public static ActionFailureException notInWorld(String message) {
        return new ActionFailureException(NOT_IN_WORLD, message);
    }

    /**
     * Normalises a wire error code: trims, upper-cases and rejects anything outside the protocol enum so the bridge
     * can never emit a code the Python client would refuse to parse.
     *
     * @param code candidate code, may be {@code null}
     * @return a valid {@code schema.json} error code
     */
    public static String normalizeErrorCode(String code) {
        if (code == null) {
            return EXECUTION_ERROR;
        }
        String trimmed = code.trim();
        if (trimmed.isEmpty()) {
            return EXECUTION_ERROR;
        }
        for (String known : KNOWN_ERROR_CODES) {
            if (known.equalsIgnoreCase(trimmed)) {
                return known;
            }
        }
        return EXECUTION_ERROR;
    }
}
