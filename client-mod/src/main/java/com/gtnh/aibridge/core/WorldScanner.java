package com.gtnh.aibridge.core;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.block.Block;
import net.minecraft.client.Minecraft;
import net.minecraft.entity.Entity;
import net.minecraft.entity.EntityLivingBase;
import net.minecraft.entity.item.EntityItem;
import net.minecraft.entity.monster.IMob;
import net.minecraft.entity.player.EntityPlayer;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraft.tileentity.TileEntity;
import net.minecraft.tileentity.TileEntitySign;
import net.minecraft.util.MovingObjectPosition;
import net.minecraft.util.Vec3;
import net.minecraft.world.World;

/**
 * Builds the {@code crosshair}, {@code nearbyBlocks}, {@code nearbyDrops} and {@code nearbyHostiles} parts of the state
 * snapshot.
 *
 * <p>
 * 1.1.0 refinements:
 * </p>
 * <ul>
 * <li>{@link #DEFAULT_RADIUS} is {@code 8}, {@link #MAX_RADIUS} is {@code 32}, {@link #DEFAULT_MAX_BLOCKS} is
 * {@code 64} and {@link #MAX_BLOCKS} is {@code 256}. A {@code get_state} request may widen / narrow the scan through
 * {@code params.radius} and {@code params.maxBlocks} (clamped by {@link #clampRadius(int)} /
 * {@link #clampMaxBlocks(int)}).</li>
 * <li>The scan cube is centred on the player's <strong>feet</strong>
 * ({@code (int) Math.floor(thePlayer.boundingBox.minY)}, {@code posY} as fallback), never {@code posY + 1.62}
 * (§5.2).</li>
 * <li>{@code displayName} resolves metadata-aware names for GTNH machines and ores: {@code Block.getPickBlock(...)}
 * first, then {@code Item.getItemFromBlock(block)} with the block metadata, and only then
 * {@code Block.getLocalizedName()} (§5.3.2).</li>
 * <li>Every block entry carries the 1.1.0 flags {@code solid} ({@code block.getMaterial().blocksMovement()}) and
 * {@code isWood} ({@code Block.isWood(...)}) so the AI can tell a tree trunk from a planter or a glass pane.</li>
 * <li>Entries are sorted by {@code (priorityTier ASC, dist ASC)} before truncating to the requested maximum, so
 * interactions targets survive the truncation.</li>
 * <li>{@link #scanNearbyDrops(Minecraft)} and {@link #scanNearbyHostiles(Minecraft)} report the {@link EntityItem}
 * drops and the {@code IMob} hostiles within {@link #NEARBY_ENTITY_RADIUS} blocks.</li>
 * </ul>
 */
@SideOnly(Side.CLIENT)
public final class WorldScanner {

    /** Default cube radius (in blocks) scanned around the player (1.1.0: raised from 5 to 8). */
    public static final int DEFAULT_RADIUS = 8;
    /** Default upper bound of blocks returned for one snapshot (1.1.0: raised from 48 to 64). */
    public static final int DEFAULT_MAX_BLOCKS = 64;
    /** Absolute upper bound of the scan radius accepted from a request (1.1.0: raised from 8 to 32). */
    public static final int MAX_RADIUS = 32;
    /** Absolute upper bound of returned blocks (1.2.0: raised from 256 to 1024 to prevent large-radius crowding). */
    public static final int MAX_BLOCKS = 1024;
    /** Default upper bound of ore entries returned when unfiltered so underground veins never hide surface targets (1.3.0). */
    public static final int DEFAULT_ORE_QUOTA = 24;
    /** Immediate close-quarters shell radius prioritised first (including ores) so underground tunnels never drop head/feet/front blocks (1.3.2). */
    public static final int IMMEDIATE_SHELL_RADIUS = 2;
    /** Radius around player feet prioritised so {@code goto} always receives local ground support (1.3.0). */
    public static final int WALKING_ENVELOPE_RADIUS = 4;
    /** Radius (in blocks) used by {@link #scanNearbyDrops(Minecraft)} and {@link #scanNearbyHostiles(Minecraft)}. */
    public static final double NEARBY_ENTITY_RADIUS = 16.0D;

