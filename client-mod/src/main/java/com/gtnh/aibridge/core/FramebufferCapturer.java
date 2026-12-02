package com.gtnh.aibridge.core;

import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.IntBuffer;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Iterator;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

import javax.imageio.ImageIO;

import org.apache.logging.log4j.LogManager;
import org.apache.logging.log4j.Logger;
import org.lwjgl.BufferUtils;
import org.lwjgl.opengl.GL11;
import org.lwjgl.opengl.GL12;

import com.google.gson.JsonNull;
import com.google.gson.JsonObject;

import cpw.mods.fml.relauncher.Side;
import cpw.mods.fml.relauncher.SideOnly;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiScreen;
import net.minecraft.client.renderer.OpenGlHelper;
import net.minecraft.client.shader.Framebuffer;

/**
 * Background-safe OpenGL framebuffer screenshot service (1.2.0).
 *
 * <p>
 * Captures the rendered game view (3D world + HUD + any open {@code GuiScreen} / ModularUI / BetterQuesting screen) at
 * {@code TickEvent.RenderTickEvent (Phase.END)} directly from {@code mc.getFramebuffer()} ({@code glGetTexImage} when
 * FBOs are enabled, {@code glReadPixels} fallback). Because it reads the GPU framebuffer texture rather than the OS
 * desktop window, it works reliably even when the GTNH window is unfocused or occluded behind another window under
 * {@code lwjgl3ify}.
 * </p>
 */
public final class FramebufferCapturer {

    private static final Logger LOGGER = LogManager.getLogger("gtnhaibridge");

    /** Shared singleton used by {@link AiStateController} and {@code MinecraftActionHost}. */
    public static final FramebufferCapturer INSTANCE = new FramebufferCapturer();

    /** System property overriding the default screenshot file path. */
    public static final String SCREENSHOT_PATH_PROPERTY = "gtnh.ai.screenshot.path";
    /** Environment variable overriding the default screenshot file path. */
    public static final String SCREENSHOT_PATH_ENV = "GTNH_AI_SCREENSHOT_PATH";
    /** System property pointing at the AI workspace root. */
    public static final String WORKSPACE_PROPERTY = "gtnh.ai.workspace";
    /** Environment variable pointing at the AI workspace root. */
    public static final String WORKSPACE_ENV = "GTNH_AI_WORKSPACE";
    /** Default relative path under the workspace / instance directory. */
    public static final String DEFAULT_RELATIVE_PATH = "ai-brain" + File.separator + "runtime" + File.separator
            + "latest_view.png";

    /** Default maximum width/height of the saved PNG. */
    public static final int DEFAULT_MAX_DIMENSION = 1280;
    /** Lower bound of {@code maxDimension}. */
    public static final int MIN_MAX_DIMENSION = 160;
    /** Upper bound of {@code maxDimension}. */
    public static final int MAX_MAX_DIMENSION = 4096;
    /** Maximum pixel count accepted from a framebuffer (16 MP). */
    public static final long MAX_CAPTURE_PIXELS = 16777216L;
    /** Stale pending request TTL in milliseconds. */
    private static final long STALE_TTL_MILLIS = 15000L;

    /** Result of a completed or failed capture request. */
    public static final class Outcome {

        public final JsonObject data;
        public final ActionFailureException error;

        private Outcome(JsonObject data, ActionFailureException error) {
            this.data = data;
            this.error = error;
        }

        public static Outcome success(JsonObject data) {
            return new Outcome(data, null);
        }

        public static Outcome failure(ActionFailureException error) {
            return new Outcome(null, error);
        }
    }

    private static final class PendingRequest {

        final String outputPath;
        final int maxDimension;
        final long createdAtMillis;
        final long enqueuedAtRenderFrame;
        volatile Outcome outcome;

        PendingRequest(String outputPath, int maxDimension, long enqueuedAtRenderFrame) {
            this.outputPath = outputPath;
            this.maxDimension = maxDimension;
            this.createdAtMillis = System.currentTimeMillis();
            this.enqueuedAtRenderFrame = enqueuedAtRenderFrame;
        }
    }

    private final Map<String, PendingRequest> requests = new ConcurrentHashMap<String, PendingRequest>();
    private final AtomicLong renderFrameCounter = new AtomicLong();
    private final AtomicLong captureSequence = new AtomicLong();
    private volatile String lastCaptureSha256;

