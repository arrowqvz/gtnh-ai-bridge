package com.gtnh.aibridge.core;

import java.util.ArrayList;
import java.util.List;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.gtnh.aibridge.GtnhAiBridgeMod;

/**
 * Self-describing Intro documentation built directly into the client mod (1.4.0).
 *
 * <p>
 * Exposed over HTTP ({@code GET /intro} as JSON, or {@code GET /intro?format=text} as Markdown), WebSocket
 * ({@code cmd: "get_intro"}), and in-game ({@code /gtnhai intro} / {@code /ai intro}) so any newly connected AI agent
 * can discover the full control contract, actions, prohibitions, and GTNH tips in a single call.
 * </p>
 */
public final class BridgeIntroDocument {

    private BridgeIntroDocument() {}

    /**
     * Builds the structured JSON intro document returned by {@code GET /intro} and {@code cmd: "get_intro"}.
     *
     * @param port loopback TCP port
     * @param wakewords currently configured client wakewords
     * @return structured intro JSON document
     */
    public static JsonObject buildIntroJson(int port, List<String> wakewords) {
        JsonObject doc = BridgeJson.object();
        doc.addProperty("mod", GtnhAiBridgeMod.MODID);
        doc.addProperty("name", GtnhAiBridgeMod.NAME);
        doc.addProperty("version", GtnhAiBridgeMod.VERSION);
        doc.addProperty(
                "architecture",
                "100% pure client-side Forge 1.7.10 mod; zero server plugins, zero C17 custom network channels, loopback-only 127.0.0.1:"
                        + port);
        doc.addProperty(
                "summary",
                "Read state/chat/AE2/OC/NEI over HTTP or WebSocket, take F8-guarded client actions, and capture OpenGL screenshots.");

        JsonObject endpoints = BridgeJson.object();
        String base = "http://127.0.0.1:" + port;
        endpoints.addProperty("intro", "GET " + base + "/intro (?format=text for Markdown)");
        endpoints.addProperty("health", "GET " + base + "/health");
        endpoints.addProperty("state", "GET " + base + "/state");
        endpoints.addProperty("chat", "GET " + base + "/chat (?sinceId=0&limit=30&wakewordsOnly=false)");
        endpoints.addProperty("wakewords", "GET " + base + "/wakewords");
        endpoints.addProperty("recipes", "GET " + base + "/recipes?query=<item>&mode=crafting|usage");
        endpoints.addProperty("quests", "GET " + base + "/quests");
        endpoints.addProperty("screenshot", "GET " + base + "/screenshot");
        endpoints.addProperty("triggers", "GET " + base + "/triggers (?ack=true)");
        endpoints.addProperty("help", "GET " + base + "/help");
        endpoints.addProperty("websocket", "ws://127.0.0.1:" + port + "/ws");
        doc.add("endpoints", endpoints);

        JsonArray commands = BridgeJson.array();
        commands.add(BridgeJson.primitive("ping"));
        commands.add(BridgeJson.primitive("get_intro"));
        commands.add(BridgeJson.primitive("get_state"));
        commands.add(BridgeJson.primitive("get_chat"));
        commands.add(BridgeJson.primitive("get_wakewords"));
        commands.add(BridgeJson.primitive("manage_wakewords"));
        commands.add(BridgeJson.primitive("get_quests"));
        commands.add(BridgeJson.primitive("get_recipes"));
        commands.add(BridgeJson.primitive("get_triggers"));
        commands.add(BridgeJson.primitive("ack_triggers"));
        commands.add(BridgeJson.primitive("set_paused"));
        commands.add(BridgeJson.primitive("action"));
        doc.add("wsCommands", commands);

        JsonArray events = BridgeJson.array();
        events.add(BridgeJson.primitive(BridgeJson.EVENT_BRIDGE_HELLO));
        events.add(BridgeJson.primitive(BridgeJson.EVENT_MANUAL_OVERRIDE_CHANGED));
        events.add(BridgeJson.primitive(BridgeJson.EVENT_SAFETY_AUTO_PAUSED));
        events.add(BridgeJson.primitive(BridgeJson.EVENT_IN_GAME_TRIGGER));
        events.add(BridgeJson.primitive(BridgeJson.EVENT_CHAT_MESSAGE));
        events.add(BridgeJson.primitive(BridgeJson.EVENT_WAKEWORD_TRIGGERED));
        doc.add("wsEvents", events);

        JsonArray actions = BridgeJson.array();
        actions.add(actionSpec("look_at", "{pos:[x,y,z]} or {yaw,pitch}", "Rotate camera and refresh crosshair."));
        actions.add(actionSpec("move_step", "{direction:forward|back|left|right|jump|sneak|sprint, ticks:1..200, sprint?, sneak?, jump?}", "Move/swim/fly step; auto-floats in water unless sneaking."));
        actions.add(actionSpec("set_flight", "{flying:boolean, liftTicks?:0..20}", "Toggle creative/armor flight via vanilla capabilities packet (requires allowFlying)."));
        actions.add(actionSpec("select_hotbar", "{slot:0..8}", "Switch held hotbar slot."));
        actions.add(actionSpec("mine_block", "{pos:[x,y,z], maxTicks?:200}", "Break target block safely without chat open; switches tool via CLI."));
        actions.add(actionSpec("interact_block", "{pos:[x,y,z], side?:0..5, sneak?:false}", "Right-click block/machine/chest/AE2 terminal/OC screen."));
        actions.add(actionSpec("use_item", "{ticks?:1..200, release?:true, sneak?:false}", "Use held item (eat food, Travel Staff blink with sneak=true or anchor with sneak=false)."));
        actions.add(actionSpec("window_click", "{slot, button?:0..8, mode?:0..6, windowId?}", "Click container slot (mode=2 uses button 0..8 for hotbar swap)."));
        actions.add(actionSpec("window_click_batch", "{clicks:[...], delayTicks?:1, closeWhenDone?:false}", "Execute multiple container clicks atomically."));
        actions.add(actionSpec("open_inventory", "{}", "Open survival inventory GUI for 2x2 crafting / slot swaps."));
        actions.add(actionSpec("close_gui", "{windowId?}", "Close active GUI cleanly."));
        actions.add(actionSpec("gui_click", "{x, y, normalized?, button?:0..2} or {keyCode, keyChar?}", "Dispatch mouse click or key to any GuiScreen."));
        actions.add(actionSpec("oc_input", "{text?, enter?:true, ctrlC?:false, keyCode?, waitTicks?:5}", "Paste text/Enter/Ctrl+C into open OpenComputers Screen and read back TextBuffer lines."));
        actions.add(actionSpec("attack_entity", "{entityId?, maxRange?:4.5}", "Aim and attack target or nearest hostile mob."));
        actions.add(actionSpec("quest_action", "{op:checkbox|claim|detect, questId, taskIndex?:0}", "Trigger BetterQuesting checkbox/claim/detect."));
        actions.add(actionSpec("send_chat", "{message:<=100 chars}", "Send controlled chat or slash command (e.g. /home); blocks dangerous admin commands."));
        actions.add(actionSpec("screenshot", "{outputPath?, maxDimension?:1280}", "Capture OpenGL framebuffer to PNG (allowed while PAUSED)."));
        actions.add(actionSpec("stop_all", "{}", "Emergency stop: abort active action, clear queue, release keys."));
        doc.add("actions", actions);

        JsonArray inGame = BridgeJson.array();
        inGame.add(BridgeJson.primitive("/gtnhai intro"));
        inGame.add(BridgeJson.primitive("/gtnhai wakeword <add|remove|list> [word]"));
        inGame.add(BridgeJson.primitive("/gtnhai status | pause | resume | help | clear | <task>"));
        inGame.add(BridgeJson.primitive("/ai ... (alias of /gtnhai)"));
        doc.add("inGameCommands", inGame);

        JsonArray configuredWords = BridgeJson.array();
        if (wakewords != null) {
            for (String word : wakewords) {
                configuredWords.add(BridgeJson.primitive(word));
            }
        }
        doc.add("wakewords", configuredWords);

        JsonArray prohibitions = BridgeJson.array();
        prohibitions.add(BridgeJson.primitive("NEVER guess unfamiliar crafting recipes: call GET /recipes (or skills_cli.py recipe) BEFORE placing items in a workbench."));
        prohibitions.add(BridgeJson.primitive("NEVER mine blocks while holding food or non-matching tools; select the best matching tool first."));
        prohibitions.add(BridgeJson.primitive("NEVER deposit/withdraw into phantom slots: in GT ModularUI and AE2 GUIs, require isPlayerInventory==false AND isPhantom==false for real machine slots."));
        prohibitions.add(BridgeJson.primitive("NEVER trigger EnderIO Staff of Traveling without first checking energyStored (RF) and aiming carefully."));
        prohibitions.add(BridgeJson.primitive("NEVER auto-unpause on casual chat wakewords: inspect WAKEWORD_TRIGGERED / GET /chat content and confirm it is an actionable user request."));
        prohibitions.add(BridgeJson.primitive("ALWAYS respect F8 manual takeover and SAFETY_AUTO_PAUSED immediately."));
        doc.add("prohibitions", prohibitions);

        JsonArray tips = BridgeJson.array();
        tips.add(BridgeJson.primitive("Unknown block/machine: use explore_interact (approach -> look -> right-click -> optional gentle left-click -> screenshot) instead of blind clicking."));
        tips.add(BridgeJson.primitive("Flight gear (Angel Ring / Infinity Armor / GraviSuite): inspect player.allowFlying & player.isFlying, toggle with set_flight, and use goto --fly for free 3D travel."));
        tips.add(BridgeJson.primitive("Staff of Traveling (EnderIO:itemTravelStaff): sneak=true + use_item blinks forward; sneak=false + use_item teleports to aimed Travel Anchor."));
        tips.add(BridgeJson.primitive("AE2 GUIs expose openGui.guiMeta.ae2 (items, searchText, CraftConfirm missing materials, CraftingCPU entries); pair with screenshot for dense layouts."));
        tips.add(BridgeJson.primitive("OpenComputers Screen exposes openGui.guiMeta.oc.lines; send commands with oc_input {text, enter:true, waitTicks:8} and inspect returned screen lines."));
        tips.add(BridgeJson.primitive("Underground scanning uses yRadius=3 and immediate 5x6x5 shell retention so stone/ores never truncate overhead or floor blocks."));
        doc.add("tips", tips);

        return doc;
    }