    /**
     * Reads the object the player is currently looking at (already ray traced by Minecraft every frame).
     *
     * @param mc the Minecraft client
     * @return the {@code crosshair} object, never {@code null}
     */
    public JsonObject scanCrosshair(Minecraft mc) {
        JsonObject crosshair = BridgeJson.object();
        MovingObjectPosition hit = mc == null ? null : mc.objectMouseOver;
        if (hit == null || hit.typeOfHit == null) {
            crosshair.addProperty("hitType", "MISS");
            return crosshair;
        }
        if (hit.typeOfHit == MovingObjectPosition.MovingObjectType.BLOCK) {
            crosshair.addProperty("hitType", "BLOCK");
            JsonArray pos = BridgeJson.array();
            pos.add(BridgeJson.primitive((long) hit.blockX));
            pos.add(BridgeJson.primitive((long) hit.blockY));
            pos.add(BridgeJson.primitive((long) hit.blockZ));
            crosshair.add("pos", pos);
            crosshair.addProperty("side", hit.sideHit);
            World world = mc.theWorld;
            if (world != null) {
                Block block = world.getBlock(hit.blockX, hit.blockY, hit.blockZ);
                if (block != null) {
                    crosshair.addProperty("block", blockId(block));
                    crosshair.addProperty("meta", world.getBlockMetadata(hit.blockX, hit.blockY, hit.blockZ));
                    crosshair.addProperty(
                            "displayName",
                            resolveDisplayName(mc, world, hit.blockX, hit.blockY, hit.blockZ, block));
                }
            }
            return crosshair;
        }
        if (hit.typeOfHit == MovingObjectPosition.MovingObjectType.ENTITY) {
            crosshair.addProperty("hitType", "ENTITY");
            Entity entity = hit.entityHit;
            if (entity != null) {
                crosshair.addProperty("entityName", entityName(entity));
                crosshair.addProperty("entityId", entity.getEntityId());
            }
            return crosshair;
        }
        crosshair.addProperty("hitType", "MISS");
        return crosshair;
    }

    /**
     * Scans the blocks in a cube around the player and returns the most relevant ones.
     *
     * <p>
     * Sorting is {@code (priorityTier ASC, dist ASC)}: interactive blocks first (tile entities, GT machines, ores,
     * containers), then other non-terrain blocks, then mundane terrain (§5.3.2). The result is truncated to
     * {@code maxBlocks} only <em>after</em> sorting, so the truncation never hides a machine behind stone.
     * </p>
     *
     * @param mc the Minecraft client
     * @param radius cube radius in blocks
     * @param maxBlocks maximum number of entries
     * @return the {@code nearbyBlocks} array
     */
    public JsonArray scanNearbyBlocks(Minecraft mc, int radius, int maxBlocks) {
        return scanNearbyBlocks(mc, radius, maxBlocks, false);
    }

    /**
     * Scans the blocks in a cube around the player, optionally filtering strictly to wood / log blocks (1.2.0).
     *
     * @param mc the Minecraft client
     * @param radius cube radius in blocks
     * @param maxBlocks maximum number of entries
     * @param onlyWood when {@code true}, only wood / log blocks are retained so large-radius forestry scans are never
     *        crowded out by water or ores
     * @return the {@code nearbyBlocks} array
     */
    public JsonArray scanNearbyBlocks(Minecraft mc, int radius, int maxBlocks, boolean onlyWood) {
        return scanNearbyBlocksReport(mc, radius, maxBlocks, onlyWood, null, DEFAULT_ORE_QUOTA).blocks;
    }

    /**
     * Scans the blocks in a cube around the player with optional {@code onlyWood}, {@code blockFilter} and
     * {@code oreQuota} anti-flooding controls (1.3.0).
     *
     * @param mc the Minecraft client
     * @param radius cube radius in blocks
     * @param maxBlocks maximum number of entries
     * @param onlyWood when {@code true}, restrict to wood / log blocks
     * @param blockFilter optional comma/space filter expression (e.g. {@code "gravel,clay,water"})
     * @param oreQuota maximum ore entries allowed in unfiltered mode ({@code < 0} uses {@link #DEFAULT_ORE_QUOTA})
     * @return scan report containing the JSON array, total found count and truncation flag
     */
    public ScanReport scanNearbyBlocksReport(
            Minecraft mc,
            int radius,
            int maxBlocks,
            boolean onlyWood,
            String blockFilter,
            int oreQuota) {
        return scanNearbyBlocksReport(mc, radius, radius, maxBlocks, onlyWood, blockFilter, oreQuota);
    }

