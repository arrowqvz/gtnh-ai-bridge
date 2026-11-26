package com.gtnh.aibridge.action;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;

/**
 * Strict, side effect free reader for the {@code params} object of an {@code action} request.
 *
 * <p>
 * Every refusal is reported as an {@link IllegalArgumentException}; {@link com.gtnh.aibridge.core.MainThreadTaskQueue}
 * turns that into {@code error.code = "INVALID_REQUEST"} (§5.1), which is exactly what the Python planner expects from a
 * locally rejected parameter set.
 * </p>
 *
 * <p>
 * <strong>Wire defaults (§5.4):</strong> the Python layer serialises with {@code exclude_defaults=True}, so a field
 * equal to its default is simply <em>absent</em> from the JSON. Therefore "missing" must never be an error for an
 * optional field and must always resolve to the documented default. {@link #has(String)} treats an explicit JSON
 * {@code null} exactly like a missing field.
 * </p>
 */
public final class ActionParams {

    private final JsonObject params;

    private ActionParams(JsonObject params) {
        this.params = params == null ? new JsonObject() : params;
    }

    /**
     * @param params raw {@code params} object, may be {@code null}
     * @return a reader over the given object
     */
    public static ActionParams of(JsonObject params) {
        return new ActionParams(params);
    }

    // ------------------------------------------------------------------
    // Presence
    // ------------------------------------------------------------------

    /**
     * @param key field name
     * @return {@code true} when the field is present and not a JSON {@code null}
     */
    public boolean has(String key) {
        JsonElement element = params.get(key);
        return element != null && !element.isJsonNull();
    }

    /**
     * @param key field name
     * @return the raw element or {@code null} when absent / JSON {@code null}
     */
    public JsonElement get(String key) {
        JsonElement element = params.get(key);
        if (element == null || element.isJsonNull()) {
            return null;
        }
        return element;
    }

    // ------------------------------------------------------------------
    // Scalars
    // ------------------------------------------------------------------

    /**
     * @param key field name
     * @param fallback value used when the field is absent (§5.4 default)
     * @return the string value
     * @throws IllegalArgumentException when the field is present but not a string
     */
    public String optString(String key, String fallback) {
        JsonElement element = get(key);
        if (element == null) {
            return fallback;
        }
        if (!element.isJsonPrimitive()) {
            throw new IllegalArgumentException("params." + key + " must be a string");
        }
        return element.getAsString();
    }

    /**
     * @param key field name
     * @return the string value
     * @throws IllegalArgumentException when the field is absent or not a string
     */
    public String requiredString(String key) {
        if (!has(key)) {
            throw new IllegalArgumentException("params." + key + " is required");
        }
        return optString(key, null);
    }

    /**
     * @param key field name
     * @param fallback value used when the field is absent (§5.4 default)
     * @return the boolean value
     * @throws IllegalArgumentException when the field is present but not a boolean
     */
    public boolean optBoolean(String key, boolean fallback) {
        JsonElement element = get(key);
        if (element == null) {
            return fallback;
        }
        if (!element.isJsonPrimitive() || !((JsonPrimitive) element).isBoolean()) {
            throw new IllegalArgumentException("params." + key + " must be a boolean");
        }
        return element.getAsBoolean();
    }

    /**
     * @param key field name
     * @return the integer value or {@code null} when absent
     * @throws IllegalArgumentException when the field is present but not an integral number
     */
    public Integer optionalInt(String key) {
        JsonElement element = get(key);
        if (element == null) {
            return null;
        }
        return Integer.valueOf(intOf(element, key));
    }

    /**
     * @param key field name
     * @param fallback value used when the field is absent (§5.4 default)
     * @return the integer value
     * @throws IllegalArgumentException when the field is present but not an integral number
     */
    public int optInt(String key, int fallback) {
        Integer value = optionalInt(key);
        return value == null ? fallback : value.intValue();
    }

    /**
     * @param key field name
     * @return the required integer value
     * @throws IllegalArgumentException when the field is absent or not an integral number
     */
    public int requiredInt(String key) {
        if (!has(key)) {
            throw new IllegalArgumentException("params." + key + " is required");
        }
        return optInt(key, 0);
    }

    /**
     * @param key field name
     * @param fallback value used when the field is absent
     * @param min lower bound (inclusive)
     * @param max upper bound (inclusive)
     * @return the integer value
     * @throws IllegalArgumentException when the field is present but malformed or out of range
     */
    public int optIntInRange(String key, int fallback, int min, int max) {
        int value = optInt(key, fallback);
        if (value < min || value > max) {
            throw new IllegalArgumentException("params." + key + " must be within [" + min + ".." + max + "]");
        }
        return value;
    }

    /**
     * @param key field name
     * @param min lower bound (inclusive)
     * @param max upper bound (inclusive)
     * @return the required integer value
     * @throws IllegalArgumentException when the field is absent, malformed or out of range
     */
    public int requiredIntInRange(String key, int min, int max) {
        if (!has(key)) {
            throw new IllegalArgumentException("params." + key + " is required");
        }
        return optIntInRange(key, 0, min, max);
    }