    /**
     * Enqueues a screenshot capture to be fulfilled on the next {@code RenderTickEvent (Phase.END)}.
     *
     * @param outputPath optional target PNG path ({@code null} = default {@code ai-brain/runtime/latest_view.png})
     * @param maxDimension maximum width/height after downscaling
     * @return unique capture request id
     */
    public String enqueue(String outputPath, int maxDimension) {
        evictStale();
        int clampedMax = clampMaxDimension(maxDimension);
        String id = "shot-" + UUID.randomUUID().toString();
        requests.put(id, new PendingRequest(outputPath, clampedMax, renderFrameCounter.get()));
        return id;
    }

    /**
     * Polls a previously queued capture request.
     *
     * @param captureId id returned by {@link #enqueue(String, int)}
     * @return {@code null} while still waiting for the next render frame, or the terminal {@link Outcome}
     */
    public Outcome poll(String captureId) {
        if (captureId == null) {
            return Outcome.failure(ActionFailureException.executionError("missing screenshot captureId"));
        }
        PendingRequest pending = requests.get(captureId);
        if (pending == null) {
            return Outcome.failure(ActionFailureException.executionError("unknown or expired screenshot captureId"));
        }
        Outcome outcome = pending.outcome;
        if (outcome != null) {
            requests.remove(captureId);
        }
        return outcome;
    }

    /**
     * Cancels a pending screenshot request.
     *
     * @param captureId id returned by {@link #enqueue(String, int)}
     */
    public void cancel(String captureId) {
        if (captureId != null) {
            requests.remove(captureId);
        }
    }

    /**
     * Called from {@code TickEvent.RenderTickEvent (Phase.END)} on the GL-owning client thread.
     *
     * @param mc the Minecraft client
     */
    @SideOnly(Side.CLIENT)
    public void onRenderTickEnd(Minecraft mc) {
        long currentFrame = renderFrameCounter.incrementAndGet();
        if (requests.isEmpty() || mc == null) {
            return;
        }
        evictStale();
        BufferedImage rawFrame = null;
        String source = null;
        ActionFailureException captureFailure = null;

        for (Map.Entry<String, PendingRequest> entry : requests.entrySet()) {
            PendingRequest pending = entry.getValue();
            if (pending == null || pending.outcome != null) {
                continue;
            }
            // Wait for at least one fresh RenderTickEvent after the request was enqueued.
            if (currentFrame <= pending.enqueuedAtRenderFrame) {
                continue;
            }
            if (rawFrame == null && captureFailure == null) {
                try {
                    CapturedFrame captured = captureRawFrame(mc);
                    rawFrame = captured.image;
                    source = captured.source;
                } catch (ActionFailureException failure) {
                    captureFailure = failure;
                } catch (Throwable throwable) {
                    LOGGER.warn("[GTNH-AI] framebuffer capture failed: {}", throwable.toString());
                    captureFailure = ActionFailureException
                            .executionError("framebuffer capture failed: " + throwable.getMessage());
                }
            }
            if (captureFailure != null) {
                pending.outcome = Outcome.failure(captureFailure);
                continue;
            }
            try {
                File target = resolveOutputFile(pending.outputPath, mc.mcDataDir);
                JsonObject result = encodeAndSave(rawFrame, target, pending.maxDimension, source, mc, currentFrame);
                pending.outcome = Outcome.success(result);
            } catch (ActionFailureException failure) {
                pending.outcome = Outcome.failure(failure);
            } catch (Throwable throwable) {
                pending.outcome = Outcome.failure(
                        ActionFailureException.executionError("failed to write screenshot PNG: " + throwable));
            }
        }
    }