    /**
     * Scans blocks in a bounding box {@code [-radius..+radius]} horizontally and {@code [-yRadius..+yRadius]}
     * vertically around the player's feet, with immediate-shell anti-truncation and optional filters (1.3.2).
     *
     * @param mc the Minecraft client
     * @param radius horizontal cube radius in blocks
     * @param yRadius vertical cube radius in blocks ({@code <= 0} uses {@code radius})
     * @param maxBlocks maximum number of entries
     * @param onlyWood when {@code true}, restrict to wood / log blocks
     * @param blockFilter optional comma/space filter expression (e.g. {@code "gravel,clay,water"})
     * @param oreQuota maximum outer-ore entries allowed in unfiltered mode ({@code < 0} uses {@link #DEFAULT_ORE_QUOTA})
     * @return scan report containing the JSON array, total found count and truncation flag
     */
    public ScanReport scanNearbyBlocksReport(
            Minecraft mc,
            int radius,
            int yRadius,
            int maxBlocks,
            boolean onlyWood,
            String blockFilter,
            int oreQuota) {
        JsonArray result = BridgeJson.array();
        if (mc == null || mc.thePlayer == null || mc.theWorld == null) {
            return new ScanReport(result, 0, false);
        }
        World world = mc.theWorld;
        int clampedRadius = clampRadius(radius);
        int clampedYRadius = yRadius <= 0 ? clampedRadius : clampRadius(yRadius);
        int clampedMax = clampMaxBlocks(maxBlocks);
        int effectiveOreQuota = oreQuota < 0 ? DEFAULT_ORE_QUOTA : Math.min(oreQuota, clampedMax);
        String trimmedFilter = blockFilter == null ? "" : blockFilter.trim();
        boolean hasFilter = !trimmedFilter.isEmpty();

        EntityPlayer player = mc.thePlayer;
        int centerX = (int) Math.floor(player.posX);
        int centerY = playerFloorY(player);
        int centerZ = (int) Math.floor(player.posZ);

        List<ScanCandidate> found = new ArrayList<ScanCandidate>();
        for (int offsetX = -clampedRadius; offsetX <= clampedRadius; offsetX++) {
            for (int offsetY = -clampedYRadius; offsetY <= clampedYRadius; offsetY++) {
                for (int offsetZ = -clampedRadius; offsetZ <= clampedRadius; offsetZ++) {
                    int x = centerX + offsetX;
                    int y = centerY + offsetY;
                    int z = centerZ + offsetZ;
                    if (y < 0 || y > 255) {
                        continue;
                    }
                    if (world.isAirBlock(x, y, z)) {
                        continue;
                    }
                    Block block = world.getBlock(x, y, z);
                    if (block == null) {
                        continue;
                    }
                    String registryId = blockId(block);
                    String localisedName = localisedName(block);
                    boolean wood = isWoodBlock(world, block, x, y, z);
                    boolean classifiedWood = wood || BlockClassifier.isWoodBlock(registryId, localisedName, false);
                    if (onlyWood && !classifiedWood) {
                        continue;
                    }
                    if (hasFilter && !BlockClassifier.matchesBlockFilter(registryId, localisedName, wood, trimmedFilter)) {
                        continue;
                    }
                    boolean hasTile = hasTileEntity(world, x, y, z);
                    int tier = BlockClassifier.tierOf(registryId, localisedName, hasTile, wood);
                    boolean ore = BlockClassifier.isOreBlock(registryId, localisedName);
                    boolean surface = BlockClassifier.isSurfaceResource(registryId, localisedName);
                    double deltaX = x + 0.5D - player.posX;
                    double deltaY = y + 0.5D - player.posY;
                    double deltaZ = z + 0.5D - player.posZ;
                    double dist = Math.sqrt(deltaX * deltaX + deltaY * deltaY + deltaZ * deltaZ);
                    found.add(
                            new ScanCandidate(
                                    x,
                                    y,
                                    z,
                                    registryId,
                                    localisedName == null ? "" : localisedName,
                                    tier,
                                    dist,
                                    classifiedWood,
                                    isSolid(block),
                                    ore,
                                    surface));
                }
            }
        }

        SelectionResult selection = selectCandidates(
                found,
                centerX,
                centerY,
                centerZ,
                clampedMax,
                effectiveOreQuota,
                onlyWood || hasFilter);

        for (int index = 0; index < selection.selected.size(); index++) {
            ScanCandidate candidate = selection.selected.get(index);
            Block block = world.getBlock(candidate.x, candidate.y, candidate.z);
            int meta = world.getBlockMetadata(candidate.x, candidate.y, candidate.z);
            JsonObject entry = BridgeJson.object();
            entry.addProperty("block", candidate.registryId);
            entry.addProperty("meta", meta);
            entry.addProperty(
                    "displayName",
                    resolveDisplayName(mc, world, candidate.x, candidate.y, candidate.z, block));
            JsonArray pos = BridgeJson.array();
            pos.add(BridgeJson.primitive((long) candidate.x));
            pos.add(BridgeJson.primitive((long) candidate.y));
            pos.add(BridgeJson.primitive((long) candidate.z));
            entry.add("pos", pos);
            entry.addProperty("dist", Math.round(candidate.dist * 100.0D) / 100.0D);
            entry.addProperty("tier", candidate.tier);
            entry.addProperty("tierName", BlockClassifier.tierLabel(candidate.tier));
            entry.addProperty("isWood", candidate.wood);
            entry.addProperty("solid", candidate.solid);
            String harvestTool = resolveHarvestTool(block, meta);
            if (harvestTool != null) {
                entry.addProperty("harvestTool", harvestTool);
            }
            int harvestLevel = resolveHarvestLevel(block, meta);
            if (harvestLevel >= 0) {
                entry.addProperty("harvestLevel", harvestLevel);
            }
            JsonArray signLines = extractSignText(world, candidate.x, candidate.y, candidate.z);
            if (signLines != null) {
                entry.add("signText", signLines);
            }
            result.add(entry);
        }
        return new ScanReport(result, selection.totalFound, selection.truncated);
    }

