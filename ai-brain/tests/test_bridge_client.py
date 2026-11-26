"""Bridge client tests against a real in-process WebSocket server.

The fake server reproduces ``WsProtocolHandler`` behaviour: ``BRIDGE_HELLO`` is
pushed immediately after the handshake, responses are correlated by ``reqId``
and asynchronous ``MANUAL_OVERRIDE_CHANGED`` / ``SAFETY_AUTO_PAUSED`` frames can
arrive at any time.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from brain.bridge_client import (
    BridgeClient,
    BridgeConnectionError,
    BridgeProtocolError,
    BridgeRequestRejected,
    BridgeTimeout,
)
from brain.samples import (
    error_response,
    manual_override_event,
    ping_response,
    safety_pause_event,
)
from brain.schemas import ActionName, BridgeEvent, Command, ErrorCode, EventName, PauseReason, StateSnapshot
from tests.helpers import run_async
from tests.mock_bridge import MockBridgeServer, MockHealthServer


def make_client(server: MockBridgeServer, **kwargs) -> BridgeClient:
    kwargs.setdefault("connect_timeout", 3.0)
    kwargs.setdefault("request_timeout", 3.0)
    kwargs.setdefault("hello_timeout", 3.0)
    return BridgeClient(ws_url=server.ws_url, http_url=server.http_url, **kwargs)


async def wait_until(predicate, timeout: float = 2.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


# ---------------------------------------------------------------------------
# Handshake / hello
# ---------------------------------------------------------------------------


def test_bridge_hello_is_a_push_event_not_a_response():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=True, reason=PauseReason.INITIAL_SAFE_DEFAULT).start()
        client = make_client(server)
        events: list[BridgeEvent] = []
        client.add_event_listener(events.append)
        try:
            hello = await client.connect()
            assert hello is not None
            assert isinstance(hello, BridgeEvent)
            assert hello.event is EventName.BRIDGE_HELLO
            assert hello.is_hello
            assert client.hello_received is True
            assert client.hello is hello
            # The hello did not consume a request and no response was involved.
            assert server.received == []
            assert client.stats.responses_received == 0
            assert client.stats.events_received == 1
            # Pause mirror is synced from the hello frame.
            assert client.paused is True
            assert client.pause_reason is PauseReason.INITIAL_SAFE_DEFAULT
            assert events == [hello]
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_active_hello_marks_the_client_unpaused():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False, reason=PauseReason.NONE).start()
        client = make_client(server)
        try:
            await client.connect()
            assert client.paused is False
            assert await client.wait_until_resumed(timeout=0.2) is True
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_async_event_listener_is_supported():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = make_client(server)
        received: list[EventName] = []

        async def listener(event: BridgeEvent) -> None:
            received.append(event.event)

        client.add_event_listener(listener)
        try:
            await client.connect()
            assert await wait_until(lambda: EventName.BRIDGE_HELLO in received) is True
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


# ---------------------------------------------------------------------------
# Request / response correlation
# ---------------------------------------------------------------------------


def test_ping_and_get_state_roundtrip():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = make_client(server)
        try:
            await client.connect()
            data = await client.ping()
            assert data["inWorld"] is True
            assert data["paused"] is False
            assert data["tick"] == 1234

            snapshot = await client.get_state()
            assert isinstance(snapshot, StateSnapshot)
            assert snapshot.tick == 1234
            assert snapshot.player is not None and snapshot.player.held_slot == 3
            assert [frame["cmd"] for frame in server.received] == ["ping", "get_state"]
            assert all(frame["reqId"] for frame in server.received)
            assert client.stats.requests_sent == 2
            assert client.stats.responses_received == 2
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_concurrent_requests_are_correlated_by_req_id():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = make_client(server)
        try:
            await client.connect()
            responses = await asyncio.gather(
                client.request(Command.PING, req_id="alpha"),
                client.request(Command.GET_STATE, req_id="beta"),
                client.request(Command.PING, req_id="gamma"),
            )
            assert [response.req_id for response in responses] == ["alpha", "beta", "gamma"]
            assert responses[1].data is not None and responses[1].data["inWorld"] is True
            assert client.pending_requests == 0
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_out_of_order_frames_are_matched_correctly():
    async def scenario() -> None:
        client = BridgeClient(ws_url="ws://127.0.0.1:1/ws")
        loop = asyncio.get_running_loop()
        first = loop.create_future()
        second = loop.create_future()
        client._pending["first"] = first  # noqa: SLF001 - unit testing the router
        client._pending["second"] = second

        client.handle_frame(json.dumps(ping_response("second")))
        assert second.done() is True
        assert first.done() is False
        client.handle_frame(json.dumps(ping_response("first")))
        assert first.result().req_id == "first"
        assert second.result().req_id == "second"

    run_async(scenario())


# ---------------------------------------------------------------------------
# Asynchronous bridge events
# ---------------------------------------------------------------------------


def test_safety_auto_paused_event_syncs_state_and_fires_callback():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = make_client(server)
        events: list[BridgeEvent] = []
        client.add_event_listener(events.append)
        try:
            await client.connect()
            await server.push_event(safety_pause_event(PauseReason.PLAYER_DIED, "Player died"))
            assert await wait_until(lambda: client.paused is True) is True
            assert client.pause_reason is PauseReason.PLAYER_DIED
            assert client.last_tick == 1240
            assert any(event.event is EventName.SAFETY_AUTO_PAUSED for event in events)
            assert client.stats.safety_pauses == 1
            assert await client.wait_until_resumed(timeout=0.05) is False
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_f8_manual_override_pauses_and_resumes():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = make_client(server)
        try:
            await client.connect()
            await server.push_event(manual_override_event(True))
            assert await wait_until(lambda: client.paused is True) is True
            assert client.pause_reason is PauseReason.USER_HOTKEY_F8
            assert client.stats.manual_overrides == 1

            await server.push_event(manual_override_event(False))
            assert await client.wait_until_resumed(timeout=2.0) is True
            assert client.paused is False
            assert client.pause_reason is PauseReason.NONE
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_manual_override_event_before_hello_is_still_handled():
    async def scenario() -> None:
        client = BridgeClient(ws_url="ws://127.0.0.1:1/ws")
        # Simulates an event frame racing ahead of the hello frame.
        client.handle_frame(json.dumps(manual_override_event(True)))
        assert client.paused is True
        assert client.pause_reason is PauseReason.USER_HOTKEY_F8
        client.handle_frame(json.dumps(manual_override_event(False)))
        assert client.paused is False

    run_async(scenario())


# ---------------------------------------------------------------------------
# Actions / pause control
# ---------------------------------------------------------------------------


def test_action_rejected_while_paused():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=True, reason=PauseReason.INITIAL_SAFE_DEFAULT).start()
        client = make_client(server)
        try:
            await client.connect()
            response = await client.send_action(ActionName.SELECT_HOTBAR, {"slot": 5})
            assert response.ok is False
            assert response.error_code is ErrorCode.AI_PAUSED
            assert "AI_PAUSED" in response.error_text
            assert response.paused is True
            # The authoritative pause state is mirrored locally.
            assert client.paused is True
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_successful_action_changes_state():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        client = make_client(server)
        try:
            await client.connect()
            before = await client.get_state()
            assert before.player.held_slot == 3
            response = await client.send_action(ActionName.SELECT_HOTBAR, {"slot": 5})
            assert response.ok is True
            after = await client.get_state()
            assert after.player.held_slot == 5
            assert after.tick > before.tick
            assert server.received[-2]["action"] == "select_hotbar"
            assert server.received[-2]["params"] == {"slot": 5}
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_set_paused_updates_local_state():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=True, reason=PauseReason.INITIAL_SAFE_DEFAULT).start()
        client = make_client(server)
        try:
            await client.connect()
            data = await client.set_paused(False)
            assert data["paused"] is False
            assert client.paused is False
            assert await client.wait_until_resumed(timeout=1.0) is True

            data = await client.set_paused(True)
            assert data["paused"] is True
            assert client.paused is True
            assert client.pause_reason is PauseReason.API_PAUSED
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_rejected_exception_exposes_error_code():
    from brain.schemas import BridgeResponse

    model = BridgeResponse.model_validate(error_response("req-9", "NOT_IN_WORLD", "no world"))
    with pytest.raises(BridgeRequestRejected) as excinfo:
        model.require_ok()
    assert excinfo.value.code is ErrorCode.NOT_IN_WORLD
    assert "no world" in excinfo.value.message


# ---------------------------------------------------------------------------
# Failure modes
# ---------------------------------------------------------------------------


def test_request_timeout():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        server.delay = 0.5
        client = make_client(server, request_timeout=0.1)
        try:
            await client.connect()
            with pytest.raises(BridgeTimeout):
                await client.request(Command.PING)
            assert client.stats.timeouts == 1
            assert client.pending_requests == 0
        finally:
            await client.close()
            await server.stop()

    run_async(scenario())


def test_disconnect_fails_pending_requests():
    async def scenario() -> None:
        server = await MockBridgeServer(paused=False).start()
        server.delay = 2.0
        client = make_client(server)
        await client.connect()
        try:
            request_task = asyncio.create_task(client.request(Command.PING))
            await asyncio.sleep(0.05)
            await server.stop()
            with pytest.raises(BridgeConnectionError):
                await asyncio.wait_for(request_task, timeout=3.0)
            assert not client.connected
        finally:
            await client.close()

    run_async(scenario())


def test_request_without_connection_raises():
    async def scenario() -> None:
        client = BridgeClient(ws_url="ws://127.0.0.1:1/ws")
        with pytest.raises(BridgeConnectionError):
            await client.request(Command.PING)
        with pytest.raises(BridgeConnectionError):
            await client.connect()

    run_async(scenario())


def test_malformed_frames_are_ignored():
    async def scenario() -> None:
        client = BridgeClient(ws_url="ws://127.0.0.1:1/ws")
        assert client.handle_frame("{not json") is None
        assert client.stats.frames_ignored == 1
        assert client.handle_frame(json.dumps({"type": "nonsense"})) is None
        assert client.stats.frames_ignored == 2
        assert client.handle_frame(json.dumps(ping_response("orphan"))) is not None
        assert client.stats.orphan_responses == 1

    run_async(scenario())


# ---------------------------------------------------------------------------
# HTTP health
# ---------------------------------------------------------------------------


def test_health_http_probe():
    health = MockHealthServer().start()
    try:
        direct = BridgeClient.probe_http(health.url, timeout=2.0)
        assert direct["status"] == "ok"
        assert direct["mod"] == "gtnhaibridge"

        async def scenario():
            client = BridgeClient(ws_url="ws://127.0.0.1:1/ws", http_url=health.base_url)
            return await client.health_async(timeout=2.0)

        payload = run_async(scenario())
        assert payload["pauseReason"] == "INITIAL_SAFE_DEFAULT"
        assert payload["wsClients"] == 1
    finally:
        health.stop()

    with pytest.raises(BridgeConnectionError):
        BridgeClient.probe_http("http://127.0.0.1:1/health", timeout=0.5)


def test_health_http_reports_non_json_payload():
    health = MockHealthServer(payload={"not": "used"}).start()
    try:
        payload = BridgeClient.probe_http(health.url, timeout=2.0)
        assert payload == {"not": "used"}

        with pytest.raises(BridgeProtocolError):
            BridgeClient.probe_http(f"{health.base_url}/nope", timeout=2.0)
    finally:
        health.stop()
