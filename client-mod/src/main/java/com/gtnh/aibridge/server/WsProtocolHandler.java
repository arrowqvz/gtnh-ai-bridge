package com.gtnh.aibridge.server;

import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.SocketAddress;
import java.util.Collections;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.gtnh.aibridge.GtnhAiBridgeMod;
import com.gtnh.aibridge.core.BridgeEventSink;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.MainThreadTaskQueue;
import com.gtnh.aibridge.core.PauseReason;

import io.netty.buffer.ByteBuf;
import io.netty.buffer.Unpooled;
import io.netty.channel.Channel;
import io.netty.channel.ChannelFuture;
import io.netty.channel.ChannelFutureListener;
import io.netty.channel.ChannelHandler;
import io.netty.channel.ChannelHandlerContext;
import io.netty.channel.SimpleChannelInboundHandler;
import io.netty.handler.codec.http.DefaultFullHttpResponse;
import io.netty.handler.codec.http.FullHttpRequest;
import io.netty.handler.codec.http.FullHttpResponse;
import io.netty.handler.codec.http.HttpHeaders;
import io.netty.handler.codec.http.HttpRequest;
import io.netty.handler.codec.http.HttpResponseStatus;
import io.netty.handler.codec.http.HttpVersion;
import io.netty.handler.codec.http.QueryStringDecoder;
import io.netty.handler.codec.http.websocketx.BinaryWebSocketFrame;
import io.netty.handler.codec.http.websocketx.CloseWebSocketFrame;
import io.netty.handler.codec.http.websocketx.ContinuationWebSocketFrame;
import io.netty.handler.codec.http.websocketx.PingWebSocketFrame;
import io.netty.handler.codec.http.websocketx.PongWebSocketFrame;
import io.netty.handler.codec.http.websocketx.TextWebSocketFrame;
import io.netty.handler.codec.http.websocketx.WebSocketFrame;
import io.netty.handler.codec.http.websocketx.WebSocketServerHandshaker;
import io.netty.handler.codec.http.websocketx.WebSocketServerHandshakerFactory;
import io.netty.util.AttributeKey;
import io.netty.util.CharsetUtil;

/**
 * Single port HTTP + WebSocket protocol handler for the loopback bridge.
 *
 * <p>
 * One {@code 127.0.0.1:17710} listener serves three endpoints as required by {@code protocol/schema.json}:
 * </p>
 * <ul>
 * <li>{@code GET /health} – liveness / status document (plain HTTP),</li>
 * <li>{@code GET /state} – the current {@code StateSnapshot} (plain HTTP),</li>
 * <li>{@code GET /quests} – the BetterQuesting progress document (plain HTTP, 1.1.0),</li>
 * <li>{@code ws://127.0.0.1:17710/ws} – the request/response + event channel used by the AI brain.</li>
 * </ul>
 *
 * <p>
 * The implementation is written against the Netty <strong>4.0.10.Final</strong> API that Minecraft 1.7.10 ships
 * ({@code HttpHeaders.Names.*} instead of the 4.1 {@code HttpHeaderNames}) and Gson <strong>2.2.4</strong>. Requests are
 * always forwarded to a {@link BridgeRequestHandler} (see {@link AiRequestRouter}) from a dedicated dispatch thread so
 * the Netty IO threads never block and never touch Minecraft state.
 * </p>
 */
@ChannelHandler.Sharable
public final class WsProtocolHandler extends SimpleChannelInboundHandler<Object> implements BridgeEventSink {

    private static final Logger LOGGER = LogManager.getLogger("gtnhaibridge");

    /** WebSocket endpoint path. */
    public static final String WEBSOCKET_PATH = "/ws";
    /** Health endpoint path. */
    public static final String HEALTH_PATH = "/health";
    /** State endpoint path. */
    public static final String STATE_PATH = "/state";
    /** Quest progress endpoint path (1.1.0). */
    public static final String QUESTS_PATH = "/quests";
    /** NEI recipe lookup endpoint path (1.3.2). */
    public static final String RECIPES_PATH = "/recipes";
    /** Self-describing structured Intro document endpoint path (1.4.0). */
    public static final String INTRO_PATH = "/intro";
    /** Client chat history ring buffer endpoint path (1.4.0). */
    public static final String CHAT_PATH = "/chat";
    /** Configured client wakewords endpoint path (1.4.0). */
    public static final String WAKEWORDS_PATH = "/wakewords";
    /** Screenshot capture endpoint path (1.2.0). */
    public static final String SCREENSHOT_PATH = "/screenshot";
    /** Pending in-game /ai triggers endpoint path (1.3.0). */
    public static final String TRIGGERS_PATH = "/triggers";
    /** Machine/agent readable help endpoint path (1.3.0). */
    public static final String HELP_PATH = "/help";