    /**
     * Pure selection / anti-ore-flooding algorithm shared by live scans and unit tests (1.3.0).
     *
     * @param all all scanned non-air candidates
     * @param centerX player floor X
     * @param centerY player floor Y
     * @param centerZ player floor Z
     * @param maxBlocks maximum entries to return
     * @param oreQuota maximum ore entries in unfiltered mode
     * @param filteredMode {@code true} when {@code onlyWood} or {@code blockFilter} already restricted results
     * @return selected candidates plus total count and truncation flag
     */
    public static SelectionResult selectCandidates(
            List<ScanCandidate> all,
            int centerX,
            int centerY,
            int centerZ,
            int maxBlocks,
            int oreQuota,
            boolean filteredMode) {
        if (all == null || all.isEmpty() || maxBlocks <= 0) {
            return new SelectionResult(Collections.<ScanCandidate>emptyList(), 0, false);
        }
        int totalFound = all.size();
        if (filteredMode) {
            List<ScanCandidate> sorted = new ArrayList<ScanCandidate>(all);
            Collections.sort(sorted, DIST_ORDER);
            int limit = Math.min(maxBlocks, sorted.size());
            return new SelectionResult(
                    new ArrayList<ScanCandidate>(sorted.subList(0, limit)),
                    totalFound,
                    sorted.size() > limit);
        }

        List<ScanCandidate> immediateShell = new ArrayList<ScanCandidate>();
        List<ScanCandidate> envelope = new ArrayList<ScanCandidate>();
        List<ScanCandidate> nonOreInteractive = new ArrayList<ScanCandidate>();
        List<ScanCandidate> surfaceAndWood = new ArrayList<ScanCandidate>();
        List<ScanCandidate> otherNonTerrain = new ArrayList<ScanCandidate>();
        List<ScanCandidate> ores = new ArrayList<ScanCandidate>();
        List<ScanCandidate> terrain = new ArrayList<ScanCandidate>();

        for (int index = 0; index < all.size(); index++) {
            ScanCandidate candidate = all.get(index);
            int dx = Math.abs(candidate.x - centerX);
            int dz = Math.abs(candidate.z - centerZ);
            if (dx <= IMMEDIATE_SHELL_RADIUS
                    && dz <= IMMEDIATE_SHELL_RADIUS
                    && candidate.y >= centerY - 2
                    && candidate.y <= centerY + 3) {
                immediateShell.add(candidate);
            }
            boolean inEnvelope = dx <= WALKING_ENVELOPE_RADIUS
                    && dz <= WALKING_ENVELOPE_RADIUS
                    && candidate.y >= centerY - 3
                    && candidate.y <= centerY + 2;
            if (inEnvelope) {
                envelope.add(candidate);
            }
            if (candidate.ore) {
                ores.add(candidate);
            } else if (candidate.tier == BlockClassifier.TIER_INTERACTIVE) {
                nonOreInteractive.add(candidate);
            } else if (candidate.surfaceResource || candidate.wood) {
                surfaceAndWood.add(candidate);
            } else if (candidate.tier == BlockClassifier.TIER_OTHER) {
                otherNonTerrain.add(candidate);
            } else {
                terrain.add(candidate);
            }
        }

        final int cx = centerX;
        final int cy = centerY;
        final int cz = centerZ;
        Collections.sort(immediateShell, new Comparator<ScanCandidate>() {

            @Override
            public int compare(ScanCandidate left, ScanCandidate right) {
                int leftCore = (Math.abs(left.x - cx) <= 1 && Math.abs(left.z - cz) <= 1
                        && left.y >= cy - 1 && left.y <= cy + 2) ? 0 : 1;
                int rightCore = (Math.abs(right.x - cx) <= 1 && Math.abs(right.z - cz) <= 1
                        && right.y >= cy - 1 && right.y <= cy + 2) ? 0 : 1;
                int byCore = Integer.compare(leftCore, rightCore);
                if (byCore != 0) {
                    return byCore;
                }
                return Double.compare(left.dist, right.dist);
            }
        });
        Collections.sort(envelope, new Comparator<ScanCandidate>() {

            @Override
            public int compare(ScanCandidate left, ScanCandidate right) {
                int leftBand = (!left.ore && left.y >= cy - 2 && left.y <= cy + 2) ? 0 : 1;
                int rightBand = (!right.ore && right.y >= cy - 2 && right.y <= cy + 2) ? 0 : 1;
                int byBand = Integer.compare(leftBand, rightBand);
                if (byBand != 0) {
                    return byBand;
                }
                return Double.compare(left.dist, right.dist);
            }
        });
        Collections.sort(nonOreInteractive, DIST_ORDER);
        Collections.sort(surfaceAndWood, DIST_ORDER);
        Collections.sort(otherNonTerrain, DIST_ORDER);
        Collections.sort(ores, DIST_ORDER);
        Collections.sort(terrain, DIST_ORDER);

        int effectiveOreQuota = oreQuota < 0 ? DEFAULT_ORE_QUOTA : oreQuota;
        int shellCap = maxBlocks >= 256
                ? Math.min(immediateShell.size(), maxBlocks / 2)
                : Math.min(immediateShell.size(), Math.max(28, (maxBlocks * 2) / 5));
        int envelopeCap = maxBlocks >= 128 ? Math.max(32, (maxBlocks * 3) / 5) : Math.max(12, maxBlocks / 3);

        List<ScanCandidate> selected = new ArrayList<ScanCandidate>(Math.min(maxBlocks, all.size()));
        java.util.HashSet<Long> seen = new java.util.HashSet<Long>();

        int shellAdded = 0;
        for (int index = 0; index < immediateShell.size() && selected.size() < maxBlocks && shellAdded < shellCap; index++) {
            ScanCandidate candidate = immediateShell.get(index);
            if (seen.add(packPos(candidate.x, candidate.y, candidate.z))) {
                selected.add(candidate);
                shellAdded++;
            }
        }

        int envelopeAdded = 0;
        for (int index = 0; index < envelope.size() && selected.size() < maxBlocks && envelopeAdded < envelopeCap; index++) {
            ScanCandidate candidate = envelope.get(index);
            if (!candidate.ore && seen.add(packPos(candidate.x, candidate.y, candidate.z))) {
                selected.add(candidate);
                envelopeAdded++;
            }
        }

        appendBucket(selected, seen, nonOreInteractive, maxBlocks, maxBlocks);
        appendBucket(selected, seen, surfaceAndWood, maxBlocks, maxBlocks);
        appendBucket(selected, seen, otherNonTerrain, maxBlocks, maxBlocks);
        // Count ores already preserved inside the immediate shell only up to quota, or fill remaining outer ore quota.
        appendBucket(selected, seen, ores, maxBlocks, effectiveOreQuota);
        appendBucket(selected, seen, terrain, maxBlocks, maxBlocks);

        return new SelectionResult(selected, totalFound, totalFound > selected.size());
    }