    @SideOnly(Side.CLIENT)
    private static CapturedFrame captureRawFrame(Minecraft mc) {
        Framebuffer framebuffer = mc.getFramebuffer();
        boolean useTexture = OpenGlHelper.isFramebufferEnabled() && framebuffer != null
                && framebuffer.framebufferTexture > 0;
        int texWidth = useTexture ? framebuffer.framebufferTextureWidth : mc.displayWidth;
        int texHeight = useTexture ? framebuffer.framebufferTextureHeight : mc.displayHeight;
        int actualWidth = useTexture ? framebuffer.framebufferWidth : texWidth;
        int actualHeight = useTexture ? framebuffer.framebufferHeight : texHeight;
        validateDimensions(texWidth, texHeight, actualWidth, actualHeight);

        IntBuffer pixels = BufferUtils.createIntBuffer(texWidth * texHeight);
        int packAlignment = GL11.glGetInteger(GL11.GL_PACK_ALIGNMENT);
        int packRowLength = GL11.glGetInteger(GL11.GL_PACK_ROW_LENGTH);
        int packSkipPixels = GL11.glGetInteger(GL11.GL_PACK_SKIP_PIXELS);
        int packSkipRows = GL11.glGetInteger(GL11.GL_PACK_SKIP_ROWS);
        int previousTexture = GL11.glGetInteger(GL11.GL_TEXTURE_BINDING_2D);
        try {
            GL11.glPixelStorei(GL11.GL_PACK_ALIGNMENT, 1);
            GL11.glPixelStorei(GL11.GL_PACK_ROW_LENGTH, 0);
            GL11.glPixelStorei(GL11.GL_PACK_SKIP_PIXELS, 0);
            GL11.glPixelStorei(GL11.GL_PACK_SKIP_ROWS, 0);
            // Flush queued GL draw calls so the FBO texture holds the freshly rendered frame.
            GL11.glFinish();
            if (useTexture) {
                GL11.glBindTexture(GL11.GL_TEXTURE_2D, framebuffer.framebufferTexture);
                GL11.glGetTexImage(GL11.GL_TEXTURE_2D, 0, GL12.GL_BGRA, GL12.GL_UNSIGNED_INT_8_8_8_8_REV, pixels);
            } else {
                GL11.glReadPixels(0, 0, texWidth, texHeight, GL12.GL_BGRA, GL12.GL_UNSIGNED_INT_8_8_8_8_REV, pixels);
            }
        } finally {
            GL11.glPixelStorei(GL11.GL_PACK_ALIGNMENT, packAlignment);
            GL11.glPixelStorei(GL11.GL_PACK_ROW_LENGTH, packRowLength);
            GL11.glPixelStorei(GL11.GL_PACK_SKIP_PIXELS, packSkipPixels);
            GL11.glPixelStorei(GL11.GL_PACK_SKIP_ROWS, packSkipRows);
            GL11.glBindTexture(GL11.GL_TEXTURE_2D, previousTexture);
        }

        BufferedImage image = pixelsToImage(pixels, texWidth, texHeight, actualWidth, actualHeight);
        return new CapturedFrame(image, useTexture ? "framebuffer_texture" : "gl_read_pixels");
    }

    @SideOnly(Side.CLIENT)
    private JsonObject encodeAndSave(
            BufferedImage rawFrame,
            File target,
            int maxDimension,
            String source,
            Minecraft mc,
            long renderFrame) throws IOException {
        BufferedImage output = scaleDownIfNeeded(rawFrame, maxDimension);
        byte[] bytes = encodePngBytes(output);
        writeBytesAtomically(bytes, target);

        JsonObject result = BridgeJson.object();
        result.addProperty("path", canonicalOrAbsolute(target));
        result.addProperty("width", output.getWidth());
        result.addProperty("height", output.getHeight());
        result.addProperty("originalWidth", rawFrame.getWidth());
        result.addProperty("originalHeight", rawFrame.getHeight());
        result.addProperty("scaled", output != rawFrame);
        result.addProperty("bytes", bytes.length);
        result.addProperty("source", source == null ? "framebuffer_texture" : source);
        result.addProperty("capturedAtMillis", System.currentTimeMillis());
        result.addProperty("renderFrame", renderFrame);
        recordCaptureMetadata(bytes, result);

        boolean inWorld = mc != null && mc.thePlayer != null && mc.theWorld != null;
        result.addProperty("inWorld", inWorld);
        GuiScreen screen = mc == null ? null : mc.currentScreen;
        result.addProperty("guiOpen", screen != null);
        if (screen == null) {
            result.add("guiClass", JsonNull.INSTANCE);
        } else {
            result.addProperty("guiClass", screen.getClass().getName());
        }
        return result;
    }

    /**
     * Records monotonic sequence and SHA-256 duplicate detection onto {@code result}. Exposed for unit tests.
     *
     * @param pngBytes encoded PNG payload
     * @param result destination metadata JSON object
     */
    public void recordCaptureMetadata(byte[] pngBytes, JsonObject result) {
        if (result == null) {
            return;
        }
        long seq = captureSequence.incrementAndGet();
        String hash = sha256Hex(pngBytes);
        boolean identical = hash != null && hash.equals(lastCaptureSha256);
        lastCaptureSha256 = hash;
        result.addProperty("frameSeq", seq);
        if (hash != null) {
            result.addProperty("sha256", hash);
        }
        result.addProperty("identicalToPrevious", identical);
    }