    /**
     * @param key field name
     * @return the double value or {@code null} when absent
     * @throws IllegalArgumentException when the field is present but not a number
     */
    public Double optionalDouble(String key) {
        JsonElement element = get(key);
        if (element == null) {
            return null;
        }
        return Double.valueOf(doubleOf(element, key));
    }

    /**
     * @param key field name
     * @param fallback value used when the field is absent (§5.4 default)
     * @return the double value
     * @throws IllegalArgumentException when the field is present but not a number
     */
    public double optDouble(String key, double fallback) {
        Double value = optionalDouble(key);
        return value == null ? fallback : value.doubleValue();
    }

    /**
     * @param key field name
     * @param fallback value used when the field is absent
     * @param min lower bound (inclusive)
     * @param max upper bound (inclusive)
     * @return the double value
     * @throws IllegalArgumentException when the field is present but malformed or out of range
     */
    public double optDoubleInRange(String key, double fallback, double min, double max) {
        double value = optDouble(key, fallback);
        if (value < min || value > max) {
            throw new IllegalArgumentException("params." + key + " must be within [" + min + ".." + max + "]");
        }
        return value;
    }

    // ------------------------------------------------------------------
    // Vectors
    // ------------------------------------------------------------------

    /**
     * Reads a 3 element numeric vector (e.g. {@code look_at.pos}).
     *
     * @param key field name
     * @return the vector or {@code null} when the field is absent
     * @throws IllegalArgumentException when the field is present but not exactly 3 numbers
     */
    public double[] optVec3(String key) {
        JsonElement element = get(key);
        if (element == null) {
            return null;
        }
        if (!element.isJsonArray()) {
            throw new IllegalArgumentException("params." + key + " must be an array of 3 numbers");
        }
        JsonArray array = element.getAsJsonArray();
        if (array.size() != 3) {
            throw new IllegalArgumentException("params." + key + " must contain exactly 3 numbers");
        }
        double[] vector = new double[3];
        for (int index = 0; index < 3; index++) {
            vector[index] = doubleOf(array.get(index), key + "[" + index + "]");
        }
        return vector;
    }

    /**
     * Reads a 3 element block position (e.g. {@code mine_block.pos}); fractional values are rejected because a block
     * position must be integral.
     *
     * @param key field name
     * @return the position or {@code null} when the field is absent
     * @throws IllegalArgumentException when the field is present but not exactly 3 integral numbers
     */
    public int[] optIntVec3(String key) {
        double[] vector = optVec3(key);
        if (vector == null) {
            return null;
        }
        int[] position = new int[3];
        for (int index = 0; index < 3; index++) {
            if (!isIntegral(vector[index])) {
                throw new IllegalArgumentException("params." + key + "[" + index + "] must be an integer");
            }
            position[index] = (int) Math.round(vector[index]);
        }
        return position;
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------

    /**
     * @param value number to test
     * @return {@code true} when the number has no fractional part
     */
    public static boolean isIntegral(double value) {
        return !Double.isNaN(value) && !Double.isInfinite(value) && Math.rint(value) == value;
    }

    /**
     * @param vector vector to test
     * @return {@code true} when all three components are integral (i.e. the value is a block coordinate)
     */
    public static boolean isIntegralVec3(double[] vector) {
        if (vector == null || vector.length != 3) {
            return false;
        }
        for (double component : vector) {
            if (!isIntegral(component)) {
                return false;
            }
        }
        return true;
    }

    private static int intOf(JsonElement element, String key) {
        double value = doubleOf(element, key);
        if (!isIntegral(value)) {
            throw new IllegalArgumentException("params." + key + " must be an integer");
        }
        if (value < Integer.MIN_VALUE || value > Integer.MAX_VALUE) {
            throw new IllegalArgumentException("params." + key + " is out of range");
        }
        return (int) Math.round(value);
    }

    private static double doubleOf(JsonElement element, String key) {
        if (element == null || !element.isJsonPrimitive()) {
            throw new IllegalArgumentException("params." + key + " must be a number");
        }
        JsonPrimitive primitive = (JsonPrimitive) element;
        if (primitive.isBoolean()) {
            throw new IllegalArgumentException("params." + key + " must be a number");
        }
        if (primitive.isNumber()) {
            double value = primitive.getAsDouble();
            if (Double.isNaN(value) || Double.isInfinite(value)) {
                throw new IllegalArgumentException("params." + key + " must be a finite number");
            }
            return value;
        }
        // tolerate a numeric string, Gson 2.2.4 throws NumberFormatException for anything else
        try {
            double value = Double.parseDouble(primitive.getAsString().trim());
            if (Double.isNaN(value) || Double.isInfinite(value)) {
                throw new IllegalArgumentException("params." + key + " must be a finite number");
            }
            return value;
        } catch (NumberFormatException notANumber) {
            throw new IllegalArgumentException("params." + key + " must be a number");
        }
    }
}