    private static void appendBucket(
            List<ScanCandidate> out,
            java.util.HashSet<Long> seen,
            List<ScanCandidate> bucket,
            int maxTotal,
            int bucketCap) {
        int added = 0;
        for (int index = 0; index < bucket.size() && out.size() < maxTotal && added < bucketCap; index++) {
            ScanCandidate candidate = bucket.get(index);
            if (seen.add(packPos(candidate.x, candidate.y, candidate.z))) {
                out.add(candidate);
                added++;
            }
        }
    }

    private static long packPos(int x, int y, int z) {
        return (((long) x & 0x3FFFFFFL) << 38) | (((long) z & 0x3FFFFFFL) << 12) | ((long) y & 0xFFFL);
    }

    private static JsonArray extractSignText(World world, int x, int y, int z) {
        if (world == null) {
            return null;
        }
        try {
            TileEntity tile = world.getTileEntity(x, y, z);
            if (!(tile instanceof TileEntitySign)) {
                return null;
            }
            String[] rawLines = ((TileEntitySign) tile).signText;
            if (rawLines == null) {
                return null;
            }
            JsonArray lines = BridgeJson.array();
            boolean hasAny = false;
            for (String line : rawLines) {
                String cleaned = line == null ? "" : line.trim();
                if (!cleaned.isEmpty()) {
                    hasAny = true;
                }
                lines.add(BridgeJson.primitive(cleaned));
            }
            return hasAny ? lines : null;
        } catch (Throwable ignored) {
            return null;
        }
    }

    /**
     * @param radius requested cube radius, {@code <= 0} means {@link #DEFAULT_RADIUS}
     * @return the radius clamped into {@code [1, MAX_RADIUS]}
     */
    public static int clampRadius(int radius) {
        int requested = radius <= 0 ? DEFAULT_RADIUS : radius;
        return Math.max(1, Math.min(requested, MAX_RADIUS));
    }

    /**
     * @param maxBlocks requested block budget, {@code <= 0} means {@link #DEFAULT_MAX_BLOCKS}
     * @return the budget clamped into {@code [1, MAX_BLOCKS]}
     */
    public static int clampMaxBlocks(int maxBlocks) {
        int requested = maxBlocks <= 0 ? DEFAULT_MAX_BLOCKS : maxBlocks;
        return Math.max(1, Math.min(requested, MAX_BLOCKS));
    }

    /**
     * Scans the {@link EntityItem} drops within {@link #NEARBY_ENTITY_RADIUS} blocks of the player (1.1.0).
     *
     * @param mc the Minecraft client
     * @return the {@code nearbyDrops} array, never {@code null}
     */
    public JsonArray scanNearbyDrops(Minecraft mc) {
        return scanNearbyDrops(mc, NEARBY_ENTITY_RADIUS);
    }

