package com.gtnh.aibridge.action;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.FramebufferCapturer;
import com.gtnh.aibridge.core.InventoryScanner;
import com.gtnh.aibridge.core.MiningStateGuard;
import com.gtnh.aibridge.core.WorldScanner;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiScreen;
import net.minecraft.client.gui.inventory.GuiContainer;
import net.minecraft.client.settings.KeyBinding;
import net.minecraft.entity.player.EntityPlayer;
import net.minecraft.inventory.Container;
import net.minecraft.inventory.Slot;
import net.minecraft.util.MovingObjectPosition;
import net.minecraft.util.Vec3;
import net.minecraft.world.World;

/**
 * The one and only {@link ActionHost} implementation that talks to Minecraft 1.7.10.
 *
 * <p>
 * It is created per action on the client thread by {@link ActionRegistry}; the actions themselves never import
 * {@code net.minecraft.*}, which keeps them unit testable (§5.4).
 * </p>
 *
 * <p>
 * <strong>Eye origin (§5.2):</strong> {@link #eyeX()} / {@link #eyeY()} / {@link #eyeZ()} delegate to
 * {@code player.getPosition(1.0F)}, exactly like {@code EntityRenderer.getMouseOver(...)} in 1.7.10. On the client
 * {@code player.posY} already contains the {@code 1.62} eye height, so it is never added again here.
 * </p>
 *
 * <p>
 * Every method is defensive: during a dimension change / disconnect the player, the world or the player controller can
 * disappear between two ticks, and a bridge must never crash the game because of that.
 * </p>
 */
@SideOnly(Side.CLIENT)
public final class MinecraftActionHost implements ActionHost {

    private final Minecraft mc;

    /**
     * @param mc the Minecraft client, must not be {@code null}
     */
    public MinecraftActionHost(Minecraft mc) {
        if (mc == null) {
            throw new IllegalArgumentException("mc must not be null");
        }
        this.mc = mc;
    }

    // ------------------------------------------------------------------
    // Player pose
    // ------------------------------------------------------------------

    @Override
    public boolean isInWorld() {
        return this.mc.thePlayer != null && this.mc.theWorld != null;
    }

    @Override
    public double eyeX() {
        Vec3 eye = eye();
        return eye == null ? 0.0D : eye.xCoord;
    }

    @Override
    public double eyeY() {
        Vec3 eye = eye();
        return eye == null ? 0.0D : eye.yCoord;
    }

    @Override
    public double eyeZ() {
        Vec3 eye = eye();
        return eye == null ? 0.0D : eye.zCoord;
    }

