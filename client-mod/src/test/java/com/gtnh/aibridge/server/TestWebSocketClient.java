package com.gtnh.aibridge.server;

import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.Charset;
import java.security.MessageDigest;
import java.util.Base64;
import java.util.Random;

/**
 * Minimal blocking WebSocket client used by the unit tests (RFC 6455 subset: handshake, text frames, ping/pong and
 * close). It deliberately avoids any external dependency, because the mod may only use the libraries bundled with
 * Minecraft 1.7.10.
 */
final class TestWebSocketClient implements Closeable {

    private static final Charset UTF_8 = Charset.forName("UTF-8");
    private static final String WEBSOCKET_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

    private final Socket socket;
    private final InputStream in;
    private final OutputStream out;
    private final Random random = new Random(20240101L);

    private TestWebSocketClient(Socket socket) throws IOException {
        this.socket = socket;
        this.in = socket.getInputStream();
        this.out = socket.getOutputStream();
    }

    /**
     * Performs the HTTP upgrade handshake.
     *
     * @param host host to connect to
     * @param port port to connect to
     * @param path upgrade path
     * @return the connected client
     * @throws IOException on any socket or protocol error
     */
    static TestWebSocketClient connect(String host, int port, String path) throws IOException {
        Socket socket = new Socket();
        socket.setTcpNoDelay(true);
        socket.connect(new InetSocketAddress(host, port), 5000);
        TestWebSocketClient client = new TestWebSocketClient(socket);

        byte[] nonce = new byte[16];
        client.random.nextBytes(nonce);
        String key = Base64.getEncoder().encodeToString(nonce);

        StringBuilder handshake = new StringBuilder();
        handshake.append("GET ").append(path).append(" HTTP/1.1\r\n");
        handshake.append("Host: ").append(host).append(':').append(port).append("\r\n");
        handshake.append("Upgrade: websocket\r\n");
        handshake.append("Connection: Upgrade\r\n");
        handshake.append("Sec-WebSocket-Key: ").append(key).append("\r\n");
        handshake.append("Sec-WebSocket-Version: 13\r\n");
        handshake.append("\r\n");
        client.out.write(handshake.toString().getBytes(UTF_8));
        client.out.flush();

        String response = client.readHttpHeaders(5000);
        String[] lines = response.split("\r\n");
        if (lines.length == 0 || !lines[0].contains("101")) {
            throw new IOException("unexpected handshake response: " + response);
        }
        String expectedAccept = acceptKey(key);
        boolean acceptSeen = false;
        for (String line : lines) {
            if (line.toLowerCase().startsWith("sec-websocket-accept:")) {
                acceptSeen = expectedAccept.equals(line.substring("sec-websocket-accept:".length()).trim());
            }
        }
        if (!acceptSeen) {
            throw new IOException("missing or wrong Sec-WebSocket-Accept header: " + response);
        }
        return client;
    }

    /**
     * @param text text to send as a single masked text frame
     * @throws IOException on socket errors
     */
    void sendText(String text) throws IOException {
        writeFrame(0x1, text.getBytes(UTF_8));
    }

    /**
     * Reads the next text message, transparently answering ping frames.
     *
     * @param timeoutMillis socket read timeout
     * @return the UTF-8 text payload
     * @throws IOException on socket errors or when the connection was closed
     */
    String readText(int timeoutMillis) throws IOException {
        socket.setSoTimeout(timeoutMillis);
        ByteArrayOutputStream message = new ByteArrayOutputStream();
        boolean inMessage = false;
        while (true) {
            Frame frame = readFrame();
            if (frame.opcode == 0x8) {
                throw new EOFException("server closed the WebSocket");
            }
            if (frame.opcode == 0x9) {
                writeFrame(0xA, frame.payload);
                continue;
            }
            if (frame.opcode == 0xA) {
                continue;
            }
            if (frame.opcode == 0x1 || frame.opcode == 0x2) {
                message.reset();
                inMessage = true;
            } else if (frame.opcode != 0x0 || !inMessage) {
                throw new IOException("unexpected WebSocket opcode: " + frame.opcode);
            }
            message.write(frame.payload);
            if (frame.finalFragment) {
                return new String(message.toByteArray(), UTF_8);
            }
        }
    }

