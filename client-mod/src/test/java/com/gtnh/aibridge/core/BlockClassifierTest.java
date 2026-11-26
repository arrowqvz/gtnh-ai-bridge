package com.gtnh.aibridge.core;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

/**
 * Unit tests for the block priority keywords of {@code protocol/ARCHITECTURE_CONTRACT.md} §5.3.2.
 *
 * <p>
 * {@link BlockClassifier} is deliberately free of {@code net.minecraft.*} references so the GTNH heavy keyword rules
 * can be verified without launching the game.
 * </p>
 */
public class BlockClassifierTest {

    @Test
    public void tileEntitiesAreAlwaysInteractive() {
        assertEquals(
                BlockClassifier.TIER_INTERACTIVE,
                BlockClassifier.tierOf("minecraft:stone", "Stone", true));
    }

    @Test
    public void gregtechMachinesAndOresAreInteractive() {
        assertEquals(
                BlockClassifier.TIER_INTERACTIVE,
                BlockClassifier.tierOf("gregtech:gt.blockmachines", "Basic Macerator", false));
        assertEquals(
                BlockClassifier.TIER_INTERACTIVE,
                BlockClassifier.tierOf("gregtech:gt.blockores", "Tin Ore", false));
        assertEquals(
                BlockClassifier.TIER_INTERACTIVE,
                BlockClassifier.tierOf("gregtech:gt.blockmetal1", "Steel Block", false));
    }

    @Test
    public void modPrefixedFunctionalBlocksAreInteractive() {
        String[] ids = { "ic2:blockmachine", "appliedenergistics2:tile.BlockChest", "enderio:blockAlloySmelter",
                "thermalexpansion:machine", "railcraft:blockRailing", "gregtech:gt.blockcasings" };
        for (String id : ids) {
            assertEquals(id, BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf(id, "", false));
        }
    }

    @Test
    public void interactiveKeywordsMatchWholeWordsOnly() {
        assertEquals(
                BlockClassifier.TIER_INTERACTIVE,
                BlockClassifier.tierOf("minecraft:crafting_table", "Crafting Table", false));
        assertEquals(BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf("minecraft:chest", "Chest", false));
        assertEquals(BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf("minecraft:furnace", "Furnace", false));
        assertEquals(BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf("minecraft:hopper", "Hopper", false));
        assertEquals(
                BlockClassifier.TIER_INTERACTIVE,
                BlockClassifier.tierOf("minecraft:ender_chest", "Ender Chest", false));
        // vanilla beds are interactive, but "bed" must not swallow "bedrock"
        assertEquals(BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf("minecraft:bed", "Bed", false));
    }

    @Test
    public void mundaneTerrainIsTheLowestPriority() {
        String[] ids = { "minecraft:stone", "minecraft:dirt", "minecraft:grass", "minecraft:cobblestone",
                "minecraft:gravel", "minecraft:sand", "minecraft:netherrack", "minecraft:bedrock",
                "minecraft:leaves", "minecraft:tallgrass" };
        for (String id : ids) {
            assertEquals(id, BlockClassifier.TIER_TERRAIN, BlockClassifier.tierOf(id, "", false));
        }
    }

    @Test
    public void bedrockIsNotConfusedWithTheBedKeyword() {
        assertEquals(BlockClassifier.TIER_TERRAIN, BlockClassifier.tierOf("minecraft:bedrock", "Bedrock", false));
    }

    @Test
    public void sandstoneIsNotTerrain() {
        assertEquals(BlockClassifier.TIER_NON_TERRAIN, BlockClassifier.tierOf("minecraft:sandstone", "Sandstone", false));
    }

    @Test
    public void displayNamesAreUsedForTheKeywordMatch() {
        assertEquals(BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf("unknown:unknown", "Tin Ore", false));
        assertEquals(BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf("unknown:unknown", "Chest", false));
        assertEquals(BlockClassifier.TIER_TERRAIN, BlockClassifier.tierOf("unknown:unknown", "Stone", false));
    }

    @Test
    public void otherNonTerrainBlocksKeepTheMiddleTier() {
        String[] ids = { "minecraft:planks", "minecraft:glass", "minecraft:torch", "minecraft:ladder",
                "minecraft:bookshelf" };
        for (String id : ids) {
            assertEquals(id, BlockClassifier.TIER_OTHER, BlockClassifier.tierOf(id, "", false));
        }
    }

