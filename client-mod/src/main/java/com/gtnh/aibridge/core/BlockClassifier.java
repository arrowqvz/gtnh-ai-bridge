package com.gtnh.aibridge.core;

import java.util.Locale;

/**
 * Classifies a scanned block into the three priority tiers of {@code protocol/ARCHITECTURE_CONTRACT.md} §5.3.2.
 *
 * <p>
 * Kept free of any {@code net.minecraft.*} reference so the keyword rules can be unit tested without a running game.
 * The scanner passes the registry id ({@code modid:name}), the localised display name and whether the block carries a
 * tile entity.
 * </p>
 *
 * <ul>
 * <li><strong>Tier 0 — interactive / functional:</strong> has a tile entity or matches an interactive keyword
 * ({@code crafting_table}, {@code chest}, {@code furnace}, {@code machine}, {@code ore}, {@code gregtech:},
 * {@code gt.block}, {@code ic2:}, ...).</li>
 * <li><strong>Tier 1 — non-terrain other:</strong> planks, torches, crops, ladders, ... and, since 1.1.0,
 * <strong>every wood / log block</strong> ({@code minecraft:log}, {@code minecraft:log2}, any {@code *log*} name,
 * {@code rubwood} and every block whose {@code Block.isWood(...)} is {@code true}). Wood is a crafting resource, not
 * mundane terrain, so it must survive the truncation of a nearby scan. Exposed as {@link #TIER_OTHER}.</li>
 * <li><strong>Tier 2 — mundane terrain:</strong> stone, dirt, grass, cobblestone, gravel, sand, netherrack, bedrock,
 * leaves, tallgrass. Lowest priority, dropped first when the scan is truncated.</li>
 * </ul>
 *
 * <p>
 * Keywords are matched as whole words inside the name part of the registry id (and inside the display name), so
 * {@code bed} does <em>not</em> match {@code bedrock} and {@code sand} does <em>not</em> match {@code sandstone}.
 * </p>
 */
public final class BlockClassifier {

    /** Interactive / functional blocks (highest priority). */
    public static final int TIER_INTERACTIVE = 0;
    /** Non-terrain decorative / functional blocks including every wood / log block (1.1.0). */
    public static final int TIER_OTHER = 1;
    /** Historical name of {@link #TIER_OTHER}, kept for source compatibility. */
    public static final int TIER_NON_TERRAIN = TIER_OTHER;
    /** Mundane terrain blocks (lowest priority). */
    public static final int TIER_TERRAIN = 2;

    /** Registry id prefixes that always count as interactive (§5.3.2). */
    private static final String[] INTERACTIVE_PREFIXES = { "gregtech:", "ic2:", "appliedenergistics2:", "ae2fc:",
            "enderio:", "opencomputers:", "thermalexpansion:", "railcraft:", "gt.block" };

    /** Whole-word keywords that mark a block as interactive (§5.3.2). */
    private static final String[] INTERACTIVE_WORDS = { "crafting_table", "workbench", "chest", "furnace", "machine",
            "ore", "anvil", "bed", "hopper", "barrel", "crate", "tank", "hatch", "bus", "cable", "pipe",
            "travelanchor", "travel_anchor", "screen", "computer", "terminal" };

    /** Whole-word keywords that mark a block as mundane terrain (§5.3.2). */
    private static final String[] TERRAIN_WORDS = { "stone", "dirt", "grass", "cobblestone", "gravel", "sand",
            "netherrack", "bedrock", "leaves", "tallgrass" };

    /** Registry ids that always denote a wood / log block (1.1.0). */
    private static final String[] WOOD_IDS = { "minecraft:log", "minecraft:log2", "rubwood" };

    /** Whole-word keywords that denote a wood / log block (1.1.0). */
    private static final String[] WOOD_WORDS = { "wood", "log", "plank", "planks" };

    /** Whole-word / substring markers for surface resources that ores must never crowd out (1.3.0). */
    private static final String[] SURFACE_RESOURCE_IDS = { "gravel", "clay", "water", "flowing_water", "garden",
            "reeds", "sugar_cane", "cactus", "pumpkin", "melon_block", "berry", "bush", "crop", "cotton", "flax",
            "hemp", "sapling" };

    private BlockClassifier() {}

