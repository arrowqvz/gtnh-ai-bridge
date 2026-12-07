package com.gtnh.aibridge;

import cpw.mods.fml.client.registry.ClientRegistry;
import cpw.mods.fml.common.FMLCommonHandler;
import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.client.Minecraft;
import net.minecraft.client.settings.KeyBinding;
import net.minecraftforge.client.ClientCommandHandler;
import net.minecraftforge.common.MinecraftForge;

import com.gtnh.aibridge.action.ActionRegistry;
import com.gtnh.aibridge.core.AiBridgeClientCommand;
import com.gtnh.aibridge.core.AiStateController;
import com.gtnh.aibridge.server.AiRequestRouter;
import com.gtnh.aibridge.server.LocalNettyServer;

/**
 * Client-only initialization helper.
 *
 * <p>
 * Every {@code net.minecraft.client.*} / {@code KeyBinding} / event registration lives in this
 * {@code @SideOnly(Side.CLIENT)} class so the 1.7.10 class loader never has to load client classes on a dedicated
 * server (FML 1.7.10 has no {@code @Mod(clientSideOnly = true)} attribute, see
 * {@code protocol/ARCHITECTURE_CONTRACT.md} §1.1). {@link GtnhAiBridgeMod} only calls
 * {@link #init()} behind an {@code event.getSide().isClient()} guard.
 * </p>
 *
 * <p>
 * {@code init()} registers the global F8 key binding, wires the {@link AiStateController} onto both 1.7.10 event buses
 * (FML bus + Forge bus), starts the loopback HTTP/WebSocket bridge on {@code 127.0.0.1:17710} and installs a JVM
 * shutdown hook that releases the local port.
 * </p>
 */
@SideOnly(Side.CLIENT)
public final class ClientBootstrap {

    /** Name of the JVM shutdown hook that closes the loopback port. */
    public static final String SHUTDOWN_HOOK_NAME = "gtnhaibridge-shutdown";
    /**
     * Maximum time a bridge request may wait for the Minecraft client thread.
     *
     * <p>
     * Raised from {@code 5000L} to {@code 65000L} in 1.1.0: a {@code mine_block} on obsidian with a bare hand needs
     * several hundred client ticks, and the 5 s budget used to answer {@code ACTION_TIMEOUT} while the action was still
     * running. The cancelled request then kept pinning the active action slot (the historical "timeout occupies the
     * slot" deadlock). 65 s comfortably outlives the longest legitimate action while {@link AiRequestRouter} keeps its
     * own, independent 30 s guard for the request/response transport.
     * </p>
     */
    public static final long REQUEST_TIMEOUT_MILLIS = 65000L;

    private static boolean initialized;
    private static java.io.File configDir;
    private static KeyBinding toggleKey;
    private static AiStateController controller;
    private static LocalNettyServer server;

    private ClientBootstrap() {}

    /**
     * Records Forge's mod configuration directory during {@code preInit} so client wakewords persist in
     * {@code config/gtnhaibridge.json}.
     *
     * @param modConfigDir Forge configuration directory (may be {@code null})
     */
    public static synchronized void configure(java.io.File modConfigDir) {
        configDir = modConfigDir;
        if (controller != null && modConfigDir != null) {
            controller.getWakewordConfig().attachConfigFile(modConfigDir);
        }
    }

    /**
     * Registers the key binding, the safety controller, the loopback server and the shutdown hook.
     *
     * <p>
     * Idempotent: calling it twice (e.g. after a mod reload in a dev environment) does nothing.
     * </p>
     */
    public static synchronized void init() {
        if (initialized) {
            return;
        }
        initialized = true;

        toggleKey = new KeyBinding(
                AiStateController.TOGGLE_KEY_DESCRIPTION,
                AiStateController.DEFAULT_TOGGLE_KEY,
                AiStateController.TOGGLE_KEY_CATEGORY);
        ClientRegistry.registerKeyBinding(toggleKey);

        controller = new AiStateController(toggleKey);
        if (configDir != null) {
            controller.getWakewordConfig().attachConfigFile(configDir);
        }
        controller.setActionFactory(new ActionRegistry(Minecraft.getMinecraft()));
        controller.register();
        try {
            ClientCommandHandler.instance.registerCommand(new AiBridgeClientCommand(controller, "ai"));
            ClientCommandHandler.instance.registerCommand(new AiBridgeClientCommand(controller, "gtnhai"));
            GtnhAiBridgeMod.LOGGER.info("[GTNH-AI] registered client commands /ai and /gtnhai");
        } catch (Throwable throwable) {
            GtnhAiBridgeMod.LOGGER.warn("[GTNH-AI] failed to register /ai /gtnhai commands: {}", throwable.toString());
        }

        server = new LocalNettyServer(
                new AiRequestRouter(controller.getTaskQueue(), REQUEST_TIMEOUT_MILLIS));
        try {
            server.start();
            controller.setEventSink(server.getEventSink());
        } catch (Throwable throwable) {
            GtnhAiBridgeMod.LOGGER.error(
                    "[GTNH-AI] failed to bind the loopback bridge on {}:{} - the mod keeps running, but the AI bridge is offline",
                    LocalNettyServer.HOST,
                    Integer.valueOf(LocalNettyServer.resolvePort()),
                    throwable);
        }

        Runtime.getRuntime().addShutdownHook(new Thread(new Runnable() {

            @Override
            public void run() {
                shutdown();
            }
        }, SHUTDOWN_HOOK_NAME));
        GtnhAiBridgeMod.LOGGER.info("[GTNH-AI] client bootstrap complete (F8 toggles the AI takeover)");
    }

    /**
     * Stops the loopback server. Called from the JVM shutdown hook and safe to call multiple times.
     */
    public static void shutdown() {
        LocalNettyServer localServer = server;
        server = null;
        if (localServer != null) {
            try {
                localServer.stop();
            } catch (Throwable throwable) {
                GtnhAiBridgeMod.LOGGER.warn("[GTNH-AI] failed to stop the loopback bridge: {}", throwable.toString());
            }
        }
    }

    /**
     * @return the safety controller or {@code null} when {@link #init()} has not run yet
     */
    public static AiStateController getController() {
        return controller;
    }

    /**
     * @return the loopback server or {@code null} when {@link #init()} has not run yet
     */
    public static LocalNettyServer getServer() {
        return server;
    }

    /**
     * @return the registered F8 key binding
     */
    public static KeyBinding getToggleKey() {
        return toggleKey;
    }

    /**
     * @return {@code true} once {@link #init()} ran
     */
    public static boolean isInitialized() {
        return initialized;
    }

    /**
     * @return a short description of the wiring, used for log lines and developer diagnostics
     */
    public static String describe() {
        StringBuilder builder = new StringBuilder();
        builder.append("controller=")
                .append(controller == null ? "none" : (controller.isPaused() ? "paused" : "active"));
        builder.append(", side=")
                .append(FMLCommonHandler.instance().getSide());
        builder.append(", forgeBusRegistered=")
                .append(MinecraftForge.EVENT_BUS != null);
        builder.append(", http=")
                .append(server == null ? "offline" : ("http://" + LocalNettyServer.HOST + ":" + server.getPort()));
        return builder.toString();
    }
}
