package com.gtnh.aibridge.action;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFactory;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.ITickAction;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.client.Minecraft;

/**
 * Maps the wire {@code action} name to the concrete {@link ITickAction} of phase 2.
 *
 * <p>
 * All nine atomic actions of {@code ARCHITECTURE_CONTRACT.md} §5.4.1 – §5.4.9 are wired here: {@code look_at},
 * {@code move_step}, {@code select_hotbar}, {@code mine_block}, {@code interact_block}, {@code use_item},
 * {@code window_click}, {@code window_click_batch} and {@code close_gui}. The queue handled {@code stop_all} is
 * <strong>not</strong> part of this registry (it never becomes an {@link ITickAction}); unknown names make
 * {@link #create(String, JsonObject)} return {@code null} so the queue answers with {@code EXECUTION_ERROR}
 * ("action is not implemented").
 * </p>
 *
 * <p>
 * Every action is built with a fresh {@link MinecraftActionHost} and therefore shares no mutable state with a
 * previous action. {@link com.gtnh.aibridge.ClientBootstrap} installs this registry as the {@code ActionFactory} of the
 * {@code AiStateController}, so a request is routed here on the client thread.
 * </p>
 */
@SideOnly(Side.CLIENT)
public final class ActionRegistry implements ActionFactory {

    /** The action names implemented by this registry, in contract order. */
    public static final List<String> IMPLEMENTED_ACTIONS = Collections.unmodifiableList(
            Arrays.asList(
                    LookAction.NAME,
                    MoveAction.NAME,
                    SelectHotbarAction.NAME,
                    MineBlockAction.NAME,
                    InteractBlockAction.NAME,
                    UseItemAction.NAME,
                    WindowClickAction.NAME,
                    WindowClickBatchAction.NAME,
                    OpenInventoryAction.NAME,
                    CloseGuiAction.NAME,
                    ScreenshotAction.NAME,
                    GuiClickAction.NAME,
                    AttackEntityAction.NAME,
                    QuestAction.NAME,
                    SendChatAction.NAME,
                    SetFlightAction.NAME,
                    OcInputAction.NAME));

    private final Minecraft mc;

    /**
     * @param mc the Minecraft client; may be {@code null}, in which case {@link Minecraft#getMinecraft()} is resolved
     *        lazily when an action is created
     */
    public ActionRegistry(Minecraft mc) {
        this.mc = mc;
    }

    @Override
    public ITickAction create(String actionName, JsonObject params) {
        String name = normalize(actionName);
        if (name == null) {
            return null;
        }
        return create(name, params, new MinecraftActionHost(resolveClient()));
    }

    /**
     * Builds an action for an already normalised wire name against an explicit host.
     *
     * <p>
     * Package visible on purpose: it is the seam the unit tests use to exercise the full routing (including the
     * parameter defaults of every action) without a live Minecraft client. Production calls arrive through
     * {@link #create(String, JsonObject)} which supplies a {@link MinecraftActionHost}.
     * </p>
     *
     * @param actionName trimmed wire action name
     * @param params request {@code params} object, may be {@code null}
     * @param host Minecraft facing host
     * @return the action, or {@code null} when the name is not implemented
     */
    static ITickAction create(String actionName, JsonObject params, ActionHost host) {
        String name = normalize(actionName);
        if (name == null) {
            return null;
        }
        if (LookAction.NAME.equals(name)) {
            return new LookAction(host, params);
        }
        if (MoveAction.NAME.equals(name)) {
            return new MoveAction(host, params);
        }
        if (SelectHotbarAction.NAME.equals(name)) {
            return new SelectHotbarAction(host, params);
        }
        if (MineBlockAction.NAME.equals(name)) {
            return new MineBlockAction(host, params);
        }
        if (InteractBlockAction.NAME.equals(name)) {
            return new InteractBlockAction(host, params);
        }
        if (UseItemAction.NAME.equals(name)) {
            return new UseItemAction(host, params);
        }
        if (WindowClickAction.NAME.equals(name)) {
            return new WindowClickAction(host, params);
        }
        if (WindowClickBatchAction.NAME.equals(name)) {
            return new WindowClickBatchAction(host, params);
        }
        if (OpenInventoryAction.NAME.equals(name)) {
            return new OpenInventoryAction(host, params);
        }
        if (CloseGuiAction.NAME.equals(name)) {
            return new CloseGuiAction(host, params);
        }
        if (ScreenshotAction.NAME.equals(name)) {
            return new ScreenshotAction(host, params);
        }
        if (GuiClickAction.NAME.equals(name)) {
            return new GuiClickAction(host, params);
        }
        if (AttackEntityAction.NAME.equals(name)) {
            return new AttackEntityAction(host, params);
        }
        if (QuestAction.NAME.equals(name)) {
            return new QuestAction(host, params);
        }
        if (SendChatAction.NAME.equals(name)) {
            return new SendChatAction(host, params);
        }
        if (SetFlightAction.NAME.equals(name)) {
            return new SetFlightAction(host, params);
        }
        if (OcInputAction.NAME.equals(name)) {
            return new OcInputAction(host, params);
        }
        return null;
    }

    /**
     * @param actionName wire action name
     * @return {@code true} when this registry implements the action
     */
    public static boolean isImplemented(String actionName) {
        return normalize(actionName) != null;
    }

    /**
     * @param actionName wire action name, may be {@code null}
     * @return the trimmed name, or {@code null} when it is empty or not implemented
     */
    private static String normalize(String actionName) {
        if (actionName == null) {
            return null;
        }
        String name = actionName.trim();
        if (name.isEmpty() || !IMPLEMENTED_ACTIONS.contains(name)) {
            return null;
        }
        return name;
    }

    private Minecraft resolveClient() {
        Minecraft client = this.mc;
        if (client == null) {
            client = Minecraft.getMinecraft();
        }
        if (client == null) {
            throw ActionFailureException.executionError("the Minecraft client is not available");
        }
        return client;
    }
}