    /**
     * Scans the {@link EntityItem} drops around the player and reports them closest first.
     *
     * <p>
     * Every entry is {@code {entityId, pos, dist, item}} where {@code item} is a schema {@code ItemInfo} object (or JSON
     * {@code null} when the stack vanished between two ticks).
     * </p>
     *
     * @param mc the Minecraft client
     * @param radius search radius in blocks
     * @return the {@code nearbyDrops} array, never {@code null}
     */
    public JsonArray scanNearbyDrops(Minecraft mc, double radius) {
        JsonArray result = BridgeJson.array();
        if (mc == null || mc.thePlayer == null || mc.theWorld == null) {
            return result;
        }
        EntityPlayer player = mc.thePlayer;
        List<Entity> entities = loadedEntities(mc.theWorld);
        List<EntityCandidate> found = new ArrayList<EntityCandidate>();
        for (int index = 0; index < entities.size(); index++) {
            Entity entity = entities.get(index);
            if (!(entity instanceof EntityItem)) {
                continue;
            }
            double dist = distanceTo(player, entity);
            if (dist > radius) {
                continue;
            }
            found.add(new EntityCandidate(entity, dist));
        }
        Collections.sort(found, ENTITY_CANDIDATE_ORDER);
        for (int index = 0; index < found.size(); index++) {
            EntityItem drop = (EntityItem) found.get(index).entity;
            JsonObject entry = BridgeJson.object();
            entry.addProperty("entityId", drop.getEntityId());
            entry.add("pos", position(drop.posX, drop.posY, drop.posZ));
            entry.addProperty("dist", round(found.get(index).dist));
            JsonObject item;
            try {
                item = InventoryScanner.itemToJson(drop.getEntityItem(), null);
            } catch (Throwable throwable) {
                item = null;
            }
            if (item == null) {
                entry.add("item", com.google.gson.JsonNull.INSTANCE);
            } else {
                entry.add("item", item);
            }
            result.add(entry);
        }
        return result;
    }

    /**
     * Scans the {@code IMob} hostiles within {@link #NEARBY_ENTITY_RADIUS} blocks of the player (1.1.0).
     *
     * @param mc the Minecraft client
     * @return the {@code nearbyHostiles} array, never {@code null}
     */
    public JsonArray scanNearbyHostiles(Minecraft mc) {
        return scanNearbyHostiles(mc, NEARBY_ENTITY_RADIUS);
    }

    /**
     * Scans the hostile mobs around the player and reports them closest first.
     *
     * <p>
     * Every entry is {@code {entityId, name, pos, dist, health}}; {@code health} is the
     * {@code EntityLivingBase.getHealth()} of the mob.
     * </p>
     *
     * @param mc the Minecraft client
     * @param radius search radius in blocks
     * @return the {@code nearbyHostiles} array, never {@code null}
     */
    public JsonArray scanNearbyHostiles(Minecraft mc, double radius) {
        JsonArray result = BridgeJson.array();
        if (mc == null || mc.thePlayer == null || mc.theWorld == null) {
            return result;
        }
        EntityPlayer player = mc.thePlayer;
        List<Entity> entities = loadedEntities(mc.theWorld);
        List<EntityCandidate> found = new ArrayList<EntityCandidate>();
        for (int index = 0; index < entities.size(); index++) {
            Entity entity = entities.get(index);
            if (!(entity instanceof IMob)) {
                continue;
            }
            double dist = distanceTo(player, entity);
            if (dist > radius) {
                continue;
            }
            found.add(new EntityCandidate(entity, dist));
        }
        Collections.sort(found, ENTITY_CANDIDATE_ORDER);
        for (int index = 0; index < found.size(); index++) {
            Entity hostile = found.get(index).entity;
            JsonObject entry = BridgeJson.object();
            entry.addProperty("entityId", hostile.getEntityId());
            entry.addProperty("name", entityName(hostile));
            entry.add("pos", position(hostile.posX, hostile.posY, hostile.posZ));
            entry.addProperty("dist", round(found.get(index).dist));
            if (hostile instanceof EntityLivingBase) {
                entry.addProperty("health", ((EntityLivingBase) hostile).getHealth());
            } else {
                entry.addProperty("health", 0.0F);
            }
            result.add(entry);
        }
        return result;
    }

    /**
     * @param world the world, may be {@code null}
     * @return a defensive snapshot of {@code world.loadedEntityList}
     */
    private static List<Entity> loadedEntities(World world) {
        List<Entity> entities = new ArrayList<Entity>();
        if (world == null) {
            return entities;
        }
        try {
            // 1.7.10: World.loadedEntityList is a raw List that the client thread mutates while we iterate
            Object raw = world.loadedEntityList;
            if (!(raw instanceof List)) {
                return entities;
            }
            List<?> list = (List<?>) raw;
            for (int index = 0; index < list.size(); index++) {
                Object element = list.get(index);
                if (element instanceof Entity) {
                    entities.add((Entity) element);
                }
            }
        } catch (Throwable throwable) {
            // a partially loaded / synchronised entity list must never break the snapshot
        }
        return entities;
    }

