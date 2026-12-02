package com.gtnh.aibridge.core;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.command.CommandBase;
import net.minecraft.command.ICommandSender;
import net.minecraft.util.ChatComponentText;

/**
 * Pure client-side {@code /ai ...} command handler (1.3.0).
 *
 * <p>
 * Registered on Forge's {@code ClientCommandHandler} so commands never travel over the multiplayer network and work
 * identically in singleplayer and multiplayer servers:
 * </p>
 * <ul>
 * <li>{@code /ai status} — print bridge pause/active status and pending triggers locally</li>
 * <li>{@code /ai pause} — immediately pause AI control</li>
 * <li>{@code /ai resume} — resume AI control</li>
 * <li>{@code /ai help} — print concise in-game help</li>
 * <li>{@code /ai <instruction...>} — push a wakeup trigger for the external AI agent</li>
 * </ul>
 */
@SideOnly(Side.CLIENT)
public final class AiBridgeClientCommand extends CommandBase {

    private final AiStateController controller;

    /**
     * @param controller bridge state controller
     */
    public AiBridgeClientCommand(AiStateController controller) {
        if (controller == null) {
            throw new IllegalArgumentException("controller must not be null");
        }
        this.controller = controller;
    }

    @Override
    public String getCommandName() {
        return "ai";
    }

    @Override
    public String getCommandUsage(ICommandSender sender) {
        return "/ai <status|pause|resume|help|instruction...>";
    }

    @Override
    public int getRequiredPermissionLevel() {
        return 0;
    }

    @Override
    public boolean canCommandSenderUseCommand(ICommandSender sender) {
        return true;
    }

    @Override
    public void processCommand(ICommandSender sender, String[] args) {
        if (args == null || args.length == 0) {
            sendChat(sender, "\u00a76[GTNH-AI] " + controller.statusLine() + " | pendingTriggers="
                    + controller.getPendingTriggerCount() + " | use /ai help");
            return;
        }
        String sub = args[0].trim().toLowerCase(java.util.Locale.ROOT);
        if ("help".equals(sub) || "?".equals(sub)) {
            sendChat(sender, "\u00a7b[GTNH-AI] /ai status | /ai pause | /ai resume | /ai <task instruction>");
            sendChat(sender, "\u00a77Hotkeys: F8 emergency takeover | Bridge: 127.0.0.1:17710");
            return;
        }
        if ("status".equals(sub)) {
            String active = controller.getTaskQueue().getActiveActionName();
            sendChat(sender, "\u00a7a[GTNH-AI] " + (controller.isPaused() ? "PAUSED(" + controller.getPauseReason().name() + ")" : "ACTIVE")
                    + " activeAction=" + (active == null ? "none" : active)
                    + " pendingTriggers=" + controller.getPendingTriggerCount());
            return;
        }
        if ("pause".equals(sub)) {
            String err = controller.applyPauseRequest(true);
            sendChat(sender, err == null ? "\u00a7e[GTNH-AI] AI control paused." : "\u00a7c[GTNH-AI] " + err);
            return;
        }
        if ("resume".equals(sub)) {
            String err = controller.applyPauseRequest(false);
            sendChat(sender, err == null ? "\u00a7a[GTNH-AI] AI control resumed." : "\u00a7c[GTNH-AI] " + err);
            return;
        }
        if ("clear".equals(sub)) {
            controller.ackTriggersJson(null);
            sendChat(sender, "\u00a7e[GTNH-AI] Cleared pending /ai triggers.");
            return;
        }

        int start = ("task".equals(sub) && args.length > 1) ? 1 : 0;
        StringBuilder text = new StringBuilder();
        for (int index = start; index < args.length; index++) {
            if (text.length() > 0) {
                text.append(' ');
            }
            text.append(args[index]);
        }
        String instruction = text.toString().trim();
        if (instruction.isEmpty()) {
            sendChat(sender, "\u00a7c[GTNH-AI] Usage: " + getCommandUsage(sender));
            return;
        }
        long id = controller.recordInGameTrigger("task", instruction);
        sendChat(sender, "\u00a7a[GTNH-AI] Queued trigger #" + id + ": \u00a7f" + instruction);
    }

    private static void sendChat(ICommandSender sender, String message) {
        if (sender != null) {
            sender.addChatMessage(new ChatComponentText(message));
        }
    }
}
