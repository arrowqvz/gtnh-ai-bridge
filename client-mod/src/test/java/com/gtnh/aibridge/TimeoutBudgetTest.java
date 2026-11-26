package com.gtnh.aibridge;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

import com.gtnh.aibridge.server.AiRequestRouter;

/**
 * Pins the 1.1.0 request timeout budget.
 *
 * <p>
 * The historical {@code 5000L} budget answered {@code ACTION_TIMEOUT} while a legitimate {@code mine_block} was still
 * progressing; the request was then cancelled but the action kept the queue slot (the "timeout occupies the slot"
 * deadlock). The transport budget is now 65 s and the queue wait guard 30 s.
 * </p>
 */
public class TimeoutBudgetTest {

    @Test
    public void clientBootstrapRequestTimeoutIsSixtyFiveSeconds() {
        assertEquals(65000L, ClientBootstrap.REQUEST_TIMEOUT_MILLIS);
    }

    @Test
    public void routerDefaultTimeoutIsThirtySeconds() {
        assertEquals(30000L, AiRequestRouter.DEFAULT_TIMEOUT_MILLIS);
    }

    @Test
    public void theTransportBudgetOutlivesTheRouterGuard() {
        assertTrue(
                "a mine_block on a hard block keeps running while the router waits",
                ClientBootstrap.REQUEST_TIMEOUT_MILLIS > AiRequestRouter.DEFAULT_TIMEOUT_MILLIS);
    }
}
