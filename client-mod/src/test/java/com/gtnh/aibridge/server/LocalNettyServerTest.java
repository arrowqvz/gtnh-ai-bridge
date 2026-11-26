package com.gtnh.aibridge.server;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.nio.charset.Charset;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

import org.junit.After;
import org.junit.Assume;
import org.junit.Before;
import org.junit.Test;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.BridgeJson;
import com.gtnh.aibridge.core.MainThreadTaskQueue;
import com.gtnh.aibridge.core.PauseReason;

/**
 * Verifies the loopback-only HTTP + WebSocket bridge end to end: 127.0.0.1 binding, {@code GET /health},
 * {@code GET /state}, a full WebSocket request/response round trip, the {@code AI_PAUSED} interception of
 * {@code action} requests and the broadcast of pause events.
 */
public class LocalNettyServerTest {

    private static final Charset UTF_8 = Charset.forName("UTF-8");
    private static final int SOCKET_TIMEOUT = 5000;

    private FakeBridgeHandler handler;
    private LocalNettyServer server;

    @Before
    public void setUp() throws Exception {
        handler = new FakeBridgeHandler();
        server = new LocalNettyServer(handler, 0);
        server.start();
        assertTrue("server should be running", server.isRunning());
        assertTrue("server should have bound an ephemeral port", server.getPort() > 0);
    }

    @After
    public void tearDown() {
        if (server != null) {
            server.stop();
        }
        assertNotNull(handler);
    }

    // ------------------------------------------------------------------
    // Binding
    // ------------------------------------------------------------------

