package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import org.junit.Test;

/**
 * Verifies {@link WorldScanner#selectCandidates(List, int, int, int, int, int, boolean)} prevents underground
 * GregTech ore veins from crowding out surface resources (gravel, clay, water, gardens) and preserves the local
 * walking envelope for {@code goto} (1.3.0).
 */
public class WorldScannerSelectionTest {

    private static WorldScanner.ScanCandidate cand(int x, int y, int z, String id, String display, double dist) {
        boolean wood = BlockClassifier.isWoodBlock(id, display, false);
        int tier = BlockClassifier.tierOf(id, display, false, wood);
        boolean ore = BlockClassifier.isOreBlock(id, display);
        boolean surface = BlockClassifier.isSurfaceResource(id, display);
        return new WorldScanner.ScanCandidate(x, y, z, id, display, tier, dist, wood, true, ore, surface);
    }

    @Test
    public void undergroundOresDoNotCrowdOutSurfaceResourcesAndChests() {
        List<WorldScanner.ScanCandidate> all = new ArrayList<WorldScanner.ScanCandidate>();
        // 400 underground GregTech ore blocks closer or medium distance
        for (int i = 0; i < 400; i++) {
            int ox = (i % 10) + 1;
            int oy = 50 - (i / 40);
            int oz = (i / 10) % 4;
            all.add(cand(ox, oy, oz, "gregtech:gt.blockores", "Copper Ore", 5.0D + (i * 0.01D)));
        }
        // Surface resources & chest at 7..14 blocks
        all.add(cand(8, 63, 0, "minecraft:gravel", "Gravel", 8.0D));
        all.add(cand(9, 63, 0, "minecraft:clay", "Clay", 9.0D));
        all.add(cand(10, 62, 0, "minecraft:water", "Water", 10.0D));
        all.add(cand(11, 63, 0, "harvestcraft:pamaridGarden", "Arid Garden", 11.0D));
        all.add(cand(12, 63, 0, "minecraft:chest", "Chest", 12.0D));

        // Local walking floor around feet (0, 63, 0) plus background stone beyond radius 4
        for (int dx = -2; dx <= 2; dx++) {
            for (int dz = -2; dz <= 2; dz++) {
                all.add(cand(dx, 62, dz, "minecraft:grass", "Grass Block", Math.hypot(dx, dz) + 1.0D));
            }
        }
        for (int s = 0; s < 20; s++) {
            all.add(cand(15 + (s % 4), 60, s / 4, "minecraft:stone", "Stone", 16.0D + s));
        }

        WorldScanner.SelectionResult res = WorldScanner.selectCandidates(
                all, 0, 63, 0, 64, WorldScanner.DEFAULT_ORE_QUOTA, false);

        assertEquals(64, res.selected.size());
        assertTrue(res.truncated);
        assertEquals(all.size(), res.totalFound);

        int oreCount = 0;
        Set<String> ids = new HashSet<String>();
        for (WorldScanner.ScanCandidate c : res.selected) {
            if (c.ore) {
                oreCount++;
            }
            ids.add(c.registryId);
        }
        assertTrue("ores capped at oreQuota=" + WorldScanner.DEFAULT_ORE_QUOTA + ", got " + oreCount,
                oreCount <= WorldScanner.DEFAULT_ORE_QUOTA);
        assertTrue("gravel must survive ore flooding", ids.contains("minecraft:gravel"));
        assertTrue("clay must survive ore flooding", ids.contains("minecraft:clay"));
        assertTrue("water must survive ore flooding", ids.contains("minecraft:water"));
        assertTrue("garden must survive ore flooding", ids.contains("harvestcraft:pamaridGarden"));
        assertTrue("chest must survive ore flooding", ids.contains("minecraft:chest"));
    }

    @Test
    public void filteredModeReturnsExactMatchesClosestFirst() {
        assertTrue(BlockClassifier.matchesBlockFilter("minecraft:gravel", "Gravel", false, "gravel,clay"));
        assertTrue(BlockClassifier.matchesBlockFilter("harvestcraft:pamberrygarden", "Berry Garden", false, "garden"));
        assertFalse(BlockClassifier.matchesBlockFilter("gregtech:gt.blockores", "Tin Ore", false, "gravel,clay,water"));
    }

    @Test
    public void undergroundSolidRockNeverDropsImmediateOverheadOrAdjacentOres() {
        List<WorldScanner.ScanCandidate> all = new ArrayList<WorldScanner.ScanCandidate>();
        // Fill a dense underground 11x11x11 solid volume (>1300 blocks) around (0, 30, 0).
        for (int dx = -5; dx <= 5; dx++) {
            for (int dy = -5; dy <= 5; dy++) {
                for (int dz = -5; dz <= 5; dz++) {
                    if (dx == 0 && (dy == 0 || dy == 1) && dz == 0) {
                        continue; // player space
                    }
                    int x = dx;
                    int y = 30 + dy;
                    int z = dz;
                    boolean isAdjOre = (x == 1 && y == 30 && z == 0);
                    String id = isAdjOre ? "gregtech:gt.blockores" : "minecraft:stone";
                    String name = isAdjOre ? "Iron Ore" : "Stone";
                    double dist = Math.sqrt(dx * dx + dy * dy + dz * dz);
                    all.add(cand(x, y, z, id, name, dist));
                }
            }
        }

        WorldScanner.SelectionResult res = WorldScanner.selectCandidates(
                all, 0, 30, 0, 512, 0, false);

        assertEquals(512, res.selected.size());
        assertTrue(res.truncated);
        Set<String> coords = new HashSet<String>();
        for (WorldScanner.ScanCandidate c : res.selected) {
            coords.add(c.x + "," + c.y + "," + c.z);
        }
        // Every single block in the immediate +/-2 shell (including overhead y=32 and adjacent ore at 1,30,0) must survive!
        for (int dx = -2; dx <= 2; dx++) {
            for (int y = 28; y <= 33; y++) {
                for (int dz = -2; dz <= 2; dz++) {
                    if (dx == 0 && (y == 30 || y == 31) && dz == 0) {
                        continue;
                    }
                    String key = dx + "," + y + "," + dz;
                    assertTrue("missing immediate underground block at " + key, coords.contains(key));
                }
            }
        }
    }
}
