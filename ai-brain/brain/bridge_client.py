"""Async WebSocket client for the loopback GTNH bridge (``ws://127.0.0.1:17710/ws``).

The client owns a background receive coroutine that is started *before* the
first request is sent, because ``WsProtocolHandler`` pushes a ``BRIDGE_HELLO``
event frame immediately after the WebSocket handshake — that frame must never
be mistaken for the answer to a ``reqId`` request.

Frame handling rules (see ``protocol/schema.json``):

* ``"type": "event"`` frames (``BRIDGE_HELLO``, ``MANUAL_OVERRIDE_CHANGED``,
  ``SAFETY_AUTO_PAUSED``) update the local ``paused`` / ``pauseReason`` mirror
  and are dispatched to event listeners,
* ``"type": "response"`` frames are matched to the waiting future by ``reqId``,
* anything else is logged and ignored instead of killing the receive loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Mapping

try:  # websockets >= 13 ships the modern asyncio implementation
    from websockets.asyncio.client import connect as _ws_connect
except ImportError:  # pragma: no cover - older websockets
    from websockets.client import connect as _ws_connect  # type: ignore[no-redef]

from websockets.exceptions import ConnectionClosed

from .config import (
    DEFAULT_BRIDGE_HTTP_URL,
    DEFAULT_BRIDGE_WS_URL,
    Settings,
)
from .schemas import (
    ActionName,
    ActionParams,
    BridgeEvent,
    BridgeRequest,
    BridgeRequestRejected,
    BridgeResponse,
    Command,
    EventName,
    PauseReason,
    ProtocolError,
    StateSnapshot,
    build_action_request,
    new_req_id,
    parse_server_message,
    parse_state_snapshot,
)

LOGGER = logging.getLogger("gtnh_ai_brain.bridge")

EventCallback = Callable[[BridgeEvent], Any]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class BridgeError(RuntimeError):
    """Base class for all bridge client failures."""


class BridgeConnectionError(BridgeError):
    """The loopback bridge is unreachable or the socket was closed."""


class BridgeTimeout(BridgeError):
    """The bridge did not answer a request in time."""


class BridgeProtocolError(BridgeError):
    """The bridge sent an unparseable frame or malformed HTTP document."""


# ---------------------------------------------------------------------------
# Telemetry
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class BridgeStats:
    """Lightweight counters exposed for diagnostics/self-check."""

    connection_opens: int = 0
    connection_closes: int = 0
    requests_sent: int = 0
    responses_received: int = 0
    events_received: int = 0
    frames_ignored: int = 0
    timeouts: int = 0
    orphan_responses: int = 0
    manual_overrides: int = 0
    safety_pauses: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "connection_opens": self.connection_opens,
            "connection_closes": self.connection_closes,
            "requests_sent": self.requests_sent,
            "responses_received": self.responses_received,
            "events_received": self.events_received,
            "frames_ignored": self.frames_ignored,
            "timeouts": self.timeouts,
            "orphan_responses": self.orphan_responses,
            "manual_overrides": self.manual_overrides,
            "safety_pauses": self.safety_pauses,
        }


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class BridgeClient:
    """Async request/response + event client for the GTNH bridge."""

    def __init__(
        self,
        ws_url: str | None = None,
        http_url: str | None = None,
        *,
        connect_timeout: float = 5.0,
        request_timeout: float = 20.0,
        hello_timeout: float = 5.0,
        max_message_bytes: int = 4 * 1024 * 1024,
        logger: logging.Logger | None = None,
    ) -> None:
        self.ws_url = ws_url or DEFAULT_BRIDGE_WS_URL
        self.http_url = (http_url or DEFAULT_BRIDGE_HTTP_URL).rstrip("/")
        self.connect_timeout = connect_timeout
        self.request_timeout = request_timeout
        self.hello_timeout = hello_timeout
        self.max_message_bytes = max_message_bytes
        self.logger = logger or LOGGER

        self.stats = BridgeStats()

        self._ws: Any = None
        self._recv_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[BridgeResponse]] = {}
        self._listeners: list[EventCallback] = []
        self._event_log: deque[BridgeEvent] = deque(maxlen=128)
        self._send_lock = asyncio.Lock()

        self._connected = False
        self._paused = True
        self._pause_reason = PauseReason.INITIAL_SAFE_DEFAULT
        self._last_tick = 0
        self._last_event: BridgeEvent | None = None
        self._hello_event: BridgeEvent | None = None
        self._hello_received = asyncio.Event()
        self._resumed = asyncio.Event()
        self._recv_exception: BaseException | None = None

    # -- construction ----------------------------------------------------

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> "BridgeClient":
        """Build a client configured by :class:`brain.config.Settings`."""

        kwargs.setdefault("request_timeout", settings.action_timeout_seconds)
        return cls(
            ws_url=settings.bridge_ws_url,
            http_url=settings.bridge_http_url,
            **kwargs,
        )

    # -- state -----------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def paused(self) -> bool:
        """Mirror of the authoritative pause flag maintained by the bridge."""

        return self._paused

    @property
    def pause_reason(self) -> PauseReason:
        return self._pause_reason

    @property
    def last_tick(self) -> int:
        return self._last_tick

    @property
    def last_event(self) -> BridgeEvent | None:
        return self._last_event

    @property
    def hello(self) -> BridgeEvent | None:
        return self._hello_event

    @property
    def hello_received(self) -> bool:
        return self._hello_received.is_set()

    @property
    def events(self) -> tuple[BridgeEvent, ...]:
        return tuple(self._event_log)

    @property
    def pending_requests(self) -> int:
        return len(self._pending)

    @property
    def health_url(self) -> str:
        return f"{self.http_url}/health"

    @property
    def state_url(self) -> str:
        return f"{self.http_url}/state"

    @property
    def quests_url(self) -> str:
        return f"{self.http_url}/quests"

    @property
    def recipes_url(self) -> str:
        return f"{self.http_url}/recipes"

    @property
    def intro_url(self) -> str:
        return f"{self.http_url}/intro"

    @property
    def chat_url(self) -> str:
        return f"{self.http_url}/chat"

    @property
    def wakewords_url(self) -> str:
        return f"{self.http_url}/wakewords"

    @property
    def screenshot_url(self) -> str:
        return f"{self.http_url}/screenshot"

    # -- listeners -------------------------------------------------------

    def add_event_listener(self, listener: EventCallback, *, replay_hello: bool = False) -> Callable[[], None]:
        """Register *listener*; returns an unsubscribe callable.

        Listeners may be regular callables or coroutine functions. Exceptions
        raised by a listener never break the receive loop.
        """

        if listener not in self._listeners:
            self._listeners.append(listener)
        if replay_hello and self._hello_event is not None:
            self._invoke_listener(listener, self._hello_event)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def remove_event_listener(self, listener: EventCallback) -> None:
        with contextlib.suppress(ValueError):
            self._listeners.remove(listener)

    # -- connection lifecycle --------------------------------------------

    async def connect(self, *, wait_for_hello: bool = True) -> BridgeEvent | None:
        """Open the WebSocket and start the background receive loop."""

        if self._connected:
            return self._hello_event
        self._hello_received.clear()
        self._hello_event = None
        self._resumed.clear()
        try:
            self._ws = await _ws_connect(
                self.ws_url,
                open_timeout=self.connect_timeout,
                max_size=self.max_message_bytes,
                ping_interval=20.0,
                ping_timeout=20.0,
            )
        except Exception as exc:  # noqa: BLE001 - surface a typed error
            self._ws = None
            raise BridgeConnectionError(f"cannot connect to the bridge at {self.ws_url}: {exc}") from exc

        self._connected = True
        self.stats.connection_opens += 1
        self._recv_task = asyncio.create_task(self._recv_loop(), name="gtnh-bridge-recv")
        if wait_for_hello:
            try:
                await asyncio.wait_for(self._hello_received.wait(), timeout=self.hello_timeout)
            except asyncio.TimeoutError:
                self.logger.warning(
                    "no BRIDGE_HELLO from %s within %.1fs; continuing without handshake",
                    self.ws_url,
                    self.hello_timeout,
                )
        return self._hello_event

    async def close(self) -> None:
        """Close the socket and release all pending requests."""

        self._connected = False
        ws, self._ws = self._ws, None
        if ws is not None:
            with contextlib.suppress(Exception):
                await ws.close()
        task, self._recv_task = self._recv_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.stats.connection_closes += 1
        self._fail_pending(BridgeConnectionError("bridge client was closed"))

    async def __aenter__(self) -> "BridgeClient":
        await self.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    # -- receiving -------------------------------------------------------

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:  # pragma: no cover - defensive
            return
        try:
            async for raw in ws:
                self.handle_frame(raw)
        except ConnectionClosed as exc:
            self.logger.info("bridge socket closed: %s", exc)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep diagnostics
            self._recv_exception = exc
            self.logger.exception("bridge receive loop failed")
        finally:
            self._connected = False
            self._fail_pending(
                BridgeConnectionError(f"bridge connection to {self.ws_url} was closed")
            )

    def handle_frame(self, raw: str | bytes | Mapping[str, Any]) -> BridgeResponse | BridgeEvent | None:
        """Parse and dispatch one server frame (also used directly by tests)."""

        try:
            message = parse_server_message(raw)
        except (ProtocolError, ValueError) as exc:
            self.stats.frames_ignored += 1
            self.logger.warning("ignoring malformed bridge frame: %s", exc)
            return None

        if isinstance(message, BridgeEvent):
            self._handle_event(message)
        else:
            self._handle_response(message)
        return message

    def _handle_event(self, event: BridgeEvent) -> None:
        self.stats.events_received += 1
        self._last_event = event
        self._event_log.append(event)
        self._apply_state(event.paused, event.pause_reason, event.tick)

        if event.event is EventName.BRIDGE_HELLO:
            self._hello_event = event
            self._hello_received.set()
        elif event.event is EventName.MANUAL_OVERRIDE_CHANGED:
            self.stats.manual_overrides += 1
        elif event.event is EventName.SAFETY_AUTO_PAUSED:
            self.stats.safety_pauses += 1

        self._dispatch_event(event)

    def _handle_response(self, response: BridgeResponse) -> None:
        self.stats.responses_received += 1
        self._apply_state(response.paused, response.pause_reason, None)
        future = self._pending.pop(response.req_id, None)
        if future is None:
            self.stats.orphan_responses += 1
            self.logger.debug("response for unknown reqId %r", response.req_id)
            return
        if not future.done():
            future.set_result(response)

    def _apply_state(self, paused: bool, reason: PauseReason, tick: int | None) -> None:
        self._paused = bool(paused)
        self._pause_reason = reason
        if tick is not None and tick >= 0:
            self._last_tick = int(tick)
        if self._paused:
            self._resumed.clear()
        else:
            self._resumed.set()

    def _dispatch_event(self, event: BridgeEvent) -> None:
        for listener in list(self._listeners):
            self._invoke_listener(listener, event)

    def _invoke_listener(self, listener: EventCallback, event: BridgeEvent) -> None:
        try:
            result = listener(event)
        except Exception:  # noqa: BLE001 - listener bugs must not kill the loop
            self.logger.exception("bridge event listener %r failed", listener)
            return
        if inspect.isawaitable(result):
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:  # pragma: no cover - no loop available
                self.logger.warning("cannot await async bridge listener outside an event loop")
                with contextlib.suppress(Exception):
                    result.close()  # type: ignore[attr-defined]
                return
            loop.create_task(self._await_listener(result, listener))

    async def _await_listener(self, awaitable: Any, listener: EventCallback) -> None:
        try:
            await awaitable
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            self.logger.exception("async bridge listener %r failed", listener)

    def _fail_pending(self, error: BridgeError) -> None:
        pending = list(self._pending.items())
        self._pending.clear()
        for _req_id, future in pending:
            if not future.done():
                future.set_exception(error)
                # Mark the exception retrieved even if the caller went away.
                future.add_done_callback(self._consume_exception)

    @staticmethod
    def _consume_exception(future: asyncio.Future[Any]) -> None:
        with contextlib.suppress(Exception, asyncio.CancelledError):
            future.exception()

    # -- requests --------------------------------------------------------

    async def request(
        self,
        cmd: Command | str,
        *,
        action: ActionName | str | None = None,
        params: ActionParams | Mapping[str, Any] | None = None,
        req_id: str | None = None,
        timeout: float | None = None,
    ) -> BridgeResponse:
        """Send one protocol request and await its correlated response."""

        if not self._connected or self._ws is None:
            raise BridgeConnectionError("bridge client is not connected")

        command = cmd if isinstance(cmd, Command) else Command(str(cmd))
        if command is Command.ACTION:
            request = build_action_request(req_id or new_req_id(), action, params)  # type: ignore[arg-type]
        else:
            if action is not None:
                raise ValueError(f"'action' is only valid with cmd='action', not {command.value!r}")
            request = BridgeRequest(req_id=req_id or new_req_id(), cmd=command, params=params)

        future: asyncio.Future[BridgeResponse] = asyncio.get_running_loop().create_future()
        self._pending[request.req_id] = future
        payload = request.model_dump_json(by_alias=True, exclude_none=True)
        wait_seconds = self.request_timeout if timeout is None else timeout
        try:
            async with self._send_lock:
                await self._ws.send(payload)
            self.stats.requests_sent += 1
            return await asyncio.wait_for(future, timeout=wait_seconds)
        except asyncio.TimeoutError as exc:
            self.stats.timeouts += 1
            raise BridgeTimeout(
                f"bridge did not answer {command.value} ({request.req_id}) within {wait_seconds:.1f}s"
            ) from exc
        finally:
            self._pending.pop(request.req_id, None)

    async def ping(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``ping`` — liveness probe returning the ``data`` document."""

        response = await self.request(Command.PING, timeout=timeout)
        response.require_ok()
        return response.data or {}

    async def get_state(
        self,
        *,
        radius: int | None = None,
        y_radius: int | None = None,
        max_blocks: int | None = None,
        only_wood: bool | None = None,
        block_filter: str | None = None,
        ore_quota: int | None = None,
        timeout: float | None = None,
    ) -> StateSnapshot:
        """``get_state`` — full validated :class:`StateSnapshot`.

        ``radius`` / ``y_radius`` (wire: ``yRadius``, 1.3.2) / ``max_blocks`` (wire:
        ``maxBlocks``) / ``only_wood`` (wire: ``onlyWood``, 1.2.0) / ``block_filter``
        (wire: ``blockFilter``, 1.3.0) / ``ore_quota`` (wire: ``oreQuota``, 1.3.0) are
        only sent when specified so the client mod keeps its configured defaults otherwise.
        """

        params: dict[str, Any] = {}
        if radius is not None:
            params["radius"] = int(radius)
        if y_radius is not None:
            params["yRadius"] = int(y_radius)
        if max_blocks is not None:
            params["maxBlocks"] = int(max_blocks)
        if only_wood is not None:
            params["onlyWood"] = bool(only_wood)
        if block_filter is not None:
            params["blockFilter"] = str(block_filter)
        if ore_quota is not None:
            params["oreQuota"] = int(ore_quota)
        response = await self.request(
            Command.GET_STATE, params=params or None, timeout=timeout
        )
        response.require_ok()
        snapshot = parse_state_snapshot(response.data or {})
        self._apply_state(snapshot.paused, snapshot.pause_reason, snapshot.tick)
        return snapshot

    async def get_state_response(
        self,
        *,
        radius: int | None = None,
        y_radius: int | None = None,
        max_blocks: int | None = None,
        only_wood: bool | None = None,
        block_filter: str | None = None,
        ore_quota: int | None = None,
        timeout: float | None = None,
    ) -> BridgeResponse:
        """``get_state`` without validation, e.g. to inspect a rejected answer."""

        params: dict[str, Any] = {}
        if radius is not None:
            params["radius"] = int(radius)
        if y_radius is not None:
            params["yRadius"] = int(y_radius)
        if max_blocks is not None:
            params["maxBlocks"] = int(max_blocks)
        if only_wood is not None:
            params["onlyWood"] = bool(only_wood)
        if block_filter is not None:
            params["blockFilter"] = str(block_filter)
        if ore_quota is not None:
            params["oreQuota"] = int(ore_quota)
        return await self.request(Command.GET_STATE, params=params or None, timeout=timeout)

    async def get_quests(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``get_quests`` (1.1.0) — BetterQuesting progress over the WebSocket."""

        response = await self.request(Command.GET_QUESTS, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def get_recipes(
        self,
        query: str,
        *,
        meta: int | None = None,
        mode: str = "crafting",
        handler: str | None = None,
        max_recipes: int = 8,
        max_items: int = 5,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """``get_recipes`` (1.3.2) — read-only NEI / crafting recipe lookup (works while paused)."""

        params: dict[str, Any] = {
            "query": str(query),
            "mode": str(mode),
            "maxRecipes": int(max_recipes),
            "maxItems": int(max_items),
        }
        if meta is not None:
            params["meta"] = int(meta)
        if handler:
            params["handler"] = str(handler)
        response = await self.request(Command.GET_RECIPES, params=params, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def get_intro(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``get_intro`` (1.4.0) — built-in self-describing Intro document (works while paused)."""

        response = await self.request(Command.GET_INTRO, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def get_chat(
        self,
        *,
        since_id: int | None = None,
        limit: int = 30,
        wakewords_only: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """``get_chat`` (1.4.0) — poll recent received client chat messages (works while paused)."""

        params: dict[str, Any] = {"limit": int(limit)}
        if since_id is not None:
            params["sinceId"] = int(since_id)
        if wakewords_only:
            params["wakewordsOnly"] = True
        response = await self.request(Command.GET_CHAT, params=params, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def get_wakewords(self, *, timeout: float | None = None) -> dict[str, Any]:
        """``get_wakewords`` (1.4.0) — list configured client wakewords (works while paused)."""

        response = await self.request(Command.GET_WAKEWORDS, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def manage_wakewords(
        self,
        op: str,
        word: str | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """``manage_wakewords`` (1.4.0) — add, remove, or list client wakewords (works while paused)."""

        params: dict[str, Any] = {"op": str(op)}
        if word is not None:
            params["word"] = str(word)
        response = await self.request(Command.MANAGE_WAKEWORDS, params=params, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def get_triggers(self, *, ack: bool = False, timeout: float | None = None) -> dict[str, Any]:
        """``get_triggers`` (1.3.0) — queued in-game ``/ai`` instructions."""

        params = {"ack": True} if ack else None
        response = await self.request(Command.GET_TRIGGERS, params=params, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def ack_triggers(self, *, up_to_id: int | None = None, timeout: float | None = None) -> dict[str, Any]:
        """``ack_triggers`` (1.3.0) — clear acknowledged in-game ``/ai`` instructions."""

        params = {"upToId": int(up_to_id)} if up_to_id is not None else None
        response = await self.request(Command.ACK_TRIGGERS, params=params, timeout=timeout)
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def set_paused(self, paused: bool, *, timeout: float | None = None) -> dict[str, Any]:
        """``set_paused`` — authoritative pause flag change."""

        response = await self.request(
            Command.SET_PAUSED, params={"paused": bool(paused)}, timeout=timeout
        )
        response.require_ok()
        self._apply_state(response.paused, response.pause_reason, None)
        return response.data or {}

    async def send_action(
        self,
        action: ActionName | str,
        params: ActionParams | Mapping[str, Any] | None = None,
        *,
        preempt: bool = False,
        timeout: float | None = None,
    ) -> BridgeResponse:
        """``action`` — returns the response even when the bridge rejected it.

        ``preempt=True`` marks the request so the client mod first cancels any
        orphaned in-flight action.  Compound CLI skills use it to guarantee a
        clean slate before issuing their own atomic steps.
        """

        if preempt:
            if isinstance(params, ActionParams):
                payload: dict[str, Any] = dict(params.to_params())
            else:
                payload = dict(params or {})
            payload["preempt"] = True
            params = payload
        return await self.request(Command.ACTION, action=action, params=params, timeout=timeout)

    async def stop_all(self, *, timeout: float | None = None) -> BridgeResponse:
        """Safety valve: cancel every queued/active bridge action."""

        return await self.send_action(ActionName.STOP_ALL, {}, timeout=timeout)

    async def screenshot(
        self,
        *,
        output_path: str | None = None,
        max_dimension: int | None = None,
        timeout: float | None = None,
    ) -> BridgeResponse:
        """``screenshot`` (1.2.0) — capture the OpenGL framebuffer to a PNG file."""

        params: dict[str, Any] = {}
        if output_path is not None:
            params["outputPath"] = str(output_path)
        if max_dimension is not None:
            params["maxDimension"] = int(max_dimension)
        return await self.send_action(
            ActionName.SCREENSHOT, params, preempt=False, timeout=timeout
        )

    # -- pause helpers ---------------------------------------------------

    async def wait_until_resumed(self, timeout: float | None = None) -> bool:
        """Wait until the bridge is active again; ``False`` on timeout."""

        if not self._paused:
            return True
        try:
            await asyncio.wait_for(self._resumed.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return True

    # -- HTTP ------------------------------------------------------------

    def health(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Blocking ``GET /health`` probe; use :meth:`health_async` in a loop."""

        return self.probe_http(self.health_url, timeout=self.connect_timeout if timeout is None else timeout)

    async def health_async(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Non-blocking wrapper around the health probe."""

        return await asyncio.to_thread(self.health, timeout=timeout)

    @staticmethod
    def probe_http(url: str, *, timeout: float = 5.0) -> dict[str, Any]:
        """Fetch a JSON document from the bridge HTTP surface."""

        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - loopback only
                raw = response.read().decode("utf-8", errors="replace")
                status = getattr(response, "status", 200)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise BridgeProtocolError(f"HTTP {exc.code} from {url}: {body}") from exc
        except Exception as exc:  # noqa: BLE001 - wrap all transport errors
            raise BridgeConnectionError(f"cannot reach {url}: {exc}") from exc
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise BridgeProtocolError(f"{url} did not return JSON (HTTP {status}): {raw[:200]!r}") from exc
        if not isinstance(payload, dict):
            raise BridgeProtocolError(f"{url} returned {type(payload).__name__}, expected a JSON object")
        return payload

    @staticmethod
    def quests_http(url: str, timeout: float = 5.0) -> dict[str, Any]:
        """``GET /quests`` (1.1.0) — *url* may be the base URL or the endpoint."""

        endpoint = url.rstrip("/")
        if not endpoint.endswith("/quests"):
            endpoint = f"{endpoint}/quests"
        return BridgeClient.probe_http(endpoint, timeout=timeout)

    def get_quests_http(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Blocking variant of :meth:`quests_http` using the configured base URL."""

        return self.quests_http(self.http_url, timeout=5.0 if timeout is None else timeout)


__all__ = [
    "BridgeClient",
    "BridgeConnectionError",
    "BridgeError",
    "BridgeProtocolError",
    "BridgeRequestRejected",
    "BridgeStats",
    "BridgeTimeout",
    "EventCallback",
]