    @Test
    public void bindsToLoopbackAndServesLoopbackConnections() throws Exception {
        InetAddress loopback = InetAddress.getByName(LocalNettyServer.HOST);
        assertTrue(loopback.isLoopbackAddress());
        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress(loopback, server.getPort()), SOCKET_TIMEOUT);
            assertTrue(socket.isConnected());
        } finally {
            socket.close();
        }
    }

    @Test
    public void doesNotListenOnANonLoopbackInterface() throws Exception {
        InetAddress external = findNonLoopbackAddress();
        Assume.assumeNotNull(external);
        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress(external, server.getPort()), 1500);
            fail("the bridge must not accept connections on " + external.getHostAddress());
        } catch (ConnectException expected) {
            // expected: the listener is bound to 127.0.0.1 only
        } catch (SocketTimeoutException expected) {
            // also acceptable: the packet was silently dropped by the OS
        } finally {
            socket.close();
        }
    }

    @Test
    public void resolvesPortFromSystemPropertyWithDefaultFallback() {
        String previous = System.getProperty(LocalNettyServer.PORT_PROPERTY);
        try {
            System.clearProperty(LocalNettyServer.PORT_PROPERTY);
            assertEquals(LocalNettyServer.DEFAULT_PORT, LocalNettyServer.resolvePort());

            System.setProperty(LocalNettyServer.PORT_PROPERTY, "18081");
            assertEquals(18081, LocalNettyServer.resolvePort());

            System.setProperty(LocalNettyServer.PORT_PROPERTY, "not-a-port");
            assertEquals(LocalNettyServer.DEFAULT_PORT, LocalNettyServer.resolvePort());

            System.setProperty(LocalNettyServer.PORT_PROPERTY, "70000");
            assertEquals(LocalNettyServer.DEFAULT_PORT, LocalNettyServer.resolvePort());

            System.setProperty(LocalNettyServer.PORT_PROPERTY, "0");
            assertEquals(0, LocalNettyServer.resolvePort());
        } finally {
            if (previous == null) {
                System.clearProperty(LocalNettyServer.PORT_PROPERTY);
            } else {
                System.setProperty(LocalNettyServer.PORT_PROPERTY, previous);
            }
        }
    }

    // ------------------------------------------------------------------
    // HTTP
    // ------------------------------------------------------------------

    @Test
    public void healthEndpointReportsStatusAndTransport() throws Exception {
        HttpResponse response = httpGet(WsProtocolHandler.HEALTH_PATH);
        assertEquals(200, response.status);
        JsonObject body = BridgeJson.parseObject(response.body);
        assertEquals("ok", BridgeJson.getString(body, "status", null));
        assertEquals("gtnhaibridge", BridgeJson.getString(body, "mod", null));
        assertTrue(BridgeJson.getBoolean(body, "paused", false));
        assertEquals(PauseReason.INITIAL_SAFE_DEFAULT.name(), BridgeJson.getString(body, "pauseReason", null));
        assertEquals(0, BridgeJson.getInt(body, "wsClients", -1));
        JsonObject transport = BridgeJson.getObject(body, "transport");
        assertNotNull(transport);
        assertEquals(LocalNettyServer.HOST, BridgeJson.getString(transport, "bindAddress", null));
        assertEquals(server.getPort(), BridgeJson.getInt(transport, "port", -1));
        assertEquals(
                "ws://" + LocalNettyServer.HOST + ":" + server.getPort() + WsProtocolHandler.WEBSOCKET_PATH,
                BridgeJson.getString(transport, "websocket", null));
        assertNotNull(handler.lastPing());
    }

    @Test
    public void stateEndpointReturnsSnapshot() throws Exception {
        HttpResponse response = httpGet(WsProtocolHandler.STATE_PATH);
        assertEquals(200, response.status);
        JsonObject body = BridgeJson.parseObject(response.body);
        assertTrue(BridgeJson.getBoolean(body, "inWorld", false));
        assertEquals(42L, BridgeJson.getLong(body, "tick", -1L));
        assertEquals(PauseReason.INITIAL_SAFE_DEFAULT.name(), BridgeJson.getString(body, "pauseReason", null));
        JsonObject player = BridgeJson.getObject(body, "player");
        assertNotNull(player);
        assertEquals(20.0D, BridgeJson.getDouble(player, "health", -1.0D), 0.0001D);
    }

    @Test
    public void unknownHttpEndpointReturns404() throws Exception {
        HttpResponse response = httpGet("/nope");
        assertEquals(404, response.status);
        assertNotNull(BridgeJson.getString(BridgeJson.parseObject(response.body), "error", null));
    }

    @Test
    public void webSocketPathRequiresUpgradeHeader() throws Exception {
        HttpResponse response = httpGet(WsProtocolHandler.WEBSOCKET_PATH);
        assertEquals(400, response.status);
    }

    // ------------------------------------------------------------------
    // WebSocket
    // ------------------------------------------------------------------

    @Test
    public void webSocketHandshakeSendsBridgeHello() throws Exception {
        TestWebSocketClient client = TestWebSocketClient.connect(
                LocalNettyServer.HOST,
                server.getPort(),
                WsProtocolHandler.WEBSOCKET_PATH);
        try {
            JsonObject hello = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertEquals(BridgeJson.TYPE_EVENT, BridgeJson.getString(hello, "type", null));
            assertEquals(BridgeJson.EVENT_BRIDGE_HELLO, BridgeJson.getString(hello, "event", null));
            assertEquals(PauseReason.INITIAL_SAFE_DEFAULT.name(), BridgeJson.getString(hello, "pauseReason", null));
            assertEquals(42L, BridgeJson.getLong(hello, "tick", -1L));
        } finally {
            client.close();
        }
    }

    @Test
    public void webSocketPingRoundTrip() throws Exception {
        TestWebSocketClient client = TestWebSocketClient.connect(
                LocalNettyServer.HOST,
                server.getPort(),
                WsProtocolHandler.WEBSOCKET_PATH);
        try {
            client.readText(SOCKET_TIMEOUT); // BRIDGE_HELLO
            client.sendText(
                    "{\"type\":\"request\",\"reqId\":\"req-1\",\"cmd\":\"ping\"}");
            JsonObject response = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertEquals(BridgeJson.TYPE_RESPONSE, BridgeJson.getString(response, "type", null));
            assertEquals("req-1", BridgeJson.getString(response, "reqId", null));
            assertTrue(BridgeJson.getBoolean(response, "ok", false));
            assertTrue(BridgeJson.getBoolean(response, "paused", false));
            JsonObject data = BridgeJson.getObject(response, "data");
            assertNotNull(data);
            assertTrue(BridgeJson.getBoolean(data, "inWorld", false));
            assertEquals(2, handler.requestCount());
        } finally {
            client.close();
        }
    }

    @Test
    public void webSocketGetStateRoundTrip() throws Exception {
        TestWebSocketClient client = TestWebSocketClient.connect(
                LocalNettyServer.HOST,
                server.getPort(),
                WsProtocolHandler.WEBSOCKET_PATH);
        try {
            client.readText(SOCKET_TIMEOUT); // BRIDGE_HELLO
            client.sendText("{\"type\":\"request\",\"reqId\":\"state-1\",\"cmd\":\"get_state\"}");
            JsonObject response = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertEquals("state-1", BridgeJson.getString(response, "reqId", null));
            assertTrue(BridgeJson.getBoolean(response, "ok", false));
            JsonObject data = BridgeJson.getObject(response, "data");
            assertNotNull(data);
            assertNotNull(data.get("nearbyBlocks"));
            assertTrue(data.get("nearbyBlocks").isJsonArray());
        } finally {
            client.close();
        }
    }

    @Test
    public void webSocketActionIsRejectedWithAiPaused() throws Exception {
        TestWebSocketClient client = TestWebSocketClient.connect(
                LocalNettyServer.HOST,
                server.getPort(),
                WsProtocolHandler.WEBSOCKET_PATH);
        try {
            client.readText(SOCKET_TIMEOUT); // BRIDGE_HELLO
            client.sendText(
                    "{\"type\":\"request\",\"reqId\":\"act-1\",\"cmd\":\"action\",\"action\":\"mine_block\","
                            + "\"params\":{}}");
            JsonObject response = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertEquals("act-1", BridgeJson.getString(response, "reqId", null));
            assertFalse(BridgeJson.getBoolean(response, "ok", true));
            JsonObject error = BridgeJson.getObject(response, "error");
            assertNotNull(error);
            assertEquals(MainThreadTaskQueue.ERROR_AI_PAUSED, BridgeJson.getString(error, "code", null));
        } finally {
            client.close();
        }
    }

    @Test
    public void pauseEventsAreBroadcastToConnectedClients() throws Exception {
        TestWebSocketClient client = TestWebSocketClient.connect(
                LocalNettyServer.HOST,
                server.getPort(),
                WsProtocolHandler.WEBSOCKET_PATH);
        try {
            client.readText(SOCKET_TIMEOUT); // BRIDGE_HELLO
            assertEquals(1, server.getSessionCount());

            server.getEventSink().broadcastEvent(
                    BridgeJson.event(
                            BridgeJson.EVENT_SAFETY_AUTO_PAUSED,
                            true,
                            PauseReason.PLAYER_DIED,
                            "Player died",
                            43L));

            JsonObject event = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertEquals(BridgeJson.TYPE_EVENT, BridgeJson.getString(event, "type", null));
            assertEquals(BridgeJson.EVENT_SAFETY_AUTO_PAUSED, BridgeJson.getString(event, "event", null));
            assertTrue(BridgeJson.getBoolean(event, "paused", false));
            assertEquals(PauseReason.PLAYER_DIED.name(), BridgeJson.getString(event, "pauseReason", null));
            assertEquals("Player died", BridgeJson.getString(event, "detail", null));
            assertEquals(43L, BridgeJson.getLong(event, "tick", -1L));

            server.getEventSink().broadcastEvent(
                    BridgeJson.event(
                            BridgeJson.EVENT_MANUAL_OVERRIDE_CHANGED,
                            false,
                            PauseReason.NONE,
                            "Manual F8 resume",
                            44L));
            JsonObject resume = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertEquals(BridgeJson.EVENT_MANUAL_OVERRIDE_CHANGED, BridgeJson.getString(resume, "event", null));
            assertFalse(BridgeJson.getBoolean(resume, "paused", true));
            assertEquals(PauseReason.NONE.name(), BridgeJson.getString(resume, "pauseReason", null));
        } finally {
            client.close();
        }
    }

    @Test
    public void malformedJsonIsRejectedWithoutClosingTheSession() throws Exception {
        TestWebSocketClient client = TestWebSocketClient.connect(
                LocalNettyServer.HOST,
                server.getPort(),
                WsProtocolHandler.WEBSOCKET_PATH);
        try {
            client.readText(SOCKET_TIMEOUT); // BRIDGE_HELLO
            client.sendText("this-is-not-json");
            JsonObject response = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertFalse(BridgeJson.getBoolean(response, "ok", true));
            JsonObject error = BridgeJson.getObject(response, "error");
            assertEquals(MainThreadTaskQueue.ERROR_INVALID_REQUEST, BridgeJson.getString(error, "code", null));

            client.sendText("{\"type\":\"request\",\"reqId\":\"after\",\"cmd\":\"ping\"}");
            JsonObject ping = BridgeJson.parseObject(client.readText(SOCKET_TIMEOUT));
            assertEquals("after", BridgeJson.getString(ping, "reqId", null));
        } finally {
            client.close();
        }
    }

    @Test
    public void closeFrameEndsTheSession() throws Exception {
        TestWebSocketClient client = TestWebSocketClient.connect(
                LocalNettyServer.HOST,
                server.getPort(),
                WsProtocolHandler.WEBSOCKET_PATH);
        client.readText(SOCKET_TIMEOUT); // BRIDGE_HELLO
        assertEquals(1, server.getSessionCount());
        client.close();
        long deadline = System.currentTimeMillis() + 5000L;
        while (server.getSessionCount() > 0 && System.currentTimeMillis() < deadline) {
            Thread.sleep(25L);
        }
        assertEquals(0, server.getSessionCount());
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private HttpResponse httpGet(String path) throws IOException {
        URL url = new URL("http://" + LocalNettyServer.HOST + ":" + server.getPort() + path);
        HttpURLConnection connection = (HttpURLConnection) url.openConnection();
        connection.setRequestMethod("GET");
        connection.setConnectTimeout(SOCKET_TIMEOUT);
        connection.setReadTimeout(SOCKET_TIMEOUT);
        int status = connection.getResponseCode();
        InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        if (stream != null) {
            byte[] chunk = new byte[4096];
            int read;
            while ((read = stream.read(chunk)) > 0) {
                buffer.write(chunk, 0, read);
            }
            stream.close();
        }
        connection.disconnect();
        return new HttpResponse(status, new String(buffer.toByteArray(), UTF_8));
    }

    private static InetAddress findNonLoopbackAddress() throws Exception {
        for (NetworkInterface networkInterface : Collections.list(NetworkInterface.getNetworkInterfaces())) {
            if (!networkInterface.isUp() || networkInterface.isLoopback()) {
                continue;
            }
            for (InetAddress address : Collections.list(networkInterface.getInetAddresses())) {
                if (address.isLoopbackAddress() || address.isLinkLocalAddress() || address.isAnyLocalAddress()) {
                    continue;
                }
                return address;
            }
        }
        return null;
    }

    private static final class HttpResponse {

        private final int status;
        private final String body;

        private HttpResponse(int status, String body) {
            this.status = status;
            this.body = body;
        }
    }

    /**
     * Fake {@link BridgeRequestHandler} that answers like the real {@link AiRequestRouter} would after the
     * {@code MainThreadTaskQueue} has run: it is paused, in world, on tick 42 and rejects actions.
     */
    private static final class FakeBridgeHandler implements BridgeRequestHandler {

        private final List<JsonObject> requests = new CopyOnWriteArrayList<JsonObject>();

        @Override
        public JsonObject execute(JsonObject request) {
            requests.add(request);
            String reqId = BridgeJson.getString(request, "reqId", "");
            String command = BridgeJson.getString(request, "cmd", "");
            JsonObject response = BridgeJson.response(reqId, true, true, PauseReason.INITIAL_SAFE_DEFAULT);

            if (MainThreadTaskQueue.CMD_PING.equals(command)) {
                JsonObject data = BridgeJson.object();
                data.addProperty("tick", 42L);
                data.addProperty("inWorld", true);
                data.addProperty("paused", true);
                data.addProperty("pauseReason", PauseReason.INITIAL_SAFE_DEFAULT.name());
                data.addProperty("activeAction", (String) null);
                response.add("data", data);
            } else if (MainThreadTaskQueue.CMD_GET_STATE.equals(command)) {
                JsonObject data = BridgeJson.object();
                data.addProperty("inWorld", true);
                data.addProperty("tick", 42L);
                data.addProperty("paused", true);
                data.addProperty("pauseReason", PauseReason.INITIAL_SAFE_DEFAULT.name());
                JsonObject player = BridgeJson.object();
                player.addProperty("health", 20.0D);
                data.add("player", player);
                data.add("nearbyBlocks", new com.google.gson.JsonArray());
                response.add("data", data);
            } else if (MainThreadTaskQueue.CMD_ACTION.equals(command)) {
                response = BridgeJson.errorResponse(
                        reqId,
                        true,
                        PauseReason.INITIAL_SAFE_DEFAULT,
                        MainThreadTaskQueue.ERROR_AI_PAUSED,
                        "bridge is paused");
            }
            return response;
        }

        int requestCount() {
            return requests.size();
        }

        JsonObject lastPing() {
            for (JsonObject request : new ArrayList<JsonObject>(requests)) {
                if (MainThreadTaskQueue.CMD_PING.equals(BridgeJson.getString(request, "cmd", ""))) {
                    return request;
                }
            }
            return null;
        }
    }
}