    /**
     * Computes lowercase hex SHA-256 of {@code bytes}.
     *
     * @param bytes input bytes
     * @return 64-char hex digest, or {@code null} when input is {@code null}
     */
    public static String sha256Hex(byte[] bytes) {
        if (bytes == null) {
            return null;
        }
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(bytes);
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (int index = 0; index < digest.length; index++) {
                int v = digest[index] & 0xFF;
                if (v < 16) {
                    hex.append('0');
                }
                hex.append(Integer.toHexString(v));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException impossible) {
            return null;
        }
    }

    // ------------------------------------------------------------------
    // Pure helpers (unit testable without an OpenGL context)
    // ------------------------------------------------------------------

    /**
     * @param maxDimension requested cap, {@code <= 0} uses {@link #DEFAULT_MAX_DIMENSION}
     * @return clamped dimension within {@code [MIN_MAX_DIMENSION, MAX_MAX_DIMENSION]}
     */
    public static int clampMaxDimension(int maxDimension) {
        int requested = maxDimension <= 0 ? DEFAULT_MAX_DIMENSION : maxDimension;
        return Math.max(MIN_MAX_DIMENSION, Math.min(requested, MAX_MAX_DIMENSION));
    }

    /**
     * Validates framebuffer texture & viewport dimensions before allocating native buffers.
     *
     * @param texWidth texture width
     * @param texHeight texture height
     * @param actualWidth viewport width
     * @param actualHeight viewport height
     */
    public static void validateDimensions(int texWidth, int texHeight, int actualWidth, int actualHeight) {
        if (texWidth < 1 || texHeight < 1 || actualWidth < 1 || actualHeight < 1) {
            throw ActionFailureException.executionError(
                    "framebuffer has zero dimensions (" + actualWidth + "x" + actualHeight
                            + "); ensure the game window is not minimized to the taskbar");
        }
        if (texWidth > 8192 || texHeight > 8192 || (long) texWidth * (long) texHeight > MAX_CAPTURE_PIXELS
                || actualWidth > texWidth || actualHeight > texHeight) {
            throw ActionFailureException.executionError(
                    "framebuffer dimensions out of bounds (tex=" + texWidth + "x" + texHeight
                            + ", view=" + actualWidth + "x" + actualHeight + ")");
        }
    }

    /**
     * Flips OpenGL bottom-up {@code ARGB/BGRA} pixels into a top-down {@link BufferedImage}.
     *
     * @param pixels pixel buffer of length {@code >= texWidth * actualHeight}
     * @param texWidth stride of each row in {@code pixels}
     * @param texHeight total height of {@code pixels}
     * @param actualWidth visible width
     * @param actualHeight visible height
     * @return top-down {@code TYPE_INT_RGB} image
     */
    public static BufferedImage pixelsToImage(
            IntBuffer pixels,
            int texWidth,
            int texHeight,
            int actualWidth,
            int actualHeight) {
        validateDimensions(texWidth, texHeight, actualWidth, actualHeight);
        BufferedImage image = new BufferedImage(actualWidth, actualHeight, BufferedImage.TYPE_INT_RGB);
        int[] row = new int[actualWidth];
        for (int y = 0; y < actualHeight; y++) {
            pixels.position((actualHeight - 1 - y) * texWidth);
            pixels.get(row, 0, actualWidth);
            image.setRGB(0, y, actualWidth, 1, row, 0, actualWidth);
        }
        return image;
    }

