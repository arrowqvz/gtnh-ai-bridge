package com.gtnh.aibridge.core;

import java.util.List;
import java.util.Locale;

import com.gtnh.aibridge.server.LocalNettyServer;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.command.CommandBase;
import net.minecraft.command.ICommandSender;
import net.minecraft.util.ChatComponentText;

/**
 * Pure client-side {@code /gtnhai} and {@code /ai} command handler (1.3.0 / 1.4.0).
 *
 * <p>
 * Registered on Forge's {@code ClientCommandHandler} so commands never travel over the multiplayer network and work
 * identically in singleplayer and multiplayer servers:
 * </p>
 * <ul>
 * <li>{@code /gtnhai intro} — print concise structured control intro documentation locally</li>
 * <li>{@code /gtnhai wakeword <add|remove|list> [word...]} — manage multi-wakeword triggers persisted in config</li>
 * <li>{@code /gtnhai status|pause|resume|help|clear} — inspect or toggle bridge safety state</li>
 * <li>{@code /gtnhai <instruction...>} — queue an explicit wakeup trigger for the external AI agent</li>
 * </ul>
 */
@SideOnly(Side.CLIENT)
public final class AiBridgeClientCommand extends CommandBase {

    private final AiStateController controller;
    private final String commandName;

    /**
     * Creates the legacy {@code /ai} client command.
     *
     * @param controller bridge state controller
     */
    public AiBridgeClientCommand(AiStateController controller) {
        this(controller, "ai");
    }

    /**
     * Creates a client command under {@code commandName} (e.g. {@code "gtnhai"} or {@code "ai"}).
     *
     * @param controller bridge state controller
     * @param commandName slash command name without leading {@code /}
     */
    public AiBridgeClientCommand(AiStateController controller, String commandName) {
        if (controller == null) {
            throw new IllegalArgumentException("controller must not be null");
        }
        this.controller = controller;
        this.commandName = (commandName == null || commandName.trim().isEmpty()) ? "ai" : commandName.trim();
    }

    @Override
    public String getCommandName() {
        return commandName;
    }

    @Override
    public String getCommandUsage(ICommandSender sender) {
        return "/" + commandName + " <intro|wakeword|status|pause|resume|help|clear|instruction...>";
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
            sendChat(sender, "\u00a76[GTNH-AI] " + controller.statusLine()
                    + " | pendingTriggers=" + controller.getPendingTriggerCount()
                    + " | wakewords=" + controller.getWakewordConfig().list().size()
                    + " | use /" + commandName + " intro");
            return;
        }
        String sub = args[0].trim().toLowerCase(Locale.ROOT);
        if ("intro".equals(sub)) {
            int port = LocalNettyServer.resolvePort();
            List<String> lines = BridgeIntroDocument.buildIntroChatLines(port, controller.getWakewordConfig().list());
            for (String line : lines) {
                sendChat(sender, line);
            }
            return;
        }
        if ("wakeword".equals(sub) || "wakewords".equals(sub)) {
            handleWakewordCommand(sender, args);
            return;
        }
        if ("help".equals(sub) || "?".equals(sub)) {
            sendChat(sender, "\u00a7b[GTNH-AI] /" + commandName
                    + " intro | wakeword <add|remove|list> | status | pause | resume | clear | <task>");
            sendChat(sender, "\u00a77Hotkeys: F8 emergency takeover | Bridge: 127.0.0.1:"
                    + LocalNettyServer.resolvePort() + " (GET /intro)");
            return;
        }
        if ("status".equals(sub)) {
            String active = controller.getTaskQueue().getActiveActionName();
            sendChat(sender, "\u00a7a[GTNH-AI] "
                    + (controller.isPaused() ? "PAUSED(" + controller.getPauseReason().name() + ")" : "ACTIVE")
                    + " activeAction=" + (active == null ? "none" : active)
                    + " pendingTriggers=" + controller.getPendingTriggerCount()
                    + " chatBuffered=" + controller.getChatBuffer().size());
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
            sendChat(sender, "\u00a7e[GTNH-AI] Cleared pending triggers.");
            return;
        }

        int start = ("task".equals(sub) && args.length > 1) ? 1 : 0;
        String instruction = joinArgs(args, start);
        if (instruction.isEmpty()) {
            sendChat(sender, "\u00a7c[GTNH-AI] Usage: " + getCommandUsage(sender));
            return;
        }
        long id = controller.recordInGameTrigger("task", instruction);
        sendChat(sender, "\u00a7a[GTNH-AI] Queued trigger #" + id + ": \u00a7f" + instruction);
    }

    private void handleWakewordCommand(ICommandSender sender, String[] args) {
        WakewordConfigStore store = controller.getWakewordConfig();
        if (args.length < 2 || "list".equalsIgnoreCase(args[1].trim())) {
            List<String> words = store.list();
            sendChat(sender, "\u00a7a[GTNH-AI] Wakewords (" + words.size() + "): \u00a7f"
                    + (words.isEmpty() ? "(none)" : joinList(words)));
            return;
        }
        String op = args[1].trim().toLowerCase(Locale.ROOT);
        String word = joinArgs(args, 2);
        if ("add".equals(op)) {
            try {
                boolean added = store.add(word);
                if (added) {
                    sendChat(sender, "\u00a7a[GTNH-AI] Added wakeword '\u00a7f" + word.trim()
                            + "\u00a7a'. Active: \u00a7f" + joinList(store.list()));
                } else {
                    sendChat(sender, "\u00a7e[GTNH-AI] Wakeword '\u00a7f" + word.trim() + "\u00a7e' already exists.");
                }
            } catch (IllegalArgumentException invalid) {
                sendChat(sender, "\u00a7c[GTNH-AI] Invalid wakeword: " + invalid.getMessage());
            }
            return;
        }
        if ("remove".equals(op) || "del".equals(op) || "rm".equals(op)) {
            if (word.isEmpty()) {
                sendChat(sender, "\u00a7c[GTNH-AI] Usage: /" + commandName + " wakeword remove <word>");
                return;
            }
            boolean removed = store.remove(word);
            if (removed) {
                sendChat(sender, "\u00a7e[GTNH-AI] Removed wakeword '\u00a7f" + word
                        + "\u00a7e'. Active: \u00a7f" + (store.list().isEmpty() ? "(none)" : joinList(store.list())));
            } else {
                sendChat(sender, "\u00a7c[GTNH-AI] Wakeword '\u00a7f" + word + "\u00a7c' not found.");
            }
            return;
        }
        sendChat(sender, "\u00a7c[GTNH-AI] Usage: /" + commandName + " wakeword <add|remove|list> [word]");
    }

    private static String joinArgs(String[] args, int start) {
        StringBuilder text = new StringBuilder();
        for (int index = start; index < args.length; index++) {
            if (text.length() > 0) {
                text.append(' ');
            }
            text.append(args[index]);
        }
        return text.toString().trim();
    }

    private static String joinList(List<String> items) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < items.size(); i++) {
            if (i > 0) {
                sb.append(", ");
            }
            sb.append(items.get(i));
        }
        return sb.toString();
    }

    private static void sendChat(ICommandSender sender, String message) {
        if (sender != null) {
            sender.addChatMessage(new ChatComponentText(message));
        }
    }
}