    /** Netty 4.0.10 attribute key (one handshaker per connection; 4.0.x uses the public constructor). */
    @SuppressWarnings("unchecked")
    private static final AttributeKey<WebSocketServerHandshaker> HANDSHAKER =
            new AttributeKey<WebSocketServerHandshaker>("gtnhaibridge.handshaker");

    private final BridgeRequestHandler requestHandler;
    private volatile int port;
    private final Gson gson = new Gson();
    private final Set<Channel> sessions = Collections
            .newSetFromMap(new ConcurrentHashMap<Channel, Boolean>(8, 0.9F, 1));
    private final ExecutorService dispatchExecutor;

    /**
     * @param requestHandler handler invoked for every bridge request, must not be {@code null}
     * @param port port the server is bound to, only used for the self describing payloads
     */
    public WsProtocolHandler(BridgeRequestHandler requestHandler, int port) {
        if (requestHandler == null) {
            throw new IllegalArgumentException("requestHandler must not be null");
        }
        this.requestHandler = requestHandler;
        this.port = port;
        this.dispatchExecutor = Executors.newSingleThreadExecutor(new ThreadFactory() {

            private final AtomicInteger counter = new AtomicInteger();

            @Override
            public Thread newThread(Runnable runnable) {
                Thread thread = new Thread(runnable, "gtnhaibridge-dispatch-" + counter.incrementAndGet());
                thread.setDaemon(true);
                return thread;
            }
        });
    }

    // ------------------------------------------------------------------
    // Netty inbound
    // ------------------------------------------------------------------

    @Override
    protected void channelRead0(ChannelHandlerContext ctx, Object msg) throws Exception {
        if (!isLoopbackConnection(ctx.channel())) {
            LOGGER.warn("[GTNH-AI] rejecting non loopback connection from {}", ctx.channel().remoteAddress());
            ctx.close();
            return;
        }
        if (msg instanceof FullHttpRequest) {
            handleHttpRequest(ctx, (FullHttpRequest) msg);
        } else if (msg instanceof WebSocketFrame) {
            handleWebSocketFrame(ctx, (WebSocketFrame) msg);
        } else {
            LOGGER.debug("[GTNH-AI] unsupported payload {}", msg.getClass().getName());
            ctx.close();
        }
    }

    @Override
    public void channelInactive(ChannelHandlerContext ctx) throws Exception {
        sessions.remove(ctx.channel());
        super.channelInactive(ctx);
    }

    @Override
    public void exceptionCaught(ChannelHandlerContext ctx, Throwable cause) {
        LOGGER.warn("[GTNH-AI] connection error on {}: {}", ctx.channel().remoteAddress(), cause.toString());
        ctx.close();
    }

    // ------------------------------------------------------------------
    // HTTP
    // ------------------------------------------------------------------

    private void handleHttpRequest(ChannelHandlerContext ctx, FullHttpRequest request) {
        if (!request.getDecoderResult().isSuccess()) {
            sendJson(ctx, HttpResponseStatus.BAD_REQUEST, errorBody("malformed HTTP request"));
            return;
        }
        QueryStringDecoder decoder = new QueryStringDecoder(request.getUri());
        String path = decoder.path();

        if (WEBSOCKET_PATH.equals(path)) {
            handleWebSocketHandshake(ctx, request);
            return;
        }
        if (HEALTH_PATH.equals(path)) {
            handleHealth(ctx);
            return;
        }
        if (STATE_PATH.equals(path)) {
            handleState(ctx);
            return;
        }
        if (QUESTS_PATH.equals(path)) {
            handleQuests(ctx);
            return;
        }
        if (RECIPES_PATH.equals(path)) {
            handleRecipes(ctx, decoder);
            return;
        }
        if (INTRO_PATH.equals(path)) {
            handleIntro(ctx, decoder);
            return;
        }
        if (CHAT_PATH.equals(path)) {
            handleChat(ctx, decoder);
            return;
        }
        if (WAKEWORDS_PATH.equals(path)) {
            handleWakewords(ctx);
            return;
        }
        if (SCREENSHOT_PATH.equals(path)) {
            handleScreenshot(ctx, decoder);
            return;
        }
        if (TRIGGERS_PATH.equals(path)) {
            handleTriggers(ctx, decoder);
            return;
        }
        if (HELP_PATH.equals(path)) {
            handleHelp(ctx);
            return;
        }
        if ("/".equals(path) || "".equals(path)) {
            handleIndex(ctx);
            return;
        }
        sendJson(ctx, HttpResponseStatus.NOT_FOUND, errorBody("unknown endpoint: " + path));
    }