    /**
     * @param registryId block registry id, e.g. {@code gregtech:gt.blockmachines}, may be {@code null}
     * @param displayName localised display name, may be {@code null}
     * @param hasTileEntity {@code true} when {@code world.getTileEntity(x, y, z) != null}
     * @return {@link #TIER_INTERACTIVE}, {@link #TIER_OTHER} or {@link #TIER_TERRAIN}
     */
    public static int tierOf(String registryId, String displayName, boolean hasTileEntity) {
        return tierOf(registryId, displayName, hasTileEntity, false);
    }

    /**
     * @param registryId block registry id, e.g. {@code gregtech:gt.blockmachines}, may be {@code null}
     * @param displayName localised display name, may be {@code null}
     * @param hasTileEntity {@code true} when {@code world.getTileEntity(x, y, z) != null}
     * @param isWood {@code true} when {@code Block.isWood(world, x, y, z)} reported a wood block (1.1.0)
     * @return {@link #TIER_INTERACTIVE}, {@link #TIER_OTHER} or {@link #TIER_TERRAIN}
     */
    public static int tierOf(String registryId, String displayName, boolean hasTileEntity, boolean isWood) {
        if (hasTileEntity) {
            return TIER_INTERACTIVE;
        }
        String id = normalize(registryId);
        String name = namePart(id);
        String display = normalize(displayName);

        for (String prefix : INTERACTIVE_PREFIXES) {
            if (id.contains(prefix)) {
                return TIER_INTERACTIVE;
            }
        }
        for (String keyword : INTERACTIVE_WORDS) {
            if (containsWord(name, keyword) || containsWord(display, keyword)) {
                return TIER_INTERACTIVE;
            }
        }
        // 1.1.0: wood / logs are a crafting resource, never mundane terrain
        if (isWoodBlock(id, name, display, isWood)) {
            return TIER_OTHER;
        }
        for (String keyword : TERRAIN_WORDS) {
            if (matchesTerrainToken(name, keyword) || matchesTerrainToken(display, keyword)) {
                return TIER_TERRAIN;
            }
        }
        return TIER_OTHER;
    }

    /**
     * Wood / log detection (1.1.0).
     *
     * <p>
     * Covers {@code minecraft:log}, {@code minecraft:log2}, any registry name that contains {@code log} (the
     * {@code *log*} family of modded rubber / fruit trees), {@code rubwood}, the {@code wood} / {@code planks}
     * families and every block for which {@code Block.isWood(...)} returned {@code true}.
     * </p>
     *
     * @param registryId block registry id, may be {@code null}
     * @param displayName localised display name, may be {@code null}
     * @param isWood {@code true} when {@code Block.isWood(world, x, y, z)} reported a wood block
     * @return {@code true} when the block is a wood / log block
     */
    public static boolean isWoodBlock(String registryId, String displayName, boolean isWood) {
        String id = normalize(registryId);
        return isWoodBlock(id, namePart(id), normalize(displayName), isWood);
    }

    private static boolean isWoodBlock(String normalizedId, String name, String display, boolean isWood) {
        if (isWood) {
            return true;
        }
        for (String woodId : WOOD_IDS) {
            if (normalizedId.contains(woodId)) {
                return true;
            }
        }
        for (String keyword : WOOD_WORDS) {
            if (containsWord(name, keyword) || containsWord(display, keyword)) {
                return true;
            }
        }
        // loose fallback for the *log* family: log, log2, wood_log, log_rubber, ... ("log" is not a word boundary in
        // "log2" because of the trailing digit)
        return name.startsWith("log") || name.endsWith("log") || name.contains("_log");
    }

    /**
     * Detects underground / vein ores (GregTech ores, small ores, vanilla ores, etc.) so {@link WorldScanner} can cap
     * their slot budget and prevent them from flooding out surface resources (1.3.0).
     *
     * @param registryId block registry id, may be {@code null}
     * @param displayName localised display name, may be {@code null}
     * @return {@code true} when the block is an ore block
     */
    public static boolean isOreBlock(String registryId, String displayName) {
        String id = normalize(registryId);
        String name = namePart(id);
        String display = normalize(displayName);
        if (id.contains("blockores") || id.contains("blocksmallores") || name.contains("_ore")
                || name.startsWith("ore_") || name.startsWith("tile.ore")) {
            return true;
        }
        return containsWord(name, "ore") || containsWord(display, "ore");
    }

    /**
     * Detects valuable early-game surface resources such as gravel, clay, water, Pam's gardens, reeds and crops so
     * they survive truncation ahead of stone and underground ore veins (1.3.0).
     *
     * @param registryId block registry id, may be {@code null}
     * @param displayName localised display name, may be {@code null}
     * @return {@code true} when the block is a surface resource
     */
    public static boolean isSurfaceResource(String registryId, String displayName) {
        String id = normalize(registryId);
        String name = namePart(id);
        String display = normalize(displayName);
        for (String token : SURFACE_RESOURCE_IDS) {
            if (name.contains(token) || containsWord(display, token)) {
                return true;
            }
        }
        return false;
    }