    /**
     * Builds concise colored chat lines for {@code /gtnhai intro}.
     *
     * @param port bridge TCP port
     * @param wakewords configured wakewords
     * @return list of chat lines to print locally
     */
    public static List<String> buildIntroChatLines(int port, List<String> wakewords) {
        List<String> lines = new ArrayList<String>();
        lines.add("\u00a76[GTNH-AI] \u00a7fv" + GtnhAiBridgeMod.VERSION + " Pure Client Bridge (127.0.0.1:" + port + ")");
        lines.add("\u00a7bEndpoints: \u00a77/intro /state /chat /wakewords /recipes /quests /screenshot /ws");
        lines.add("\u00a7bCore Skills: \u00a77goto(--fly) flight travel explore_interact mine craft recipe ae2 oc chat_log");
        lines.add("\u00a7eRules: \u00a77Check NEI before craft | Skip phantom slots | Check Staff RF | F8 = instant takeover");
        StringBuilder words = new StringBuilder();
        if (wakewords != null && !wakewords.isEmpty()) {
            for (int i = 0; i < wakewords.size(); i++) {
                if (i > 0) {
                    words.append(", ");
                }
                words.append(wakewords.get(i));
            }
        } else {
            words.append("(none)");
        }
        lines.add("\u00a7aWakewords: \u00a7f" + words + " \u00a77(/gtnhai wakeword add|remove|list)");
        return lines;
    }

