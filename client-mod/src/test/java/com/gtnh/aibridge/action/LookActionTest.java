package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;

/**
 * Unit tests for {@code look_at} (§5.4.1): wire defaults, block-centre snapping, exact mode and smooth
 * interpolation.
 */
public class LookActionTest {

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
        host.eyeX = 0.5D;
        host.eyeY = 1.62D;
        host.eyeZ = 0.5D;
    }

    // ------------------------------------------------------------------
    // parameter parsing (§5.4.1)
    // ------------------------------------------------------------------

    @Test
    public void missingTargetIsRejected() {
        try {
            new LookAction(host, new JsonObject());
            fail("look_at needs pos or yaw+pitch");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("look_at"));
        }
    }

    @Test
    public void yawWithoutPitchIsRejected() {
        JsonObject params = new JsonObject();
        params.addProperty("yaw", 45.0F);
        try {
            new LookAction(host, params);
            fail("yaw alone is not enough");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("look_at"));
        }
    }

    @Test
    public void defaultsAreExactFalseAndTwentyFiveDegreesPerTick() {
        LookAction action = new LookAction(host, paramsWithPos(12, 64, -4));
        assertFalse(action.isExact());
        assertEquals(25.0F, action.getSpeedDegPerTick(), 0.0001F);
        assertNotNull(action.getTarget());
    }

    @Test
    public void integralPositionsAreSnappedToTheBlockCentre() {
        LookAction action = new LookAction(host, paramsWithPos(12, 64, -4));
        double[] target = action.getTarget();
        assertEquals(12.5D, target[0], 0.0001D);
        assertEquals(64.5D, target[1], 0.0001D);
        assertEquals(-3.5D, target[2], 0.0001D);
    }

    @Test
    public void fractionalPositionsAreUsedVerbatim() {
        JsonObject params = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(new JsonPrimitive(Double.valueOf(1.25D)));
        pos.add(new JsonPrimitive(Double.valueOf(2.5D)));
        pos.add(new JsonPrimitive(Double.valueOf(-3.75D)));
        params.add("pos", pos);
        LookAction action = new LookAction(host, params);
        double[] target = action.getTarget();
        assertEquals(1.25D, target[0], 0.0001D);
        assertEquals(2.5D, target[1], 0.0001D);
        assertEquals(-3.75D, target[2], 0.0001D);
    }

    @Test
    public void explicitSpeedAndExactFlagAreHonoured() {
        JsonObject params = paramsWithPos(12, 64, -4);
        params.addProperty("exact", true);
        params.addProperty("speedDegPerTick", 10.0D);
        LookAction action = new LookAction(host, params);
        assertTrue(action.isExact());
        assertEquals(10.0F, action.getSpeedDegPerTick(), 0.0001F);
        assertEquals(1, action.getMaxTicks());
    }

    @Test
    public void nonPositiveSpeedIsRejected() {
        JsonObject params = paramsWithPos(12, 64, -4);
        params.addProperty("speedDegPerTick", 0.0D);
        try {
            new LookAction(host, params);
            fail("speedDegPerTick must be positive");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("speedDegPerTick"));
        }
    }

    @Test
    public void pitchIsClampedToTheMinecraftRange() {
        JsonObject params = new JsonObject();
        params.addProperty("yaw", 90.0F);
        params.addProperty("pitch", 200.0F);
        params.addProperty("exact", true);
        LookAction action = new LookAction(host, params);
        assertTrue(action.tick());
        assertEquals(90.0F, host.yaw(), 0.0001F);
        assertEquals(90.0F, host.pitch(), 0.0001F);
    }

    // ------------------------------------------------------------------
    // exact mode
    // ------------------------------------------------------------------

    @Test
    public void exactModeFinishesInOneTick() {
        JsonObject params = paramsWithPos(5, 1, 0);
        params.addProperty("exact", true);
        LookAction action = new LookAction(host, params);

        assertTrue(action.tick());
        assertEquals(1, action.getTicks());
        // eye (0.5, 1.62, 0.5) -> block centre (5.5, 1.5, 0.5): +X means yaw -90, the block is slightly below the eye
        assertEquals(-90.0F, host.yaw(), 0.0001F);
        assertEquals(1.374D, host.pitch(), 0.01D);
        assertEquals(1, host.countCalls("setRotation"));
    }

    // ------------------------------------------------------------------
    // smooth interpolation
    // ------------------------------------------------------------------

    @Test
    public void smoothModeInterpolatesYawBySpeedDegPerTick() {
        LookAction action = new LookAction(host, paramsWithPos(5, 1, 0));

        assertFalse(action.tick());
        assertEquals(-25.0F, host.yaw(), 0.0001F);
        assertFalse(action.tick());
        assertEquals(-50.0F, host.yaw(), 0.0001F);
        assertFalse(action.tick());
        assertEquals(-75.0F, host.yaw(), 0.0001F);
        assertTrue(action.tick());
        assertEquals(-90.0F, host.yaw(), 0.0001F);
        assertEquals(4, action.getTicks());
    }

    @Test
    public void smoothModeTakesTheShortWayAround() {
        host.yaw = 170.0F;
        JsonObject params = new JsonObject();
        params.addProperty("yaw", -170.0F);
        params.addProperty("pitch", 0.0F);
        LookAction action = new LookAction(host, params);

        // 170 -> -170 is a 20 degree delta through 180, so a single 25 degree step reaches the target
        assertTrue(action.tick());
        assertEquals(-170.0F, host.yaw(), 0.0001F);
    }

    @Test
    public void smoothModeUsesTheEyeOriginFromTheHost() {
        // moving the eye down changes the pitch that is required to look at the same block
        host.eyeY = 4.0D;
        LookAction action = new LookAction(host, paramsWithPos(5, 1, 0));
        action.tick();
        // target block centre y = 1.5 is below the eye, so the pitch must be positive (looking down)
        assertTrue("pitch should look down when the target is below the eye", host.pitch() > 0.0F);
    }

    @Test
    public void resultDataReportsTheFinalRotation() {
        JsonObject params = paramsWithPos(5, 1, 0);
        params.addProperty("exact", true);
        LookAction action = new LookAction(host, params);
        action.tick();
        JsonObject data = action.resultData();
        assertEquals(-90.0F, data.get("yaw").getAsFloat(), 0.0001F);
        assertEquals(1, data.get("ticks").getAsInt());
        assertTrue(data.get("exact").getAsBoolean());
        assertEquals(25.0F, data.get("speedDegPerTick").getAsFloat(), 0.0001F);
    }

    @Test
    public void abortNeverTouchesTheRotation() {
        LookAction action = new LookAction(host, paramsWithPos(5, 1, 0));
        action.abort("test");
        assertEquals(0, action.getTicks());
        assertEquals(0, host.countCalls("setRotation"));
    }

    @Test
    public void nullHostIsRejected() {
        try {
            new LookAction(null, paramsWithPos(0, 0, 0));
            fail("host must not be null");
        } catch (IllegalArgumentException expected) {
            assertTrue(expected.getMessage().contains("host"));
        }
    }

    @Test
    public void wrapAngleMatchesTheVanillaHelper() {
        assertEquals(-10.0F, LookMath.wrapAngleTo180(350.0F), 0.0001F);
        assertEquals(170.0F, LookMath.wrapAngleTo180(-190.0F), 0.0001F);
        assertEquals(0.0F, LookMath.wrapAngleTo180(360.0F), 0.0001F);
        assertEquals(-180.0F, LookMath.wrapAngleTo180(180.0F), 0.0001F);
    }

    @Test
    public void yawConventionMatchesMinecraft() {
        assertEquals(0.0F, LookMath.yawTo(0.0D, 5.0D), 0.0001F);
        assertEquals(-90.0F, LookMath.yawTo(5.0D, 0.0D), 0.0001F);
        assertEquals(90.0F, LookMath.yawTo(-5.0D, 0.0D), 0.0001F);
        assertEquals(180.0F, Math.abs(LookMath.yawTo(0.0D, -5.0D)), 0.0001F);
        assertTrue(Float.isNaN(LookMath.yawTo(0.0D, 0.0D)));
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    static JsonObject paramsWithPos(int x, int y, int z) {
        JsonObject params = new JsonObject();
        JsonArray pos = new JsonArray();
        pos.add(new JsonPrimitive(Integer.valueOf(x)));
        pos.add(new JsonPrimitive(Integer.valueOf(y)));
        pos.add(new JsonPrimitive(Integer.valueOf(z)));
        params.add("pos", pos);
        return params;
    }

    @Test
    public void targetGetterIsDefensiveCopy() {
        LookAction action = new LookAction(host, paramsWithPos(1, 2, 3));
        double[] first = action.getTarget();
        first[0] = 999.0D;
        assertEquals(1.5D, action.getTarget()[0], 0.0001D);
    }
}