    /**
     * Matches a block against a comma / space separated {@code blockFilter} string (1.3.0).
     *
     * @param registryId block registry id
     * @param displayName block display name
     * @param isWood whether {@code Block.isWood} returned {@code true}
     * @param rawFilter comma/semicolon/whitespace separated filter expressions
     * @return {@code true} when the block satisfies any token in {@code rawFilter}
     */
    public static boolean matchesBlockFilter(String registryId, String displayName, boolean isWood, String rawFilter) {
        String filter = normalize(rawFilter);
        if (filter.isEmpty()) {
            return true;
        }
        String id = normalize(registryId);
        String name = namePart(id);
        String display = normalize(displayName);
        String[] tokens = filter.split("[,;\\s]+");
        for (int index = 0; index < tokens.length; index++) {
            String token = tokens[index].trim();
            if (token.isEmpty()) {
                continue;
            }
            if ("wood".equals(token) || "log".equals(token) || "logs".equals(token)) {
                if (isWoodBlock(id, name, display, isWood)) {
                    return true;
                }
                continue;
            }
            if ("ore".equals(token) || "ores".equals(token)) {
                if (isOreBlock(id, display)) {
                    return true;
                }
                continue;
            }
            if ("surface".equals(token)) {
                if (isSurfaceResource(id, display) || isWoodBlock(id, name, display, isWood)) {
                    return true;
                }
                continue;
            }
            if ("water".equals(token)) {
                if (id.contains("water") || display.contains("water")) {
                    return true;
                }
                continue;
            }
            if ("table".equals(token) || "workbench".equals(token)) {
                if (id.contains("crafting_table") || id.contains("workbench") || display.contains("crafting table")
                        || display.contains("workbench")) {
                    return true;
                }
                continue;
            }
            if (id.contains(token) || name.contains(token) || display.contains(token)) {
                return true;
            }
        }
        return false;
    }

    /**
     * @param tier tier index
     * @return a stable lower case label used in the JSON payload
     */
    public static String tierLabel(int tier) {
        switch (tier) {
            case TIER_INTERACTIVE:
                return "INTERACTIVE";
            case TIER_TERRAIN:
                return "TERRAIN";
            default:
                return "OTHER";
        }
    }

    private static String normalize(String value) {
        return value == null ? "" : value.trim().toLowerCase(Locale.ROOT);
    }

    private static String namePart(String normalizedRegistryId) {
        int separator = normalizedRegistryId.indexOf(':');
        if (separator >= 0 && separator + 1 < normalizedRegistryId.length()) {
            return normalizedRegistryId.substring(separator + 1);
        }
        return normalizedRegistryId;
    }

    /**
     * @param haystack lower case text
     * @param word lower case keyword
     * @return {@code true} when {@code word} appears as a whole word (separator = anything but a letter or digit)
     */
    static boolean containsWord(String haystack, String word) {
        if (haystack == null || haystack.isEmpty() || word == null || word.isEmpty()) {
            return false;
        }
        int from = 0;
        while (true) {
            int index = haystack.indexOf(word, from);
            if (index < 0) {
                return false;
            }
            boolean leftBoundary = index == 0 || !isWordCharacter(haystack.charAt(index - 1));
            int end = index + word.length();
            boolean rightBoundary = end >= haystack.length() || !isWordCharacter(haystack.charAt(end));
            if (leftBoundary && rightBoundary) {
                return true;
            }
            from = index + 1;
        }
    }

    /**
     * Terrain keywords additionally accept a plural / suffix form such as {@code tallgrass} or
     * {@code red_sand}. To stay predictable only whole words and exact compound names qualify, e.g.
     * {@code minecraft:cobblestone} (exact) but not {@code minecraft:sandstone}.
     *
     * @param text lower case text
     * @param word lower case terrain keyword
     * @return whether the text denotes that terrain block
     */
    private static boolean matchesTerrainToken(String text, String word) {
        if (text == null || text.isEmpty()) {
            return false;
        }
        if (text.equals(word)) {
            return true;
        }
        return containsWord(text, word);
    }

    private static boolean isWordCharacter(char character) {
        return Character.isLetterOrDigit(character);
    }
}