    private static double distanceTo(EntityPlayer player, Entity entity) {
        try {
            return player.getDistance(entity.posX, entity.posY, entity.posZ);
        } catch (Throwable throwable) {
            double deltaX = player.posX - entity.posX;
            double deltaY = player.posY - entity.posY;
            double deltaZ = player.posZ - entity.posZ;
            return Math.sqrt(deltaX * deltaX + deltaY * deltaY + deltaZ * deltaZ);
        }
    }

    private static JsonArray position(double x, double y, double z) {
        JsonArray pos = BridgeJson.array();
        pos.add(BridgeJson.primitive(x));
        pos.add(BridgeJson.primitive(y));
        pos.add(BridgeJson.primitive(z));
        return pos;
    }

    private static double round(double value) {
        return Math.round(value * 100.0D) / 100.0D;
    }

    /**
     * @param world the world, must not be {@code null}
     * @param block the block, must not be {@code null}
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @return {@code Block.isWood(world, x, y, z)}, {@code false} when the block cannot answer
     */
    private static boolean isWoodBlock(World world, Block block, int x, int y, int z) {
        try {
            return block.isWood(world, x, y, z);
        } catch (Throwable throwable) {
            // GT addons can throw while resolving an odd world state
            return false;
        }
    }

    /**
     * @param block the block, must not be {@code null}
     * @return {@code block.getMaterial().blocksMovement()}, i.e. whether the block blocks movement
     */
    private static boolean isSolid(Block block) {
        try {
            return block.getMaterial().blocksMovement();
        } catch (Throwable throwable) {
            return false;
        }
    }


    /**
     * @param player the client player, must not be {@code null}
     * @return the Y of the block the player stands in, taken from the feet, not the eyes (§5.2 / §5.3.2)
     */
    public static int playerFloorY(EntityPlayer player) {
        if (player == null) {
            return 0;
        }
        if (player.boundingBox != null) {
            return (int) Math.floor(player.boundingBox.minY);
        }
        return (int) Math.floor(player.posY);
    }

    /**
     * Resolves the metadata-aware display name of a block (§5.3.2).
     *
     * <ol>
     * <li>{@code block.getPickBlock(...)} or {@code new ItemStack(Item.getItemFromBlock(block), 1, meta)} followed by
     * {@code stack.getDisplayName()} (wrapped in {@code try/catch}: GT ores / machines can throw while resolving an odd
     * NBT driven name),</li>
     * <li>fallback to {@code block.getLocalizedName()}.</li>
     * </ol>
     *
     * @param mc the Minecraft client, may be {@code null}
     * @param world the world, must not be {@code null}
     * @param x block X
     * @param y block Y
     * @param z block Z
     * @param block the block, may be {@code null}
     * @return the best available display name, never {@code null}
     */
    public static String resolveDisplayName(Minecraft mc, World world, int x, int y, int z, Block block) {
        if (block == null) {
            return "unknown";
        }
        String stackName = pickBlockDisplayName(mc, world, x, y, z, block);
        if (isUsableName(stackName)) {
            return stackName;
        }
        String localised = localisedName(block);
        if (isUsableName(localised)) {
            return localised;
        }
        if (stackName != null && !stackName.trim().isEmpty()) {
            return stackName.trim();
        }
        if (localised != null && !localised.trim().isEmpty()) {
            return localised.trim();
        }
        String unlocalised = block.getUnlocalizedName();
        return unlocalised == null ? "unknown" : unlocalised;
    }

