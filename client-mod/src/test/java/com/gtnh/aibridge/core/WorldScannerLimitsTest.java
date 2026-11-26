package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/**
 * 1.1.0 limits of the nearby block scan and of the entity scans.
 *
 * <p>
 * The clamp helpers are pure so they can be verified without a running Minecraft client; the actual world traversal of
 * {@link WorldScanner} is exercised in game.
 * </p>
 */
public class WorldScannerLimitsTest {

    @Test
    public void documentedDefaultsAreRaised() {
        assertEquals(8, WorldScanner.DEFAULT_RADIUS);
        assertEquals(32, WorldScanner.MAX_RADIUS);
        assertEquals(64, WorldScanner.DEFAULT_MAX_BLOCKS);
        assertEquals(1024, WorldScanner.MAX_BLOCKS);
        assertEquals(16.0D, WorldScanner.NEARBY_ENTITY_RADIUS, 0.0001D);
    }

    @Test
    public void radiusIsClampedToTheDocumentedBounds() {
        assertEquals(WorldScanner.DEFAULT_RADIUS, WorldScanner.clampRadius(0));
        assertEquals(WorldScanner.DEFAULT_RADIUS, WorldScanner.clampRadius(-5));
        assertEquals(1, WorldScanner.clampRadius(1));
        assertEquals(12, WorldScanner.clampRadius(12));
        assertEquals(WorldScanner.MAX_RADIUS, WorldScanner.clampRadius(1000));
    }

    @Test
    public void maxBlocksIsClampedToTheDocumentedBounds() {
        assertEquals(WorldScanner.DEFAULT_MAX_BLOCKS, WorldScanner.clampMaxBlocks(0));
        assertEquals(WorldScanner.DEFAULT_MAX_BLOCKS, WorldScanner.clampMaxBlocks(-1));
        assertEquals(1, WorldScanner.clampMaxBlocks(1));
        assertEquals(99, WorldScanner.clampMaxBlocks(99));
        assertEquals(WorldScanner.MAX_BLOCKS, WorldScanner.clampMaxBlocks(99999));
    }

    @Test
    public void theCeilingIsAlwaysAtLeastTheDefault() {
        assertTrue(WorldScanner.MAX_RADIUS >= WorldScanner.DEFAULT_RADIUS);
        assertTrue(WorldScanner.MAX_BLOCKS >= WorldScanner.DEFAULT_MAX_BLOCKS);
    }
}