    @Override
    public void close() {
        try {
            writeFrame(0x8, new byte[0]);
        } catch (IOException ignored) {
            // best effort
        }
        try {
            socket.close();
        } catch (IOException ignored) {
            // best effort
        }
    }

    // ------------------------------------------------------------------
    // RFC 6455 plumbing
    // ------------------------------------------------------------------

    private static String acceptKey(String key) throws IOException {
        try {
            MessageDigest sha1 = MessageDigest.getInstance("SHA-1");
            byte[] digest = sha1.digest((key + WEBSOCKET_MAGIC).getBytes(UTF_8));
            return Base64.getEncoder().encodeToString(digest);
        } catch (Exception exception) {
            throw new IOException("SHA-1 unavailable", exception);
        }
    }

    private String readHttpHeaders(int timeoutMillis) throws IOException {
        socket.setSoTimeout(timeoutMillis);
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        int matched = 0;
        while (matched < 4) {
            int read = in.read();
            if (read < 0) {
                throw new EOFException("connection closed during the handshake");
            }
            buffer.write(read);
            switch (matched) {
                case 0:
                    matched = read == '\r' ? 1 : 0;
                    break;
                case 1:
                    matched = read == '\n' ? 2 : 0;
                    break;
                case 2:
                    matched = read == '\r' ? 3 : 0;
                    break;
                case 3:
                    matched = read == '\n' ? 4 : 0;
                    break;
                default:
                    matched = 0;
            }
        }
        return new String(buffer.toByteArray(), UTF_8);
    }

    private void writeFrame(int opcode, byte[] payload) throws IOException {
        ByteArrayOutputStream frame = new ByteArrayOutputStream();
        frame.write(0x80 | (opcode & 0x0F));
        int length = payload.length;
        if (length < 126) {
            frame.write(0x80 | length);
        } else if (length <= 0xFFFF) {
            frame.write(0x80 | 126);
            frame.write((length >>> 8) & 0xFF);
            frame.write(length & 0xFF);
        } else {
            frame.write(0x80 | 127);
            for (int shift = 56; shift >= 0; shift -= 8) {
                frame.write((length >>> shift) & 0xFF);
            }
        }
        byte[] mask = new byte[4];
        random.nextBytes(mask);
        frame.write(mask, 0, 4);
        for (int index = 0; index < payload.length; index++) {
            frame.write(payload[index] ^ mask[index % 4]);
        }
        out.write(frame.toByteArray());
        out.flush();
    }

    private Frame readFrame() throws IOException {
        int first = in.read();
        if (first < 0) {
            throw new EOFException("connection closed while reading a frame");
        }
        int second = in.read();
        if (second < 0) {
            throw new EOFException("connection closed while reading a frame header");
        }
        boolean fin = (first & 0x80) != 0;
        int opcode = first & 0x0F;
        boolean masked = (second & 0x80) != 0;
        long length = second & 0x7F;
        if (length == 126) {
            length = ((long) readByte() << 8) | readByte();
        } else if (length == 127) {
            length = 0;
            for (int index = 0; index < 8; index++) {
                length = (length << 8) | readByte();
            }
        }
        byte[] mask = new byte[4];
        if (masked) {
            readFully(mask);
        }
        byte[] payload = new byte[(int) length];
        readFully(payload);
        if (masked) {
            for (int index = 0; index < payload.length; index++) {
                payload[index] = (byte) (payload[index] ^ mask[index % 4]);
            }
        }
        return new Frame(fin, opcode, payload);
    }

    private int readByte() throws IOException {
        int read = in.read();
        if (read < 0) {
            throw new EOFException("connection closed while reading a frame length");
        }
        return read;
    }

    private void readFully(byte[] buffer) throws IOException {
        int offset = 0;
        while (offset < buffer.length) {
            int read = in.read(buffer, offset, buffer.length - offset);
            if (read < 0) {
                throw new EOFException("connection closed while reading a payload");
            }
            offset += read;
        }
    }

    private static final class Frame {

        private final boolean finalFragment;
        private final int opcode;
        private final byte[] payload;

        private Frame(boolean finalFragment, int opcode, byte[] payload) {
            this.finalFragment = finalFragment;
            this.opcode = opcode;
            this.payload = payload;
        }
    }
}