    private static String pickBlockDisplayName(Minecraft mc, World world, int x, int y, int z, Block block) {
        int meta = 0;
        try {
            meta = world.getBlockMetadata(x, y, z);
        } catch (Throwable ignored) {
            // keep meta 0
        }
        EntityPlayer player = mc == null ? null : mc.thePlayer;
        // 1) metadata aware pick block (GregTech machines / ores override this with the real subtype stack)
        try {
            MovingObjectPosition target = new MovingObjectPosition(
                    x,
                    y,
                    z,
                    1,
                    Vec3.createVectorHelper(x + 0.5D, y + 0.5D, z + 0.5D));
            ItemStack stack = block.getPickBlock(target, world, x, y, z, player);
            String name = displayNameOf(stack);
            if (name != null) {
                return name;
            }
        } catch (Throwable ignored) {
            // GT ores / addon blocks can throw while building the pick stack
        }
        // 2) generic item of the block with the block metadata
        try {
            Item item = Item.getItemFromBlock(block);
            if (item != null) {
                return displayNameOf(new ItemStack(item, 1, meta));
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }

    private static String displayNameOf(ItemStack stack) {
        if (stack == null || stack.getItem() == null) {
            return null;
        }
        try {
            String name = stack.getDisplayName();
            if (name != null) {
                return name;
            }
        } catch (Throwable ignored) {
            // fall through
        }
        return null;
    }

    /**
     * @param name candidate display name
     * @return {@code true} when the name is a real localised name instead of a raw {@code tile.*} key
     */
    private static boolean isUsableName(String name) {
        if (name == null) {
            return false;
        }
        String trimmed = name.trim();
        if (trimmed.isEmpty()) {
            return false;
        }
        return !trimmed.startsWith("tile.") && !trimmed.startsWith("item.");
    }

    private static String localisedName(Block block) {
        try {
            return block.getLocalizedName();
        } catch (Throwable throwable) {
            // GregTech ore blocks and a few addons can throw while resolving names
            return null;
        }
    }

    private static boolean hasTileEntity(World world, int x, int y, int z) {
        if (world == null) {
            return false;
        }
        try {
            return world.getTileEntity(x, y, z) != null;
        } catch (Throwable throwable) {
            // a broken / partially loaded chunk must never break the snapshot
            return false;
        }
    }

    /**
     * @param block block to resolve
     * @return the {@code modid:name} registry id of the block
     */
    public static String blockId(Block block) {
        if (block == null) {
            return "minecraft:air";
        }
        try {
            cpw.mods.fml.common.registry.GameRegistry.UniqueIdentifier identifier =
                    cpw.mods.fml.common.registry.GameRegistry.findUniqueIdentifierFor(block);
            if (identifier != null) {
                return identifier.toString();
            }
        } catch (Throwable ignored) {
            // fall through to the raw registry name
        }
        try {
            Object name = Block.blockRegistry.getNameForObject(block);
            if (name != null) {
                return String.valueOf(name);
            }
        } catch (Throwable ignored) {
            // fall through to the unlocalised name
        }
        String unlocalised = block.getUnlocalizedName();
        return unlocalised == null ? "unknown:unknown" : unlocalised;
    }

    private static String entityName(Entity entity) {
        try {
            String name = entity.getCommandSenderName();
            if (name != null && !name.isEmpty()) {
                return name;
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return entity.getClass().getSimpleName();
    }

    private static String resolveHarvestTool(Block block, int meta) {
        if (block == null) {
            return null;
        }
        try {
            String tool = block.getHarvestTool(meta);
            return tool == null || tool.trim().isEmpty() ? null : tool.trim();
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static int resolveHarvestLevel(Block block, int meta) {
        if (block == null) {
            return -1;
        }
        try {
            return block.getHarvestLevel(meta);
        } catch (Throwable ignored) {
            return -1;
        }
    }

    /** Scan output bundle returned by {@link #scanNearbyBlocksReport(Minecraft, int, int, boolean, String, int)}. */
    public static final class ScanReport {

        public final JsonArray blocks;
        public final int totalFound;
        public final boolean truncated;

        public ScanReport(JsonArray blocks, int totalFound, boolean truncated) {
            this.blocks = blocks;
            this.totalFound = totalFound;
            this.truncated = truncated;
        }
    }

    /** Result of {@link #selectCandidates(List, int, int, int, int, int, boolean)}. */
    public static final class SelectionResult {

        public final List<ScanCandidate> selected;
        public final int totalFound;
        public final boolean truncated;

        public SelectionResult(List<ScanCandidate> selected, int totalFound, boolean truncated) {
            this.selected = selected;
            this.totalFound = totalFound;
            this.truncated = truncated;
        }
    }

    /** One scanned block before it is turned into JSON. */
    public static final class ScanCandidate {

        public final int x;
        public final int y;
        public final int z;
        public final String registryId;
        public final String displayName;
        public final int tier;
        public final double dist;
        public final boolean wood;
        public final boolean solid;
        public final boolean ore;
        public final boolean surfaceResource;

        public ScanCandidate(
                int x,
                int y,
                int z,
                String registryId,
                String displayName,
                int tier,
                double dist,
                boolean wood,
                boolean solid,
                boolean ore,
                boolean surfaceResource) {
            this.x = x;
            this.y = y;
            this.z = z;
            this.registryId = registryId;
            this.displayName = displayName;
            this.tier = tier;
            this.dist = dist;
            this.wood = wood;
            this.solid = solid;
            this.ore = ore;
            this.surfaceResource = surfaceResource;
        }
    }

    /** One scanned entity (drop / hostile) before it is turned into JSON. */
    private static final class EntityCandidate {

        private final Entity entity;
        private final double dist;

        private EntityCandidate(Entity entity, double dist) {
            this.entity = entity;
            this.dist = dist;
        }
    }

    /** Distance ordering used inside priority buckets and filtered scans. */
    private static final Comparator<ScanCandidate> DIST_ORDER = new Comparator<ScanCandidate>() {

        @Override
        public int compare(ScanCandidate left, ScanCandidate right) {
            return Double.compare(left.dist, right.dist);
        }
    };

    /** Entity scan ordering: closest first. */
    private static final Comparator<EntityCandidate> ENTITY_CANDIDATE_ORDER = new Comparator<EntityCandidate>() {

        @Override
        public int compare(EntityCandidate left, EntityCandidate right) {
            return Double.compare(left.dist, right.dist);
        }
    };
}