    private void handleWebSocketHandshake(ChannelHandlerContext ctx, FullHttpRequest request) {
        if (!isWebSocketUpgrade(request)) {
            sendJson(ctx, HttpResponseStatus.BAD_REQUEST, errorBody("/ws requires a WebSocket upgrade"));
            return;
        }
        WebSocketServerHandshakerFactory factory = new WebSocketServerHandshakerFactory(
                getWebSocketLocation(request),
                null,
                true,
                LocalNettyServer.MAX_WEBSOCKET_FRAME_SIZE);
        WebSocketServerHandshaker handshaker;
        try {
            handshaker = factory.newHandshaker(request);
        } catch (Throwable throwable) {
            sendJson(ctx, HttpResponseStatus.BAD_REQUEST, errorBody("invalid WebSocket handshake"));
            return;
        }
        if (handshaker == null) {
            WebSocketServerHandshakerFactory.sendUnsupportedWebSocketVersionResponse(ctx.channel());
            return;
        }
        ctx.channel().attr(HANDSHAKER).set(handshaker);
        sessions.add(ctx.channel());
        handshaker.handshake(ctx.channel(), request);
        LOGGER.info("[GTNH-AI] WebSocket client connected: {} ({} session(s))", ctx.channel().remoteAddress(),
                Integer.valueOf(sessions.size()));
        sendBridgeHello(ctx.channel());
    }

