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
        JsonArray result = BridgeJson.array();
        if (mc == null || mc.thePlayer == null || mc.theWorld == null) {
            return result;
        }
        World world = mc.theWorld;
        int clampedRadius = clampRadius(radius);
        int clampedMax = clampMaxBlocks(maxBlocks);

        EntityPlayer player = mc.thePlayer;
        int centerX = (int) Math.floor(player.posX);
        int centerY = playerFloorY(player);
        int centerZ = (int) Math.floor(player.posZ);

        List<Candidate> found = new ArrayList<Candidate>();
        for (int offsetX = -clampedRadius; offsetX <= clampedRadius; offsetX++) {
            for (int offsetY = -clampedRadius; offsetY <= clampedRadius; offsetY++) {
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
                    if (onlyWood && !wood && !BlockClassifier.isWoodBlock(registryId, localisedName, false)) {
                        continue;
                    }
                    int tier = BlockClassifier
                            .tierOf(registryId, localisedName, hasTileEntity(world, x, y, z), wood);
                    double deltaX = x + 0.5D - player.posX;
                    double deltaY = y + 0.5D - player.posY;
                    double deltaZ = z + 0.5D - player.posZ;
                    double dist = Math.sqrt(deltaX * deltaX + deltaY * deltaY + deltaZ * deltaZ);
                    found.add(new Candidate(x, y, z, registryId, tier, dist, wood, isSolid(block)));
                }
            }
        }

        Collections.sort(found, CANDIDATE_ORDER);

        for (int index = 0; index < found.size() && index < clampedMax; index++) {
            Candidate candidate = found.get(index);
            JsonObject entry = BridgeJson.object();
            entry.addProperty("block", candidate.registryId);
            entry.addProperty("meta", world.getBlockMetadata(candidate.x, candidate.y, candidate.z));
            entry.addProperty(
                    "displayName",
                    resolveDisplayName(
                            mc,
                            world,
                            candidate.x,
                            candidate.y,
                            candidate.z,
                            world.getBlock(candidate.x, candidate.y, candidate.z)));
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
            JsonArray signLines = extractSignText(world, candidate.x, candidate.y, candidate.z);
            if (signLines != null) {
                entry.add("signText", signLines);
            }
            result.add(entry);
        }
        return result;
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

    /** One scanned block before it is turned into JSON. */
    private static final class Candidate {

        private final int x;
        private final int y;
        private final int z;
        private final String registryId;
        private final int tier;
        private final double dist;
        private final boolean wood;
        private final boolean solid;

        private Candidate(int x, int y, int z, String registryId, int tier, double dist, boolean wood, boolean solid) {
            this.x = x;
            this.y = y;
            this.z = z;
            this.registryId = registryId;
            this.tier = tier;
            this.dist = dist;
            this.wood = wood;
            this.solid = solid;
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

    /** §5.3.2 ordering: interactive first, then by distance. */
    private static final Comparator<Candidate> CANDIDATE_ORDER = new Comparator<Candidate>() {

        @Override
        public int compare(Candidate left, Candidate right) {
            int byTier = Integer.compare(left.tier, right.tier);
            if (byTier != 0) {
                return byTier;
            }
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