    // ------------------------------------------------------------------
    // 1.1.0: wood / logs are TIER_OTHER, never terrain
    // ------------------------------------------------------------------

    @Test
    public void logsAreClassifiedAsOtherInsteadOfTerrain() {
        String[] ids = { "minecraft:log", "minecraft:log2", "biomesoplenty:log_0", "forestry:rubwood",
                "extrautils:log" };
        for (String id : ids) {
            assertEquals(id, BlockClassifier.TIER_OTHER, BlockClassifier.tierOf(id, "", false));
        }
    }

    @Test
    public void woodNamesAreClassifiedAsOtherEvenWithoutARegistryHint() {
        assertEquals(BlockClassifier.TIER_OTHER, BlockClassifier.tierOf("unknown:unknown", "Rubber Wood", false));
        assertEquals(BlockClassifier.TIER_OTHER, BlockClassifier.tierOf("unknown:unknown", "Oak Wood Planks", false));
        // player.log-like mods report a display name only
        assertEquals(BlockClassifier.TIER_OTHER, BlockClassifier.tierOf("unknown:unknown", "Spruce Log", false));
    }

    @Test
    public void theIsWoodFlagWinsOverTerrainKeywords() {
        // Block.isWood(world, x, y, z) is authoritative: a leaves material can be wood for a modded tree
        assertEquals(
                BlockClassifier.TIER_OTHER,
                BlockClassifier.tierOf("minecraft:leaves", "Leaves", false, true));
        assertEquals(
                BlockClassifier.TIER_OTHER,
                BlockClassifier.tierOf("minecraft:stone", "Stone", false, true));
        // without the flag the terrain rule still applies
        assertEquals(BlockClassifier.TIER_TERRAIN, BlockClassifier.tierOf("minecraft:leaves", "Leaves", false, false));
    }

    @Test
    public void aWoodenFunctionalBlockStaysInteractive() {
        assertEquals(BlockClassifier.TIER_INTERACTIVE, BlockClassifier.tierOf("minecraft:chest", "Wooden Chest", false));
        assertEquals(
                BlockClassifier.TIER_INTERACTIVE,
                BlockClassifier.tierOf("minecraft:log", "Log", true));
    }

    @Test
    public void woodHelperCoversTheLogFamily() {
        assertTrue(BlockClassifier.isWoodBlock("minecraft:log", "Oak Wood", false));
        assertTrue(BlockClassifier.isWoodBlock("minecraft:log2", "Acacia Wood", false));
        assertTrue(BlockClassifier.isWoodBlock("forestry:rubwood", "Rubber Wood", false));
        assertTrue(BlockClassifier.isWoodBlock("unknown:unknown", "Birch Log", false));
        assertTrue(BlockClassifier.isWoodBlock("unknown:unknown", "", true));
        assertFalse(BlockClassifier.isWoodBlock("minecraft:stone", "Stone", false));
        assertFalse(BlockClassifier.isWoodBlock(null, null, false));
    }

    @Test
    public void nullInputsDoNotThrow() {
        assertEquals(BlockClassifier.TIER_OTHER, BlockClassifier.tierOf(null, null, false));
        assertEquals(BlockClassifier.TIER_TERRAIN, BlockClassifier.tierOf(null, "Stone", false));
    }

    @Test
    public void tierLabelsAreStable() {
        assertEquals("INTERACTIVE", BlockClassifier.tierLabel(BlockClassifier.TIER_INTERACTIVE));
        assertEquals("OTHER", BlockClassifier.tierLabel(BlockClassifier.TIER_OTHER));
        assertEquals("TERRAIN", BlockClassifier.tierLabel(BlockClassifier.TIER_TERRAIN));
        assertEquals(BlockClassifier.TIER_OTHER, BlockClassifier.TIER_NON_TERRAIN);
    }

    @Test
    public void containsWordRespectsBoundaries() {
        assertTrue(BlockClassifier.containsWord("redstone_ore", "ore"));
        assertTrue(BlockClassifier.containsWord("ender chest", "chest"));
        assertFalse(BlockClassifier.containsWord("bedrock", "bed"));
        assertFalse(BlockClassifier.containsWord("sandstone", "sand"));
        assertFalse(BlockClassifier.containsWord("", "ore"));
        assertFalse(BlockClassifier.containsWord("stone", null));
    }
}
