package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Test;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;

/**
 * Unit tests for the strict wire {@code params} reader.
 *
 * <p>
 * These tests pin the {@code exclude_defaults=True} semantics of §5.4: absent fields (the Python layer omits every
 * value equal to its default) must resolve to the documented defaults, while malformed values must raise
 * {@link IllegalArgumentException} so {@code MainThreadTaskQueue} can answer with {@code INVALID_REQUEST}.
 * </p>
 */
public class ActionParamsTest {

    @Test
    public void missingOptionalFieldsUseTheirDefaults() {
        ActionParams params = ActionParams.of(new JsonObject());
        assertEquals(10, params.optInt("ticks", 10));
        assertFalse(params.optBoolean("sprint", false));
        assertEquals(25.0D, params.optDouble("speedDegPerTick", 25.0D), 0.0D);
        assertEquals("fallback", params.optString("direction", "fallback"));
    }

    @Test
    public void explicitJsonNullIsTreatedAsAbsent() {
        JsonObject raw = new JsonObject();
        raw.add("ticks", JsonNull.INSTANCE);
        raw.add("exact", JsonNull.INSTANCE);
        ActionParams params = ActionParams.of(raw);
        assertFalse(params.has("ticks"));
        assertFalse(params.has("exact"));
        assertEquals(10, params.optInt("ticks", 10));
        assertFalse(params.optBoolean("exact", false));
        assertNull(params.optVec3("pos"));
    }

    @Test
    public void nullParamsObjectBehavesLikeEmptyParams() {
        ActionParams params = ActionParams.of(null);
        assertFalse(params.has("slot"));
        assertNull(params.optionalInt("slot"));
    }

    @Test
    public void integralNumbersAreAcceptedAndFractionalIntsAreRejected() {
        JsonObject raw = new JsonObject();
        raw.addProperty("ticks", 12);
        raw.addProperty("maxTicks", 200.0D);
        raw.addProperty("bad", 12.5D);
        ActionParams params = ActionParams.of(raw);
        assertEquals(12, params.optInt("ticks", 0));
        assertEquals(200, params.optInt("maxTicks", 0));
        try {
            params.optInt("bad", 0);
            fail("a fractional integer must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("bad"));
        }
    }

    @Test
    public void booleanFieldsRequireRealBooleans() {
        JsonObject raw = new JsonObject();
        raw.addProperty("exact", "yes");
        ActionParams params = ActionParams.of(raw);
        try {
            params.optBoolean("exact", false);
            fail("a string must not be accepted as boolean");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("exact"));
        }

        JsonObject numeric = new JsonObject();
        numeric.addProperty("sneak", 1);
        try {
            ActionParams.of(numeric).optBoolean("sneak", false);
            fail("a number must not be accepted as boolean");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("sneak"));
        }
    }

    @Test
    public void rangeValidationReportsTheFieldName() {
        JsonObject raw = new JsonObject();
        raw.addProperty("ticks", 201);
        try {
            ActionParams.of(raw).optIntInRange("ticks", 10, 1, 200);
            fail("out of range values must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("ticks"));
            assertTrue(expected.getMessage().contains("200"));
        }
    }

    @Test
    public void requiredFieldsMustBePresent() {
        try {
            ActionParams.of(new JsonObject()).requiredIntInRange("slot", 0, 8);
            fail("a missing required field must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("slot"));
        }
        try {
            ActionParams.of(new JsonObject()).requiredString("expectedBlock");
            fail("a missing required string must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("expectedBlock"));
        }
    }

    @Test
    public void vectorsMustHaveExactlyThreeNumbers() {
        JsonObject raw = new JsonObject();
        JsonArray twoEntries = new JsonArray();
        twoEntries.add(new JsonPrimitive(Integer.valueOf(1)));
        twoEntries.add(new JsonPrimitive(Integer.valueOf(2)));
        raw.add("pos", twoEntries);
        try {
            ActionParams.of(raw).optVec3("pos");
            fail("a 2 element vector must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("pos"));
        }

        JsonObject withText = new JsonObject();
        JsonArray text = new JsonArray();
        text.add(new JsonPrimitive("a"));
        text.add(new JsonPrimitive("b"));
        text.add(new JsonPrimitive("c"));
        withText.add("pos", text);
        try {
            ActionParams.of(withText).optVec3("pos");
            fail("non numeric vector entries must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("pos"));
        }
    }

    @Test
    public void blockPositionsMustBeIntegral() {
        JsonObject raw = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(new JsonPrimitive(Integer.valueOf(12)));
        pos.add(new JsonPrimitive(Double.valueOf(64.5D)));
        pos.add(new JsonPrimitive(Integer.valueOf(-4)));
        raw.add("pos", pos);
        try {
            ActionParams.of(raw).optIntVec3("pos");
            fail("fractional block coordinates must be rejected");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("pos"));
        }
    }

    @Test
    public void integralVectorDetectionMatchesTheBlockCentreRule() {
        assertTrue(ActionParams.isIntegralVec3(new double[] { 12.0D, 64.0D, -4.0D }));
        assertFalse(ActionParams.isIntegralVec3(new double[] { 12.0D, 64.5D, -4.0D }));
        assertFalse(ActionParams.isIntegralVec3(new double[] { 12.0D, 64.0D }));
        assertFalse(ActionParams.isIntegralVec3(null));
        assertTrue(ActionParams.isIntegral(3.0D));
        assertFalse(ActionParams.isIntegral(3.0001D));
        assertFalse(ActionParams.isIntegral(Double.NaN));
        assertFalse(ActionParams.isIntegral(Double.POSITIVE_INFINITY));
    }
}