    /**
     * Downscales {@code image} preserving aspect ratio when its longest side exceeds {@code maxDimension}.
     *
     * @param image source image
     * @param maxDimension target maximum side length
     * @return {@code image} when already small enough, otherwise a new scaled {@code TYPE_INT_RGB} image
     */
    public static BufferedImage scaleDownIfNeeded(BufferedImage image, int maxDimension) {
        int limit = clampMaxDimension(maxDimension);
        int width = image.getWidth();
        int height = image.getHeight();
        int longest = Math.max(width, height);
        if (longest <= limit) {
            return image;
        }
        double scale = (double) limit / (double) longest;
        int targetWidth = Math.max(1, (int) Math.round(width * scale));
        int targetHeight = Math.max(1, (int) Math.round(height * scale));
        BufferedImage scaled = new BufferedImage(targetWidth, targetHeight, BufferedImage.TYPE_INT_RGB);
        Graphics2D graphics = scaled.createGraphics();
        try {
            graphics.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BILINEAR);
            graphics.drawImage(image, 0, 0, targetWidth, targetHeight, null);
        } finally {
            graphics.dispose();
        }
        return scaled;
    }

    /**
     * Encodes {@code image} as PNG and writes it atomically to {@code target}.
     *
     * @param image image to encode
     * @param target destination file
     * @return number of bytes written
     * @throws IOException when encoding or writing fails
     */
    public static byte[] encodePngBytes(BufferedImage image) throws IOException {
        ByteArrayOutputStream encoded = new ByteArrayOutputStream(65536);
        if (!ImageIO.write(image, "png", encoded)) {
            throw new IOException("ImageIO PNG writer is unavailable");
        }
        return encoded.toByteArray();
    }

    public static long writePngAtomically(BufferedImage image, File target) throws IOException {
        return writeBytesAtomically(encodePngBytes(image), target);
    }

    private static long writeBytesAtomically(byte[] bytes, File target) throws IOException {
        File absoluteTarget = target.getAbsoluteFile();
        File parent = absoluteTarget.getParentFile();
        if (parent != null && !parent.exists()) {
            Files.createDirectories(parent.toPath());
        }
        File tempFile = new File(
                parent != null ? parent : new File("."),
                absoluteTarget.getName() + "." + UUID.randomUUID().toString() + ".tmp");
        try {
            FileOutputStream out = new FileOutputStream(tempFile);
            try {
                out.write(bytes);
                out.flush();
            } finally {
                out.close();
            }
            try {
                Files.move(
                        tempFile.toPath(),
                        absoluteTarget.toPath(),
                        StandardCopyOption.REPLACE_EXISTING,
                        StandardCopyOption.ATOMIC_MOVE);
            } catch (IOException fallback) {
                try {
                    Files.move(tempFile.toPath(), absoluteTarget.toPath(), StandardCopyOption.REPLACE_EXISTING);
                } catch (IOException windowsLockFallback) {
                    FileOutputStream direct = new FileOutputStream(absoluteTarget);
                    try {
                        direct.write(bytes);
                        direct.flush();
                    } finally {
                        direct.close();
                    }
                }
            }
        } finally {
            if (tempFile.exists()) {
                // noinspection ResultOfMethodCallIgnored
                tempFile.delete();
            }
        }
        return bytes.length;
    }

    /**
     * Resolves the destination PNG file for a screenshot request.
     *
     * @param requestedPath caller supplied {@code outputPath}, may be {@code null} or blank
     * @param mcDataDir Minecraft instance directory fallback, may be {@code null}
     * @return resolved target file
     */
    public static File resolveOutputFile(String requestedPath, File mcDataDir) {
        if (requestedPath != null && !requestedPath.trim().isEmpty()) {
            File candidate = new File(requestedPath.trim());
            if (candidate.isAbsolute()) {
                return candidate;
            }
            File base = resolveWorkspaceRoot(mcDataDir);
            return new File(base, requestedPath.trim());
        }
        String prop = System.getProperty(SCREENSHOT_PATH_PROPERTY);
        if (prop != null && !prop.trim().isEmpty()) {
            return new File(prop.trim());
        }
        String env = System.getenv(SCREENSHOT_PATH_ENV);
        if (env != null && !env.trim().isEmpty()) {
            return new File(env.trim());
        }
        File base = resolveWorkspaceRoot(mcDataDir);
        return new File(base, DEFAULT_RELATIVE_PATH);
    }

    private static File resolveWorkspaceRoot(File mcDataDir) {
        String workspaceProp = System.getProperty(WORKSPACE_PROPERTY);
        if (workspaceProp != null && !workspaceProp.trim().isEmpty()) {
            return new File(workspaceProp.trim());
        }
        String workspaceEnv = System.getenv(WORKSPACE_ENV);
        if (workspaceEnv != null && !workspaceEnv.trim().isEmpty()) {
            return new File(workspaceEnv.trim());
        }
        if (mcDataDir != null) {
            return mcDataDir;
        }
        return new File(".");
    }

    private static String canonicalOrAbsolute(File file) {
        try {
            return file.getCanonicalPath();
        } catch (IOException ignored) {
            return file.getAbsolutePath();
        }
    }

    private void evictStale() {
        long now = System.currentTimeMillis();
        Iterator<Map.Entry<String, PendingRequest>> iterator = requests.entrySet().iterator();
        while (iterator.hasNext()) {
            Map.Entry<String, PendingRequest> entry = iterator.next();
            PendingRequest req = entry.getValue();
            if (req == null || now - req.createdAtMillis > STALE_TTL_MILLIS) {
                iterator.remove();
            }
        }
    }

    private static final class CapturedFrame {

        final BufferedImage image;
        final String source;

        CapturedFrame(BufferedImage image, String source) {
            this.image = image;
            this.source = source;
        }
    }
}