    private void handleHealth(final ChannelHandlerContext ctx) {
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                sendJson(ctx, HttpResponseStatus.OK, buildHealthBody());
            }
        });
    }

    private JsonObject buildHealthBody() {
        JsonObject ping = executeRequest(buildRequest("http-health", MainThreadTaskQueue.CMD_PING));
        JsonObject data = BridgeJson.getObject(ping, "data");
        JsonObject body = BridgeJson.object();
        body.addProperty("status", ping.has("error") ? "degraded" : "ok");
        body.addProperty("mod", GtnhAiBridgeMod.MODID);
        body.addProperty("version", GtnhAiBridgeMod.VERSION);

        JsonObject transport = BridgeJson.object();
        transport.addProperty("bindAddress", LocalNettyServer.HOST);
        transport.addProperty("port", Integer.valueOf(port));
        transport.addProperty("websocket", "ws://" + LocalNettyServer.HOST + ":" + port + WEBSOCKET_PATH);
        transport.addProperty("healthHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + HEALTH_PATH);
        transport.addProperty("stateHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + STATE_PATH);
        transport.addProperty("questsHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + QUESTS_PATH);
        transport.addProperty("recipesHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + RECIPES_PATH);
        transport.addProperty("introHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + INTRO_PATH);
        transport.addProperty("chatHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + CHAT_PATH);
        transport.addProperty("wakewordsHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + WAKEWORDS_PATH);
        transport.addProperty("screenshotHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + SCREENSHOT_PATH);
        transport.addProperty("triggersHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + TRIGGERS_PATH);
        transport.addProperty("helpHttp", "GET http://" + LocalNettyServer.HOST + ":" + port + HELP_PATH);
        body.add("transport", transport);

        body.addProperty("paused", BridgeJson.getBoolean(ping, "paused", true));
        body.addProperty(
                "pauseReason",
                BridgeJson.getString(ping, "pauseReason", PauseReason.INITIAL_SAFE_DEFAULT.name()));
        body.addProperty("inWorld", BridgeJson.getBoolean(data, "inWorld", false));
        body.addProperty("tick", BridgeJson.getLong(data, "tick", 0L));
        body.addProperty("activeAction", BridgeJson.getString(data, "activeAction", null));
        body.addProperty("wsClients", Integer.valueOf(sessions.size()));
        return body;
    }

    private void handleState(final ChannelHandlerContext ctx) {
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject response = executeRequest(buildRequest("http-state", MainThreadTaskQueue.CMD_GET_STATE));
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data != null) {
                    sendJson(ctx, HttpResponseStatus.OK, data);
                } else {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                }
            }
        });
    }

    /**
     * {@code GET /quests}: the BetterQuesting progress document produced by the read only {@code get_quests} command
     * (1.1.0). Answered through the dispatch thread so the Netty IO thread never waits for the client thread.
     *
     * @param ctx the channel context
     */
    private void handleQuests(final ChannelHandlerContext ctx) {
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject response = executeRequest(
                        buildRequest("http-quests", MainThreadTaskQueue.CMD_GET_QUESTS));
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data != null) {
                    sendJson(ctx, HttpResponseStatus.OK, data);
                } else {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                }
            }
        });
    }

    private void handleRecipes(final ChannelHandlerContext ctx, final QueryStringDecoder decoder) {
        final String query = firstQueryParam(decoder, "query");
        final String mode = firstQueryParam(decoder, "mode");
        final String handler = firstQueryParam(decoder, "handler");
        final String rawMax = firstQueryParam(decoder, "maxRecipes");
        final String rawMeta = firstQueryParam(decoder, "meta");
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject req = buildRequest("http-recipes", MainThreadTaskQueue.CMD_GET_RECIPES);
                JsonObject params = BridgeJson.object();
                if (query != null) {
                    params.addProperty("query", query);
                }
                if (mode != null && !mode.isEmpty()) {
                    params.addProperty("mode", mode);
                }
                if (handler != null && !handler.isEmpty()) {
                    params.addProperty("handler", handler);
                }
                if (rawMax != null && !rawMax.isEmpty()) {
                    try {
                        params.addProperty("maxRecipes", Integer.parseInt(rawMax));
                    } catch (NumberFormatException ignored) {
                        // ignore invalid integer
                    }
                }
                if (rawMeta != null && !rawMeta.isEmpty()) {
                    try {
                        params.addProperty("meta", Integer.parseInt(rawMeta));
                    } catch (NumberFormatException ignored) {
                        // ignore invalid integer
                    }
                }
                req.add("params", params);
                JsonObject response = executeRequest(req);
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data != null) {
                    sendJson(ctx, HttpResponseStatus.OK, data);
                } else {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                }
            }
        });
    }

    private void handleIntro(final ChannelHandlerContext ctx, final QueryStringDecoder decoder) {
        final String format = firstQueryParam(decoder, "format");
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject response = executeRequest(buildRequest("http-intro", MainThreadTaskQueue.CMD_GET_INTRO));
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data == null) {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                    return;
                }
                if ("text".equalsIgnoreCase(format) || "markdown".equalsIgnoreCase(format)
                        || "md".equalsIgnoreCase(format)) {
                    java.util.List<String> words = new java.util.ArrayList<String>();
                    if (data.has("wakewords") && data.get("wakewords").isJsonArray()) {
                        com.google.gson.JsonArray arr = data.getAsJsonArray("wakewords");
                        for (int i = 0; i < arr.size(); i++) {
                            if (arr.get(i).isJsonPrimitive()) {
                                words.add(arr.get(i).getAsString());
                            }
                        }
                    }
                    sendText(ctx, HttpResponseStatus.OK,
                            com.gtnh.aibridge.core.BridgeIntroDocument.buildIntroMarkdown(port, words),
                            "text/markdown; charset=UTF-8");
                    return;
                }
                sendJson(ctx, HttpResponseStatus.OK, data);
            }
        });
    }

    private void handleChat(final ChannelHandlerContext ctx, final QueryStringDecoder decoder) {
        final String rawSinceId = firstQueryParam(decoder, "sinceId");
        final String rawLimit = firstQueryParam(decoder, "limit");
        final boolean wakewordsOnly = "true".equalsIgnoreCase(firstQueryParam(decoder, "wakewordsOnly"));
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject req = buildRequest("http-chat", MainThreadTaskQueue.CMD_GET_CHAT);
                JsonObject params = BridgeJson.object();
                if (rawSinceId != null && !rawSinceId.isEmpty()) {
                    try {
                        params.addProperty("sinceId", Long.parseLong(rawSinceId));
                    } catch (NumberFormatException ignored) {
                        // ignore invalid integer
                    }
                }
                if (rawLimit != null && !rawLimit.isEmpty()) {
                    try {
                        params.addProperty("limit", Integer.parseInt(rawLimit));
                    } catch (NumberFormatException ignored) {
                        // ignore invalid integer
                    }
                }
                if (wakewordsOnly) {
                    params.addProperty("wakewordsOnly", true);
                }
                if (params.entrySet().size() > 0) {
                    req.add("params", params);
                }
                JsonObject response = executeRequest(req);
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data != null) {
                    sendJson(ctx, HttpResponseStatus.OK, data);
                } else {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                }
            }
        });
    }

    private void handleWakewords(final ChannelHandlerContext ctx) {
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject response = executeRequest(
                        buildRequest("http-wakewords", MainThreadTaskQueue.CMD_GET_WAKEWORDS));
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data != null) {
                    sendJson(ctx, HttpResponseStatus.OK, data);
                } else {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                }
            }
        });
    }

    private void handleScreenshot(final ChannelHandlerContext ctx, final QueryStringDecoder decoder) {
        final String outputPath = firstQueryParam(decoder, "outputPath");
        final String rawMaxDim = firstQueryParam(decoder, "maxDimension");
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject req = buildRequest("http-screenshot", MainThreadTaskQueue.CMD_ACTION);
                req.addProperty("action", MainThreadTaskQueue.ACTION_SCREENSHOT);
                JsonObject params = BridgeJson.object();
                if (outputPath != null && !outputPath.isEmpty()) {
                    params.addProperty("outputPath", outputPath);
                }
                if (rawMaxDim != null && !rawMaxDim.isEmpty()) {
                    try {
                        params.addProperty("maxDimension", Integer.parseInt(rawMaxDim));
                    } catch (NumberFormatException ignored) {
                        // let ScreenshotAction validate/default
                    }
                }
                if (params.entrySet().size() > 0) {
                    req.add("params", params);
                }
                JsonObject response = executeRequest(req);
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data != null) {
                    sendJson(ctx, HttpResponseStatus.OK, data);
                } else {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                }
            }
        });
    }

    private void handleTriggers(final ChannelHandlerContext ctx, final QueryStringDecoder decoder) {
        final boolean ack = "true".equalsIgnoreCase(firstQueryParam(decoder, "ack"));
        runOnDispatchThread(new Runnable() {

            @Override
            public void run() {
                JsonObject req = buildRequest("http-triggers", MainThreadTaskQueue.CMD_GET_TRIGGERS);
                if (ack) {
                    JsonObject params = BridgeJson.object();
                    params.addProperty("ack", true);
                    req.add("params", params);
                }
                JsonObject response = executeRequest(req);
                JsonObject data = BridgeJson.getObject(response, "data");
                if (data != null) {
                    sendJson(ctx, HttpResponseStatus.OK, data);
                } else {
                    sendJson(ctx, HttpResponseStatus.SERVICE_UNAVAILABLE, response);
                }
            }
        });
    }

    private void handleHelp(ChannelHandlerContext ctx) {
        JsonObject body = BridgeJson.object();
        body.addProperty("mod", GtnhAiBridgeMod.MODID);
        body.addProperty("version", GtnhAiBridgeMod.VERSION);
        body.addProperty("note", "Pure client-side loopback bridge. Press F8 in-game to emergency pause/resume.");
        com.google.gson.JsonArray actions = BridgeJson.array();
        for (String name : com.gtnh.aibridge.action.ActionRegistry.IMPLEMENTED_ACTIONS) {
            actions.add(BridgeJson.primitive(name));
        }
        actions.add(BridgeJson.primitive(MainThreadTaskQueue.ACTION_STOP_ALL));
        body.add("actions", actions);
        com.google.gson.JsonArray commands = BridgeJson.array();
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_PING));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_GET_STATE));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_GET_QUESTS));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_GET_RECIPES));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_GET_INTRO));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_GET_CHAT));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_GET_WAKEWORDS));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_MANAGE_WAKEWORDS));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_GET_TRIGGERS));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_ACK_TRIGGERS));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_SET_PAUSED));
        commands.add(BridgeJson.primitive(MainThreadTaskQueue.CMD_ACTION));
        body.add("commands", commands);
        com.google.gson.JsonArray inGame = BridgeJson.array();
        inGame.add(BridgeJson.primitive("/gtnhai intro"));
        inGame.add(BridgeJson.primitive("/gtnhai wakeword <add|remove|list> [word]"));
        inGame.add(BridgeJson.primitive("/gtnhai status | pause | resume | help | clear | <task>"));
        inGame.add(BridgeJson.primitive("/ai ... (alias of /gtnhai)"));
        body.add("inGameCommands", inGame);
        sendJson(ctx, HttpResponseStatus.OK, body);
    }

    private static String firstQueryParam(QueryStringDecoder decoder, String key) {
        if (decoder == null || decoder.parameters() == null) {
            return null;
        }
        java.util.List<String> values = decoder.parameters().get(key);
        return (values == null || values.isEmpty()) ? null : values.get(0);
    }

    private void handleIndex(ChannelHandlerContext ctx) {
        JsonObject body = BridgeJson.object();
        body.addProperty("mod", GtnhAiBridgeMod.MODID);
        body.addProperty("version", GtnhAiBridgeMod.VERSION);
        body.addProperty("description", "GTNH AI Bridge - loopback only control surface");
        body.addProperty("websocket", "ws://" + LocalNettyServer.HOST + ":" + port + WEBSOCKET_PATH);
        body.addProperty("intro", "GET http://" + LocalNettyServer.HOST + ":" + port + INTRO_PATH);
        body.addProperty("health", "GET http://" + LocalNettyServer.HOST + ":" + port + HEALTH_PATH);
        body.addProperty("state", "GET http://" + LocalNettyServer.HOST + ":" + port + STATE_PATH);
        body.addProperty("chat", "GET http://" + LocalNettyServer.HOST + ":" + port + CHAT_PATH);
        body.addProperty("wakewords", "GET http://" + LocalNettyServer.HOST + ":" + port + WAKEWORDS_PATH);
        body.addProperty("quests", "GET http://" + LocalNettyServer.HOST + ":" + port + QUESTS_PATH);
        body.addProperty("recipes", "GET http://" + LocalNettyServer.HOST + ":" + port + RECIPES_PATH);
        body.addProperty("screenshot", "GET http://" + LocalNettyServer.HOST + ":" + port + SCREENSHOT_PATH);
        body.addProperty("triggers", "GET http://" + LocalNettyServer.HOST + ":" + port + TRIGGERS_PATH);
        body.addProperty("help", "GET http://" + LocalNettyServer.HOST + ":" + port + HELP_PATH);
        sendJson(ctx, HttpResponseStatus.OK, body);
    }

    /**
     * Runs a potentially blocking task on the dispatch thread so the Netty IO thread never waits for the Minecraft
     * client thread.
     *
     * @param runnable task to run
     */
    private void runOnDispatchThread(Runnable runnable) {
        try {
            dispatchExecutor.execute(runnable);
        } catch (RuntimeException runtimeException) {
            LOGGER.warn("[GTNH-AI] dispatch executor rejected a task: {}", runtimeException.toString());
        }
    }

    private void sendJson(ChannelHandlerContext ctx, HttpResponseStatus status, JsonObject body) {
        sendText(ctx, status, gson.toJson(body), "application/json; charset=UTF-8");
    }

    private void sendText(ChannelHandlerContext ctx, HttpResponseStatus status, String bodyText, String contentType) {
        ByteBuf content = Unpooled.copiedBuffer(bodyText == null ? "" : bodyText, CharsetUtil.UTF_8);
        FullHttpResponse response = new DefaultFullHttpResponse(HttpVersion.HTTP_1_1, status, content);
        response.headers().set(HttpHeaders.Names.CONTENT_TYPE, contentType);
        response.headers().set(HttpHeaders.Names.CONTENT_LENGTH, Integer.valueOf(content.readableBytes()));
        response.headers().set(HttpHeaders.Names.CONNECTION, HttpHeaders.Values.CLOSE);
        response.headers().set(HttpHeaders.Names.CACHE_CONTROL, "no-store, no-cache, must-revalidate");
        ChannelFuture future = ctx.writeAndFlush(response);
        future.addListener(ChannelFutureListener.CLOSE);
    }

    private static JsonObject errorBody(String message) {
        JsonObject body = BridgeJson.object();
        body.addProperty("error", message);
        return body;
    }

    // ------------------------------------------------------------------
    // WebSocket frames
    // ------------------------------------------------------------------

    private void handleWebSocketFrame(ChannelHandlerContext ctx, WebSocketFrame frame) {
        if (frame instanceof CloseWebSocketFrame) {
            WebSocketServerHandshaker handshaker = ctx.channel().attr(HANDSHAKER).get();
            sessions.remove(ctx.channel());
            if (handshaker != null) {
                handshaker.close(ctx.channel(), (CloseWebSocketFrame) frame.retain());
            } else {
                ctx.close();
            }
            return;
        }
        if (frame instanceof PingWebSocketFrame) {
            ctx.channel().writeAndFlush(new PongWebSocketFrame(frame.content().retain()));
            return;
        }
        if (frame instanceof PongWebSocketFrame) {
            return;
        }
        if (frame instanceof TextWebSocketFrame) {
            dispatchTextFrame(ctx.channel(), ((TextWebSocketFrame) frame).text());
            return;
        }
        if (frame instanceof BinaryWebSocketFrame) {
            writeText(
                    ctx.channel(),
                    gson.toJson(
                            BridgeJson.errorResponse(
                                    "",
                                    true,
                                    PauseReason.INITIAL_SAFE_DEFAULT,
                                    MainThreadTaskQueue.ERROR_INVALID_REQUEST,
                                    "binary frames are not supported")));
            return;
        }
        if (frame instanceof ContinuationWebSocketFrame) {
            writeText(
                    ctx.channel(),
                    gson.toJson(
                            BridgeJson.errorResponse(
                                    "",
                                    true,
                                    PauseReason.INITIAL_SAFE_DEFAULT,
                                    MainThreadTaskQueue.ERROR_INVALID_REQUEST,
                                    "fragmented frames are not supported")));
        }
    }

    private void dispatchTextFrame(final Channel channel, final String text) {
        dispatchExecutor.execute(new Runnable() {

            @Override
            public void run() {
                JsonObject request;
                try {
                    request = BridgeJson.parseObject(text);
                } catch (Throwable throwable) {
                    writeText(
                            channel,
                            gson.toJson(
                                    BridgeJson.errorResponse(
                                            "",
                                            true,
                                            PauseReason.INITIAL_SAFE_DEFAULT,
                                            MainThreadTaskQueue.ERROR_INVALID_REQUEST,
                                            "invalid JSON: " + throwable.getMessage())));
                    return;
                }
                writeText(channel, gson.toJson(executeRequest(request)));
            }
        });
    }

    private void sendBridgeHello(final Channel channel) {
        dispatchExecutor.execute(new Runnable() {

            @Override
            public void run() {
                JsonObject ping = executeRequest(buildRequest("hello", MainThreadTaskQueue.CMD_PING));
                JsonObject data = BridgeJson.getObject(ping, "data");
                PauseReason reason = PauseReason.fromName(
                        BridgeJson.getString(ping, "pauseReason", PauseReason.INITIAL_SAFE_DEFAULT.name()));
                JsonObject event = BridgeJson.event(
                        BridgeJson.EVENT_BRIDGE_HELLO,
                        BridgeJson.getBoolean(ping, "paused", true),
                        reason == null ? PauseReason.INITIAL_SAFE_DEFAULT : reason,
                        "loopback bridge session established",
                        BridgeJson.getLong(data, "tick", 0L));
                writeText(channel, gson.toJson(event));
            }
        });
    }

    // ------------------------------------------------------------------
    // Requests / events
    // ------------------------------------------------------------------

    /**
     * Builds a protocol request document.
     *
     * @param reqId request identifier
     * @param cmd command name
     * @return the request document
     */
    public static JsonObject buildRequest(String reqId, String cmd) {
        JsonObject request = BridgeJson.object();
        request.addProperty("type", BridgeJson.TYPE_REQUEST);
        request.addProperty("reqId", reqId);
        request.addProperty("cmd", cmd);
        return request;
    }

    private JsonObject executeRequest(JsonObject request) {
        try {
            JsonObject response = requestHandler.execute(request);
            if (response == null) {
                return BridgeJson.errorResponse(
                        BridgeJson.getString(request, "reqId", ""),
                        true,
                        PauseReason.INITIAL_SAFE_DEFAULT,
                        MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                        "bridge produced an empty response");
            }
            return response;
        } catch (Throwable throwable) {
            LOGGER.warn("[GTNH-AI] bridge request failed: {}", throwable.toString());
            return BridgeJson.errorResponse(
                    BridgeJson.getString(request, "reqId", ""),
                    true,
                    PauseReason.INITIAL_SAFE_DEFAULT,
                    MainThreadTaskQueue.ERROR_EXECUTION_ERROR,
                    "bridge failure: " + throwable);
        }
    }

    @Override
    public void broadcastEvent(JsonObject event) {
        if (event == null || sessions.isEmpty()) {
            return;
        }
        String text = gson.toJson(event);
        for (Channel channel : sessions) {
            if (channel.isActive()) {
                channel.writeAndFlush(new TextWebSocketFrame(text));
            } else {
                sessions.remove(channel);
            }
        }
    }

    @Override
    public int getSessionCount() {
        return sessions.size();
    }

    /**
     * Updates the port reported by {@code GET /health} and the WebSocket location. Needed because the socket is bound
     * <em>after</em> this handler is created (an ephemeral port is only known once {@code bind()} returned).
     *
     * @param port the actually bound port
     */
    public void setPort(int port) {
        this.port = port;
    }

    /**
     * @return the port reported by the self describing payloads
     */
    public int getPort() {
        return port;
    }

    /**
     * Closes every WebSocket session and stops the dispatch thread.
     */
    public void shutdown() {
        for (Channel channel : sessions) {
            try {
                channel.close();
            } catch (Throwable ignored) {
                // best effort
            }
        }
        sessions.clear();
        dispatchExecutor.shutdownNow();
        try {
            dispatchExecutor.awaitTermination(500L, TimeUnit.MILLISECONDS);
        } catch (InterruptedException interruptedException) {
            Thread.currentThread().interrupt();
        }
    }

    /**
     * @param channel channel to write to
     * @param text already serialised JSON text frame
     */
    public void writeText(Channel channel, String text) {
        if (channel == null || !channel.isActive()) {
            return;
        }
        channel.writeAndFlush(new TextWebSocketFrame(text));
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------

    /**
     * Defense in depth: only connections originating from the loopback interface are served, even though the listener
     * already binds to {@code 127.0.0.1}.
     *
     * @param channel the accepted channel
     * @return {@code true} when the remote address is a loopback address
     */
    public static boolean isLoopbackConnection(Channel channel) {
        if (channel == null) {
            return false;
        }
        SocketAddress remote = channel.remoteAddress();
        if (!(remote instanceof InetSocketAddress)) {
            return false;
        }
        InetAddress address = ((InetSocketAddress) remote).getAddress();
        return address != null && address.isLoopbackAddress();
    }

    private static boolean isWebSocketUpgrade(HttpRequest request) {
        String upgrade = request.headers().get(HttpHeaders.Names.UPGRADE);
        if (upgrade == null || !"websocket".equalsIgnoreCase(upgrade.trim())) {
            return false;
        }
        String connection = request.headers().get(HttpHeaders.Names.CONNECTION);
        if (connection == null) {
            return false;
        }
        for (String value : connection.split(",")) {
            if ("upgrade".equalsIgnoreCase(value.trim())) {
                return true;
            }
        }
        return false;
    }

    private String getWebSocketLocation(HttpRequest request) {
        String host = request.headers().get(HttpHeaders.Names.HOST);
        if (host == null || host.isEmpty()) {
            host = LocalNettyServer.HOST + ":" + port;
        }
        return "ws://" + host + WEBSOCKET_PATH;
    }
}