    private Vec3 eye() {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null) {
            return null;
        }
        try {
            // 1.7.10: getPosition(1.0F) is the eye origin used by EntityRenderer.getMouseOver (no +1.62 here!)
            return player.getPosition(1.0F);
        } catch (Throwable throwable) {
            return Vec3.createVectorHelper(player.posX, player.posY, player.posZ);
        }
    }

    @Override
    public float yaw() {
        EntityPlayer player = this.mc.thePlayer;
        return player == null ? 0.0F : player.rotationYaw;
    }

    @Override
    public float pitch() {
        EntityPlayer player = this.mc.thePlayer;
        return player == null ? 0.0F : player.rotationPitch;
    }

    @Override
    public void setRotation(float yaw, float pitch) {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null) {
            return;
        }
        player.rotationYaw = yaw;
        player.rotationPitch = pitch;
        player.prevRotationYaw = yaw;
        player.prevRotationPitch = pitch;
        player.rotationYawHead = yaw;
        player.prevRotationYawHead = yaw;
        refreshMouseOver();
    }

    /**
     * Recomputes {@code mc.objectMouseOver} so the next action / snapshot sees the new orientation immediately
     * (§5.4.1).
     */
    private void refreshMouseOver() {
        if (this.mc.entityRenderer == null || this.mc.theWorld == null || this.mc.thePlayer == null) {
            return;
        }
        try {
            this.mc.entityRenderer.getMouseOver(1.0F);
        } catch (Throwable ignored) {
            // never let a rendering helper break an action
        }
    }

    // ------------------------------------------------------------------
    // Hotbar
    // ------------------------------------------------------------------

    @Override
    public int heldSlot() {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null || player.inventory == null) {
            return 0;
        }
        return player.inventory.currentItem;
    }

    @Override
    public void selectHotbar(int slot) {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null || player.inventory == null) {
            return;
        }
        player.inventory.currentItem = slot;
    }

    @Override
    public void updateController() {
        if (this.mc.playerController == null) {
            return;
        }
        this.mc.playerController.updateController();
    }

    @Override
    public float blockReachDistance() {
        if (this.mc.playerController == null) {
            return 4.5F;
        }
        return this.mc.playerController.getBlockReachDistance();
    }

    // ------------------------------------------------------------------
    // World queries
    // ------------------------------------------------------------------

    @Override
    public boolean isAirBlock(int x, int y, int z) {
        World world = this.mc.theWorld;
        return world == null || world.isAirBlock(x, y, z);
    }

    @Override
    public String blockId(int x, int y, int z) {
        World world = this.mc.theWorld;
        if (world == null) {
            return "minecraft:air";
        }
        return WorldScanner.blockId(world.getBlock(x, y, z));
    }

    @Override
    public boolean isReplaceableBlock(int x, int y, int z) {
        World world = this.mc.theWorld;
        if (world == null) {
            return true;
        }
        try {
            // 1.7.10: Material.isReplaceable() — true for air, tall grass, flowers, snow layers, torches, ...
            return world.getBlock(x, y, z).getMaterial().isReplaceable();
        } catch (Throwable throwable) {
            return true;
        }
    }

    @Override
    public int blockMeta(int x, int y, int z) {
        World world = this.mc.theWorld;
        return world == null ? 0 : world.getBlockMetadata(x, y, z);
    }

    // ------------------------------------------------------------------
    // Crosshair
    // ------------------------------------------------------------------

    private MovingObjectPosition hit() {
        return this.mc.objectMouseOver;
    }

    @Override
    public boolean hasBlockCrosshair() {
        MovingObjectPosition hit = hit();
        return hit != null && hit.typeOfHit == MovingObjectPosition.MovingObjectType.BLOCK;
    }

    @Override
    public int crosshairX() {
        MovingObjectPosition hit = hit();
        return hit == null ? 0 : hit.blockX;
    }

    @Override
    public int crosshairY() {
        MovingObjectPosition hit = hit();
        return hit == null ? 0 : hit.blockY;
    }

    @Override
    public int crosshairZ() {
        MovingObjectPosition hit = hit();
        return hit == null ? 0 : hit.blockZ;
    }

    @Override
    public int crosshairSide() {
        MovingObjectPosition hit = hit();
        return hit == null ? 1 : hit.sideHit;
    }

    // ------------------------------------------------------------------
    // Block / item interaction
    // ------------------------------------------------------------------

    @Override
    public void clickBlock(int x, int y, int z, int side) {
        if (this.mc.playerController == null) {
            return;
        }
        MiningStateGuard.clearBlockHitDelay(this.mc.playerController);
        this.mc.playerController.clickBlock(x, y, z, side);
    }

    @Override
    public void onPlayerDamageBlock(int x, int y, int z, int side) {
        if (this.mc.playerController == null) {
            return;
        }
        this.mc.playerController.onPlayerDamageBlock(x, y, z, side);
        if (this.mc.effectRenderer != null) {
            try {
                this.mc.effectRenderer.addBlockHitEffects(x, y, z, side);
            } catch (Throwable ignored) {
                // cosmetic crack/chip particles must never fail mining
            }
        }
    }

    @Override
    public void resetBlockRemoving() {
        if (this.mc.playerController == null) {
            return;
        }
        this.mc.playerController.resetBlockRemoving();
    }

    @Override
    public void swingItem() {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null) {
            return;
        }
        player.swingItem();
    }

    @Override
    public boolean rightClickBlock(int x, int y, int z, int side, double hitX, double hitY, double hitZ) {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null || this.mc.theWorld == null || this.mc.playerController == null) {
            return false;
        }
        Vec3 hitVec = Vec3.createVectorHelper(hitX, hitY, hitZ);
        return this.mc.playerController
                .onPlayerRightClick(player, this.mc.theWorld, player.getCurrentEquippedItem(), x, y, z, side, hitVec);
    }

    @Override
    public void sendUseItem() {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null || this.mc.theWorld == null || this.mc.playerController == null) {
            return;
        }
        this.mc.playerController.sendUseItem(player, this.mc.theWorld, player.getCurrentEquippedItem());
    }

    @Override
    public void stopUsingItem() {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null || this.mc.playerController == null) {
            return;
        }
        this.mc.playerController.onStoppedUsingItem(player);
    }

    // ------------------------------------------------------------------
    // Container / GUI (§5.4.7 - §5.4.9)
    // ------------------------------------------------------------------

    @Override
    public boolean isGuiOpen() {
        return this.mc.currentScreen != null;
    }

    @Override
    public boolean isGuiContainerOpen() {
        return container() != null;
    }

    /**
     * @return the {@code Container} of the open {@code GuiContainer}, or {@code null} when no container GUI is open
     */
    private Container container() {
        GuiScreen screen = this.mc.currentScreen;
        if (!(screen instanceof GuiContainer)) {
            return null;
        }
        return ((GuiContainer) screen).inventorySlots;
    }

    @Override
    public int currentWindowId() {
        Container container = container();
        return container == null ? -1 : container.windowId;
    }

    @Override
    public int containerSlotCount() {
        Container container = container();
        if (container == null || container.inventorySlots == null) {
            return 0;
        }
        return container.inventorySlots.size();
    }

    @Override
    public void windowClick(int windowId, int slot, int button, int mode) {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null || this.mc.playerController == null) {
            return;
        }
        // 1.7.10 signature: windowClick(windowId, slotId, mouseButton, mode, player); it resolves the actual slot via
        // player.openContainer (which GuiContainer.initGui keeps in sync with its inventorySlots).
        this.mc.playerController.windowClick(windowId, slot, button, mode, player);
    }

    @Override
    public JsonObject cursorItemJson() {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null || player.inventory == null) {
            return null;
        }
        try {
            return InventoryScanner.itemToJson(player.inventory.getItemStack(), null);
        } catch (Throwable throwable) {
            // a broken NBT driven display name must never break a container action
            return null;
        }
    }

    @Override
    public JsonObject containerSlotItemJson(int slot) {
        Container container = container();
        if (container == null || container.inventorySlots == null || slot < 0
                || slot >= container.inventorySlots.size()) {
            return null;
        }
        Object element = container.inventorySlots.get(slot);
        if (!(element instanceof Slot)) {
            return null;
        }
        try {
            return InventoryScanner.itemToJson(((Slot) element).getStack(), Integer.valueOf(slot));
        } catch (Throwable throwable) {
            return null;
        }
    }

    @Override
    public void openInventory() {
        EntityPlayer player = this.mc.thePlayer;
        if (player == null) {
            return;
        }
        this.mc.displayGuiScreen(new net.minecraft.client.gui.inventory.GuiInventory(player));
    }

    @Override
    public void closeGui() {
        EntityPlayer player = this.mc.thePlayer;
        if (player != null) {
            try {
                // EntityClientPlayerMP.closeScreen() sends C0DPacketCloseWindow, clears the cursor stack and
                // (via EntityPlayerSP) calls mc.displayGuiScreen(null).
                player.closeScreen();
                if (!isGuiOpen()) {
                    return;
                }
            } catch (Throwable ignored) {
                // fall through to the plain screen reset below
            }
        }
        try {
            this.mc.displayGuiScreen(null);
        } catch (Throwable ignored) {
            // never let a screen transition break an action
        }
    }

    // ------------------------------------------------------------------
    // Simulated input
    // ------------------------------------------------------------------

    @Override
    public void setKeyState(Key key, boolean down) {
        KeyBinding binding = binding(key);
        if (binding == null) {
            return;
        }
        int keyCode = binding.getKeyCode();
        if (keyCode == 0) {
            return;
        }
        try {
            KeyBinding.setKeyBindState(keyCode, down);
        } catch (Throwable ignored) {
            // keyboard not initialised: nothing sensible to do
        }
    }

    private KeyBinding binding(Key key) {
        if (key == null || this.mc.gameSettings == null) {
            return null;
        }
        switch (key) {
            case FORWARD:
                return this.mc.gameSettings.keyBindForward;
            case BACK:
                return this.mc.gameSettings.keyBindBack;
            case LEFT:
                return this.mc.gameSettings.keyBindLeft;
            case RIGHT:
                return this.mc.gameSettings.keyBindRight;
            case JUMP:
                return this.mc.gameSettings.keyBindJump;
            case SNEAK:
                return this.mc.gameSettings.keyBindSneak;
            case SPRINT:
                return this.mc.gameSettings.keyBindSprint;
            case ATTACK:
                return this.mc.gameSettings.keyBindAttack;
            case USE_ITEM:
                return this.mc.gameSettings.keyBindUseItem;
            default:
                return null;
        }
    }

    @Override
    public String requestScreenshot(String outputPath, int maxDimension) {
        return FramebufferCapturer.INSTANCE.enqueue(outputPath, maxDimension);
    }

    @Override
    public JsonObject pollScreenshot(String captureId) {
        FramebufferCapturer.Outcome outcome = FramebufferCapturer.INSTANCE.poll(captureId);
        if (outcome == null) {
            return null;
        }
        if (outcome.error != null) {
            throw outcome.error;
        }
        return outcome.data;
    }

    @Override
    public void cancelScreenshot(String captureId) {
        FramebufferCapturer.INSTANCE.cancel(captureId);
    }

    /**
     * @return the wrapped Minecraft client
     */
    public Minecraft getMinecraft() {
        return this.mc;
    }
}
