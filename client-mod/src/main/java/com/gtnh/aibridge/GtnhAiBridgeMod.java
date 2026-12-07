package com.gtnh.aibridge;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

import cpw.mods.fml.common.Mod;
import cpw.mods.fml.common.event.FMLInitializationEvent;
import cpw.mods.fml.common.event.FMLPostInitializationEvent;
import cpw.mods.fml.common.event.FMLPreInitializationEvent;
import cpw.mods.fml.relauncher.Side;

/**
 * Entry point of the GTNH AI Bridge mod.
 *
 * <p>
 * This mod is <strong>pure client side</strong>. {@code clientSideOnly = true} is the FML 1.8+ way of declaring that;
 * FML for Minecraft 1.7.10 does not have that attribute (the 1.7.10 {@code @Mod} only exposes {@code modid/name/version/
 * dependencies/useMetadata/acceptedMinecraftVersions/acceptableRemoteVersions/acceptableSaveVersions/bukkitPlugin/
 * certificateFingerprint/modLanguage/modLanguageAdapter/asmHookClass/canBeDeactivated/guiFactory/customProperties}).
 * Following {@code protocol/ARCHITECTURE_CONTRACT.md} the same guarantee is enforced with the 1.7.10 building blocks:
 * </p>
 * <ul>
 * <li>{@code acceptableRemoteVersions = "*"} so a server that does not ship this mod never rejects the client and vice
 * versa.</li>
 * <li>Every lifecycle handler returns immediately unless the FML side is {@link Side#CLIENT}.</li>
 * <li><strong>No</strong> {@code SimpleNetworkWrapper} / {@code C17PacketCustomPayload} channel is ever registered, so
 * nothing is ever transmitted through the Minecraft network stack. The bridge talks to the local AI process over a
 * loopback HTTP/WebSocket endpoint (127.0.0.1:17710) instead.</li>
 * </ul>
 */
@Mod(
        modid = GtnhAiBridgeMod.MODID,
        name = GtnhAiBridgeMod.NAME,
        version = GtnhAiBridgeMod.VERSION,
        acceptableRemoteVersions = "*")
public class GtnhAiBridgeMod {

    /** FML mod id. */
    public static final String MODID = "gtnhaibridge";
    /** Human readable mod name. */
    public static final String NAME = "GTNH AI Bridge";
    /** Mod version, kept in sync with {@code gradle.properties}. */
    public static final String VERSION = "1.4.0";

    /** Shared logger for the whole mod. */
    public static final Logger LOGGER = LogManager.getLogger(MODID);

    /**
     * Client-only pre-initialization. Configuration and any client-only wiring belongs here.
     *
     * @param event the FML pre-init event
     */
    @Mod.EventHandler
    public void preInit(FMLPreInitializationEvent event) {
        if (!event.getSide().isClient()) {
            return;
        }
        ClientBootstrap.configure(event.getModConfigurationDirectory());
        LOGGER.info("[GTNH-AI] preInit on client side (mod version {})", VERSION);
    }

    /**
     * Client-only initialization: key bindings, event-bus handlers and the loopback bridge are attached here through
     * the {@code @SideOnly(Side.CLIENT)} {@link ClientBootstrap} helper, so no {@code net.minecraft.client.*} class is
     * ever loaded on a dedicated server. Deliberately registers no network channel of any kind.
     *
     * @param event the FML init event
     */
    @Mod.EventHandler
    public void init(FMLInitializationEvent event) {
        if (!event.getSide().isClient()) {
            return;
        }
        LOGGER.info("[GTNH-AI] init on client side, binding the bridge control surface to 127.0.0.1:17710");
        ClientBootstrap.init();
    }

    /**
     * Client-only post-initialization hook, reserved for integrations that need every other mod loaded.
     *
     * @param event the FML post-init event
     */
    @Mod.EventHandler
    public void postInit(FMLPostInitializationEvent event) {
        if (!event.getSide().isClient()) {
            return;
        }
        LOGGER.info("[GTNH-AI] postInit on client side, mod is ready ({})", ClientBootstrap.describe());
    }
}
