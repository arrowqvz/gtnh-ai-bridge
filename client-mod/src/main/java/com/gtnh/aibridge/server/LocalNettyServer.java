package com.gtnh.aibridge.server;

import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.SocketAddress;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;

import com.gtnh.aibridge.core.BridgeEventSink;

import io.netty.bootstrap.ServerBootstrap;
import io.netty.channel.Channel;
import io.netty.channel.ChannelInitializer;
import io.netty.channel.ChannelOption;
import io.netty.channel.EventLoopGroup;
import io.netty.channel.nio.NioEventLoopGroup;
import io.netty.channel.socket.SocketChannel;
import io.netty.channel.socket.nio.NioServerSocketChannel;
import io.netty.handler.codec.http.HttpObjectAggregator;
import io.netty.handler.codec.http.HttpServerCodec;
import io.netty.handler.codec.http.websocketx.WebSocketFrameAggregator;

/**
 * Loopback Netty server that exposes the AI control surface on a single port.
 *
 * <p>
 * Per {@code protocol/ARCHITECTURE_CONTRACT.md} §1.3 the listener is bound <strong>strictly</strong> to
 * {@code new InetSocketAddress(InetAddress.getByName("127.0.0.1"), port)}. The default port is
 * {@value #DEFAULT_PORT}; it can be overridden through the {@value #PORT_PROPERTY} system property (used by the tests
 * to avoid collisions). Exactly one port serves plain HTTP ({@code /health}, {@code /state}) and the WebSocket upgrade
 * ({@code /ws}); see {@link WsProtocolHandler}.
 * </p>
 *
 * <p>
 * Netty 4.0.10.Final (the version bundled with Minecraft 1.7.10) is used on purpose; there is no extra dependency.
 * </p>
 */
public final class LocalNettyServer {

    private static final Logger LOGGER = LogManager.getLogger("gtnhaibridge");

    /** Loopback bind address, never {@code 0.0.0.0}. */
    public static final String HOST = "127.0.0.1";
    /** Default bridge port defined by {@code protocol/schema.json}. */
    public static final int DEFAULT_PORT = 17710;
    /** System property that overrides the port (used by the unit tests). */
    public static final String PORT_PROPERTY = "gtnhaibridge.port";
    /** Maximum size of an aggregated HTTP request (the bridge only receives tiny JSON documents). */
    public static final int MAX_HTTP_CONTENT_LENGTH = 64 * 1024;
    /** Maximum size of a single (aggregated) WebSocket frame. */
    public static final int MAX_WEBSOCKET_FRAME_SIZE = 1024 * 1024;

    private final BridgeRequestHandler requestHandler;
    private final int configuredPort;
    private final Object lifecycleLock = new Object();

    private WsProtocolHandler protocolHandler;
    private EventLoopGroup bossGroup;
    private EventLoopGroup workerGroup;
    private Channel serverChannel;

    /**
     * Creates a server on the port resolved by {@link #resolvePort()}.
     *
     * @param requestHandler handler for every bridge request
     */
    public LocalNettyServer(BridgeRequestHandler requestHandler) {
        this(requestHandler, resolvePort());
    }

    /**
     * @param requestHandler handler for every bridge request
     * @param port TCP port, {@code 0} binds an ephemeral port (handy for tests)
     */
    public LocalNettyServer(BridgeRequestHandler requestHandler, int port) {
        if (requestHandler == null) {
            throw new IllegalArgumentException("requestHandler must not be null");
        }
        if (port < 0 || port > 65535) {
            throw new IllegalArgumentException("port out of range: " + port);
        }
        this.requestHandler = requestHandler;
        this.configuredPort = port;
    }

    /**
     * Resolves the port from the {@value #PORT_PROPERTY} system property with a fallback to {@value #DEFAULT_PORT}.
     *
     * @return the port to bind
     */
    public static int resolvePort() {
        String raw = System.getProperty(PORT_PROPERTY);
        if (raw == null || raw.trim().isEmpty()) {
            return DEFAULT_PORT;
        }
        try {
            int port = Integer.parseInt(raw.trim());
            if (port >= 0 && port <= 65535) {
                return port;
            }
            LOGGER.warn("[GTNH-AI] {}={} is out of range, using default port {}", PORT_PROPERTY, raw,
                    Integer.valueOf(DEFAULT_PORT));
        } catch (NumberFormatException numberFormatException) {
            LOGGER.warn("[GTNH-AI] {}={} is not a number, using default port {}", PORT_PROPERTY, raw,
                    Integer.valueOf(DEFAULT_PORT));
        }
        return DEFAULT_PORT;
    }

