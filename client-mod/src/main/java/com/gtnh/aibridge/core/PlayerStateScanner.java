package com.gtnh.aibridge.core;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.entity.player.EntityPlayer;

/**
 * Builds the {@code player} object of the state snapshot ({@code protocol/schema.json} {@code definitions.PlayerInfo}).
 */
@SideOnly(Side.CLIENT)
public final class PlayerStateScanner {

    /**
     * @param player the client player, may be {@code null}
     * @return the {@code player} object or {@code null} when there is no player
     */
    public JsonObject scan(EntityPlayer player) {
        if (player == null) {
            return null;
        }
        JsonObject info = BridgeJson.object();

        JsonArray pos = BridgeJson.array();
        pos.add(BridgeJson.primitive(player.posX));
        pos.add(BridgeJson.primitive(player.posY));
        pos.add(BridgeJson.primitive(player.posZ));
        info.add("pos", pos);

        JsonArray motion = BridgeJson.array();
        motion.add(BridgeJson.primitive(player.motionX));
        motion.add(BridgeJson.primitive(player.motionY));
        motion.add(BridgeJson.primitive(player.motionZ));
        info.add("motion", motion);

        info.addProperty("yaw", player.rotationYaw);
        info.addProperty("pitch", player.rotationPitch);
        info.addProperty("health", player.getHealth());
        info.addProperty("maxHealth", player.getMaxHealth());
        info.addProperty("food", player.getFoodStats().getFoodLevel());
        info.addProperty("saturation", player.getFoodStats().getSaturationLevel());
        info.addProperty("heldSlot", player.inventory == null ? 0 : player.inventory.currentItem);
        info.addProperty("onGround", player.onGround);
        info.addProperty("inWater", player.isInWater());
        info.addProperty("air", player.getAir());
        boolean allowFlying = player.capabilities != null && player.capabilities.allowFlying;
        boolean isFlying = player.capabilities != null && player.capabilities.isFlying;
        info.addProperty("allowFlying", allowFlying);
        info.addProperty("isFlying", isFlying);
        if (player.capabilities != null) {
            info.addProperty("flySpeed", player.capabilities.getFlySpeed());
        }
        info.addProperty("isDead", player.isDead);
        info.addProperty("dimension", player.dimension);
        // 1.1.0: damage feedback + day/night cycle, used by the planner to avoid acting while being hit and to time
        // sleeping / mob spawning decisions
        info.addProperty("hurtTime", player.hurtTime);
        info.addProperty("worldTime", player.worldObj != null ? player.worldObj.getWorldTime() % 24000L : 0L);
        return info;
    }
}
