package com.gtnh.aibridge.action;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.awt.image.BufferedImage;
import java.io.File;
import java.nio.IntBuffer;

import javax.imageio.ImageIO;

import org.junit.Before;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

import com.google.gson.JsonObject;
import com.gtnh.aibridge.core.ActionFailureException;
import com.gtnh.aibridge.core.FramebufferCapturer;

/**
 * Unit tests for {@link ScreenshotAction} and {@link FramebufferCapturer}'s pure pixel/PNG utilities.
 */
public class ScreenshotActionTest {

    @Rule
    public final TemporaryFolder temp = new TemporaryFolder();

    private FakeActionHost host;

    @Before
    public void setUp() {
        host = new FakeActionHost();
    }

    @Test
    public void documentedDefaultsAreApplied() {
        ScreenshotAction action = new ScreenshotAction(host, new JsonObject());
        assertNull(action.getOutputPath());
        assertEquals(1280, action.getMaxDimension());
        assertEquals(60, action.getMaxTicks());
    }

    @Test
    public void waitsForRenderFrameThenCompletesWithMetadata() {
        host.screenshotReadyAfterPolls = 2;
        JsonObject params = new JsonObject();
        params.addProperty("outputPath", "C:/tmp/view.png");
        params.addProperty("maxDimension", 960);

        ScreenshotAction action = new ScreenshotAction(host, params);
        assertFalse("tick 1 queues the capture and waits for RenderTickEvent", action.tick());
        assertEquals(1, host.countCalls("requestScreenshot("));
        assertTrue("tick 2 receives the completed frame", action.tick());
        assertEquals("C:/tmp/view.png", action.resultData().get("path").getAsString());
        assertEquals(2, action.resultData().get("ticksWaited").getAsInt());
    }

    @Test
    public void timeoutCancelsPendingCaptureAndRaisesActionTimeout() {
        host.screenshotReadyAfterPolls = 10;
        JsonObject params = new JsonObject();
        params.addProperty("maxTicks", 2);
        ScreenshotAction action = new ScreenshotAction(host, params);
        assertFalse(action.tick());
        try {
            action.tick();
            fail("expected ACTION_TIMEOUT");
        } catch (ActionFailureException expected) {
            assertEquals(ActionFailureException.ACTION_TIMEOUT, expected.getErrorCode());
        }
        assertEquals(1, host.countCalls("cancelScreenshot("));
        assertNull(host.activeScreenshotId);
    }

    @Test
    public void abortCancelsPendingCapture() {
        host.screenshotReadyAfterPolls = 5;
        ScreenshotAction action = new ScreenshotAction(host, new JsonObject());
        assertFalse(action.tick());
        action.abort("stopped");
        assertEquals(1, host.countCalls("cancelScreenshot("));
        assertNull(host.activeScreenshotId);
    }

    @Test
    public void pixelsToImageFlipsOpenGlRowsAndScalesAndWritesValidPng() throws Exception {
        // 4x2 OpenGL buffer: bottom row (y=0 in GL) is blue, top row (y=1 in GL) is red
        int[] glPixels = {
                0xFF0000FF, 0xFF0000FF, 0xFF0000FF, 0xFF0000FF,
                0xFFFF0000, 0xFFFF0000, 0xFFFF0000, 0xFFFF0000
        };
        IntBuffer buffer = IntBuffer.wrap(glPixels);
        BufferedImage image = FramebufferCapturer.pixelsToImage(buffer, 4, 2, 4, 2);
        assertEquals(4, image.getWidth());
        assertEquals(2, image.getHeight());
        // Top row of BufferedImage (y=0) must be red (0xFF0000), bottom row (y=1) blue (0x0000FF)
        assertEquals(0xFF0000, image.getRGB(0, 0) & 0xFFFFFF);
        assertEquals(0x0000FF, image.getRGB(0, 1) & 0xFFFFFF);

        // Downscale a 1920x1080 image to maxDimension 640
        BufferedImage hd = new BufferedImage(1920, 1080, BufferedImage.TYPE_INT_RGB);
        BufferedImage scaled = FramebufferCapturer.scaleDownIfNeeded(hd, 640);
        assertEquals(640, scaled.getWidth());
        assertEquals(360, scaled.getHeight());

        File out = new File(temp.getRoot(), "runtime/latest_view.png");
        long bytes = FramebufferCapturer.writePngAtomically(scaled, out);
        assertTrue(bytes > 0L);
        assertTrue(out.isFile());
        BufferedImage decoded = ImageIO.read(out);
        assertNotNull(decoded);
        assertEquals(640, decoded.getWidth());
        assertEquals(360, decoded.getHeight());
    }

    @Test
    public void captureMetadataTracksFrameSeqAndDuplicateSha256() {
        FramebufferCapturer capturer = new FramebufferCapturer();
        JsonObject first = new JsonObject();
        capturer.recordCaptureMetadata("frame-a".getBytes(), first);
        assertEquals(1L, first.get("frameSeq").getAsLong());
        assertFalse(first.get("identicalToPrevious").getAsBoolean());
        String shaA = first.get("sha256").getAsString();
        assertEquals(64, shaA.length());

        JsonObject second = new JsonObject();
        capturer.recordCaptureMetadata("frame-a".getBytes(), second);
        assertEquals(2L, second.get("frameSeq").getAsLong());
        assertTrue(second.get("identicalToPrevious").getAsBoolean());
        assertEquals(shaA, second.get("sha256").getAsString());

        JsonObject third = new JsonObject();
        capturer.recordCaptureMetadata("frame-b".getBytes(), third);
        assertEquals(3L, third.get("frameSeq").getAsLong());
        assertFalse(third.get("identicalToPrevious").getAsBoolean());
    }
}