    /**
     * Binds the loopback listener. Calling this twice is a no-op.
     *
     * @throws Exception when the port cannot be bound
     */
    public void start() throws Exception {
        synchronized (lifecycleLock) {
            if (isRunning()) {
                return;
            }
            final WsProtocolHandler handler = new WsProtocolHandler(requestHandler, configuredPort);
            EventLoopGroup boss = new NioEventLoopGroup(1, namedThreadFactory("gtnhaibridge-netty-boss"));
            EventLoopGroup worker = new NioEventLoopGroup(1, namedThreadFactory("gtnhaibridge-netty-worker"));
            try {
                ServerBootstrap bootstrap = new ServerBootstrap();
                bootstrap.group(boss, worker)
                        .channel(NioServerSocketChannel.class)
                        .option(ChannelOption.SO_REUSEADDR, Boolean.TRUE)
                        .option(ChannelOption.SO_BACKLOG, Integer.valueOf(16))
                        .childOption(ChannelOption.TCP_NODELAY, Boolean.TRUE)
                        .childHandler(new ChannelInitializer<SocketChannel>() {

                            @Override
                            protected void initChannel(SocketChannel channel) {
                                channel.pipeline().addLast(new HttpServerCodec());
                                channel.pipeline().addLast(new HttpObjectAggregator(MAX_HTTP_CONTENT_LENGTH));
                                channel.pipeline().addLast(new WebSocketFrameAggregator(MAX_WEBSOCKET_FRAME_SIZE));
                                channel.pipeline().addLast(handler);
                            }
                        });

                SocketAddress address = new InetSocketAddress(InetAddress.getByName(HOST), configuredPort);
                serverChannel = bootstrap.bind(address).sync().channel();
                this.protocolHandler = handler;
                this.bossGroup = boss;
                this.workerGroup = worker;
                handler.setPort(getPort());
                LOGGER.info("[GTNH-AI] bridge listening on http://{}:{}/ (ws://{}:{}{})", HOST,
                        Integer.valueOf(getPort()), HOST, Integer.valueOf(getPort()), WsProtocolHandler.WEBSOCKET_PATH);
            } catch (Exception exception) {
                boss.shutdownGracefully(0L, 0L, TimeUnit.MILLISECONDS);
                worker.shutdownGracefully(0L, 0L, TimeUnit.MILLISECONDS);
                handler.shutdown();
                throw exception;
            }
        }
    }

    /**
     * Stops the listener and closes every session. Safe to call multiple times (e.g. from a JVM shutdown hook).
     */
    public void stop() {
        synchronized (lifecycleLock) {
            Channel channel = this.serverChannel;
            this.serverChannel = null;
            if (channel != null) {
                channel.close().awaitUninterruptibly(1000L);
            }
            if (protocolHandler != null) {
                protocolHandler.shutdown();
                protocolHandler = null;
            }
            if (bossGroup != null) {
                bossGroup.shutdownGracefully(0L, 500L, TimeUnit.MILLISECONDS);
                bossGroup = null;
            }
            if (workerGroup != null) {
                workerGroup.shutdownGracefully(0L, 500L, TimeUnit.MILLISECONDS);
                workerGroup = null;
            }
            LOGGER.info("[GTNH-AI] bridge stopped");
        }
    }

    /**
     * @return {@code true} while the server channel is bound
     */
    public boolean isRunning() {
        Channel channel = this.serverChannel;
        return channel != null && channel.isActive();
    }

    /**
     * @return the actually bound port, or the configured port when the server is not running
     */
    public int getPort() {
        Channel channel = this.serverChannel;
        if (channel != null && channel.localAddress() instanceof InetSocketAddress) {
            return ((InetSocketAddress) channel.localAddress()).getPort();
        }
        return configuredPort;
    }

    /**
     * @return the configured port (before binding, {@code 0} means ephemeral)
     */
    public int getConfiguredPort() {
        return configuredPort;
    }

    /**
     * @return the event sink used to push unsolicited protocol events to the connected clients
     */
    public BridgeEventSink getEventSink() {
        WsProtocolHandler handler = this.protocolHandler;
        return handler == null ? NO_OP_SINK : handler;
    }

    /**
     * @return the number of connected WebSocket clients
     */
    public int getSessionCount() {
        WsProtocolHandler handler = this.protocolHandler;
        return handler == null ? 0 : handler.getSessionCount();
    }

    private static ThreadFactory namedThreadFactory(final String prefix) {
        return new ThreadFactory() {

            private final AtomicInteger counter = new AtomicInteger();

            @Override
            public Thread newThread(Runnable runnable) {
                Thread thread = new Thread(runnable, prefix + "-" + counter.incrementAndGet());
                thread.setDaemon(true);
                return thread;
            }
        };
    }

    /** Sink used before the server has been started. */
    private static final BridgeEventSink NO_OP_SINK = new BridgeEventSink() {

        @Override
        public void broadcastEvent(com.google.gson.JsonObject event) {
            // nothing is connected yet
        }

        @Override
        public int getSessionCount() {
            return 0;
        }
    };
}