    /**
     * Renders a compact Markdown representation for {@code GET /intro?format=text}.
     *
     * @param port bridge TCP port
     * @param wakewords configured wakewords
     * @return Markdown intro text
     */
    public static String buildIntroMarkdown(int port, List<String> wakewords) {
        JsonObject doc = buildIntroJson(port, wakewords);
        StringBuilder sb = new StringBuilder();
        sb.append("# GTNH AI Bridge v").append(GtnhAiBridgeMod.VERSION).append(" — Agent Intro\n\n");
        sb.append("- Architecture: ").append(BridgeJson.getString(doc, "architecture", "")).append('\n');
        sb.append("- Endpoints: `GET /intro`, `GET /state`, `GET /chat`, `GET /wakewords`, `GET /recipes`, `GET /quests`, `GET /screenshot`, `WS /ws`\n");
        sb.append("- In-game: `/gtnhai intro`, `/gtnhai wakeword <add|remove|list>`, `/gtnhai status|pause|resume|<task>` (alias `/ai`)\n");
        sb.append("- Wakewords: ");
        if (wakewords == null || wakewords.isEmpty()) {
            sb.append("(none)\n");
        } else {
            for (int i = 0; i < wakewords.size(); i++) {
                if (i > 0) {
                    sb.append(", ");
                }
                sb.append('`').append(wakewords.get(i)).append('`');
            }
            sb.append('\n');
        }
        sb.append("\n## Actions\n");
        JsonArray actions = doc.getAsJsonArray("actions");
        for (int i = 0; i < actions.size(); i++) {
            JsonObject a = actions.get(i).getAsJsonObject();
            sb.append("- `").append(BridgeJson.getString(a, "name", "")).append("` ")
                    .append(BridgeJson.getString(a, "params", ""))
                    .append(" — ").append(BridgeJson.getString(a, "description", "")).append('\n');
        }
        sb.append("\n## Prohibitions\n");
        JsonArray prohibitions = doc.getAsJsonArray("prohibitions");
        for (int i = 0; i < prohibitions.size(); i++) {
            sb.append("- ").append(prohibitions.get(i).getAsString()).append('\n');
        }
        sb.append("\n## Tips\n");
        JsonArray tips = doc.getAsJsonArray("tips");
        for (int i = 0; i < tips.size(); i++) {
            sb.append("- ").append(tips.get(i).getAsString()).append('\n');
        }
        return sb.toString();
    }

    private static JsonObject actionSpec(String name, String params, String description) {
        JsonObject obj = BridgeJson.object();
        obj.addProperty("name", name);
        obj.addProperty("params", params);
        obj.addProperty("description", description);
        return obj;
    }
}
