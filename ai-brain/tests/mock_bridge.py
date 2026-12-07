"""In-process fake of the Java ``LocalNettyServer`` for protocol tests.

The fake speaks exactly what ``WsProtocolHandler`` speaks:

* a ``BRIDGE_HELLO`` event is pushed immediately after the handshake,
* requests are answered with camelCase ``response`` documents correlated by
  ``reqId``,
* ``MANUAL_OVERRIDE_CHANGED`` / ``SAFETY_AUTO_PAUSED`` events can be pushed at
  any time,
* the state document mutates the way the real client mod would for the simple
  actions used in the tests.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

try:  # websockets >= 13
    from websockets.asyncio.server import serve as _serve
except ImportError:  # pragma: no cover - older websockets
    from websockets.server import serve as _serve  # type: ignore[no-redef]

from websockets.exceptions import ConnectionClosed

from brain.samples import (
    action_ok_response,
    error_response,
    hello_event,
    sample_state_dict,
    set_paused_response,
)
from brain.schemas import BridgeEvent, PauseReason


class MockBridgeServer:
    """Minimal loopback bridge used by the client/loop tests."""

    def __init__(
        self,
        *,
        paused: bool = False,
        reason: PauseReason = PauseReason.NONE,
        tick: int = 1234,
        start_state: dict[str, Any] | None = None,
    ) -> None:
        self.paused = bool(paused)
        self.reason = reason if isinstance(reason, PauseReason) else PauseReason(str(reason))
        self.tick = tick
        self.state = sample_state_dict() if start_state is None else start_state
        self.received: list[dict[str, Any]] = []
        self.connections = 0
        self.delay = 0.0
        self.silent = False
        self.fail_next_action: tuple[str, str] | None = None
        self._server: Any = None
        self._clients: list[Any] = []

    # -- lifecycle -------------------------------------------------------

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("server is not running")
        return int(self._server.sockets[0].getsockname()[1])

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    @property
    def http_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> "MockBridgeServer":
        self._server = await _serve(self._handle, "127.0.0.1", 0, max_size=None)
        return self

    async def stop(self) -> None:
        for client in list(self._clients):
            try:
                await client.close()
            except Exception:  # noqa: BLE001 - best effort
                pass
        self._clients.clear()
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:  # noqa: BLE001 - best effort
                pass
            self._server = None

    # -- server side -----------------------------------------------------

    async def _handle(self, ws: Any) -> None:
        self._clients.append(ws)
        self.connections += 1
        try:
            await ws.send(json.dumps(hello_event(paused=self.paused, reason=self.reason)))
            async for raw in ws:
                if isinstance(raw, (bytes, bytearray)):
                    raw = raw.decode("utf-8", errors="replace")
                payload = json.loads(raw)
                self.received.append(payload)
                if self.delay:
                    await asyncio.sleep(self.delay)
                if self.silent:
                    continue
                response = self._respond(payload)
                if response is not None:
                    await ws.send(json.dumps(response))
        except ConnectionClosed:
            pass
        except Exception:  # noqa: BLE001 - client disconnected mid-frame
            pass
        finally:
            if ws in self._clients:
                self._clients.remove(ws)

    async def push_event(self, event: dict[str, Any] | BridgeEvent) -> None:
        """Push an event frame to the connected client (like ``broadcastEvent``)."""

        if isinstance(event, BridgeEvent):
            payload = event.model_dump(mode="json", by_alias=True, exclude_none=True)
        else:
            payload = dict(event)
        self.paused = bool(payload.get("paused", self.paused))
        reason = payload.get("pauseReason")
        if reason is not None:
            self.reason = PauseReason(str(reason))
        tick = payload.get("tick")
        if isinstance(tick, int):
            self.tick = tick
        for client in list(self._clients):
            try:
                await client.send(json.dumps(payload))
            except Exception:  # noqa: BLE001 - best effort
                pass

    # -- protocol --------------------------------------------------------

    def _state_document(self) -> dict[str, Any]:
        data = json.loads(json.dumps(self.state))
        data["tick"] = self.tick
        data["paused"] = self.paused
        data["pauseReason"] = self.reason.value
        return data

    def _base_response(self, req_id: str, *, ok: bool = True) -> dict[str, Any]:
        return {
            "type": "response",
            "reqId": req_id,
            "ok": ok,
            "paused": self.paused,
            "pauseReason": self.reason.value,
        }

    def _respond(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        cmd = payload.get("cmd")
        req_id = str(payload.get("reqId", ""))

        if cmd == "ping":
            response = self._base_response(req_id)
            response["data"] = {
                "tick": self.tick,
                "inWorld": True,
                "paused": self.paused,
                "pauseReason": self.reason.value,
                "activeAction": None,
                "pendingRequests": 0,
            }
            return response

        if cmd == "get_state":
            response = self._base_response(req_id)
            response["data"] = self._state_document()
            return response

        if cmd == "get_quests":
            response = self._base_response(req_id)
            response["data"] = {
                "available": True,
                "mod": "betterquesting",
                "playerUuid": "00000000-0000-0000-0000-000000000001",
                "questCount": 2,
                "completedCount": 1,
                "unlockedCount": 2,
                "claimableCount": 1,
                "tick": self.tick,
                "paused": self.paused,
                "pauseReason": self.reason.value,
                "quests": [
                    {"id": "first_quest", "isComplete": True, "isUnlocked": True, "canClaim": True},
                    {"id": "second_quest", "isComplete": False, "isUnlocked": True, "canClaim": False},
                ],
            }
            return response

        if cmd == "get_recipes":
            params = payload.get("params") or {}
            q = str(params.get("query", ""))
            response = self._base_response(req_id)
            response["data"] = {
                "available": True,
                "source": "nei",
                "query": q,
                "mode": str(params.get("mode", "crafting")),
                "matchedItems": [{"item": "minecraft:chest", "meta": 0, "count": 1, "displayName": "Chest"}],
                "recipeCount": 1 if q else 0,
                "recipes": [] if not q else [
                    {
                        "handlerName": "Shaped Crafting",
                        "handlerId": "codechicken.nei.recipe.ShapedRecipeHandler",
                        "recipeIndex": 0,
                        "isCraftingTable": True,
                        "outputs": [{"item": "minecraft:chest", "meta": 0, "count": 1, "displayName": "Chest"}],
                        "ingredients": [{"item": "minecraft:planks", "meta": 0, "count": 1, "displayName": "Oak Wood Planks", "gridSlot": 1}],
                        "others": [],
                        "gridSpec": "1=minecraft:planks:0,2=minecraft:planks:0,3=minecraft:planks:0,4=minecraft:planks:0,6=minecraft:planks:0,7=minecraft:planks:0,8=minecraft:planks:0,9=minecraft:planks:0",
                    }
                ],
                "tick": self.tick,
                "paused": self.paused,
                "pauseReason": self.reason.value,
            }
            return response

        if cmd == "set_paused":
            wanted = bool((payload.get("params") or {}).get("paused"))
            if wanted:
                self.paused = True
                self.reason = PauseReason.API_PAUSED
            else:
                self.paused = False
                self.reason = PauseReason.NONE
            return set_paused_response(req_id, self.paused, self.reason)

        if cmd == "action":
            return self._action(payload)

        if cmd == "get_intro":
            return {
                "type": "response",
                "reqId": req_id,
                "ok": True,
                "paused": self.paused,
                "pauseReason": self.reason.value,
                "data": {"mod": "gtnhaibridge", "version": "1.4.0", "wakewords": ["@ai", "gtnhai"]},
            }

        if cmd == "get_chat":
            return {
                "type": "response",
                "reqId": req_id,
                "ok": True,
                "paused": self.paused,
                "pauseReason": self.reason.value,
                "data": {"count": 0, "latestId": 0, "wakewords": ["@ai", "gtnhai"], "messages": []},
            }

        if cmd in ("get_wakewords", "manage_wakewords"):
            return {
                "type": "response",
                "reqId": req_id,
                "ok": True,
                "paused": self.paused,
                "pauseReason": self.reason.value,
                "data": {"count": 2, "wakewords": ["@ai", "gtnhai"]},
            }

        return error_response(
            req_id,
            "UNKNOWN_COMMAND",
            f"unknown cmd: {cmd}",
            paused=self.paused,
            reason=self.reason,
        )

    def _action(self, payload: dict[str, Any]) -> dict[str, Any]:
        req_id = str(payload.get("reqId", ""))
        action = str(payload.get("action", ""))
        params = payload.get("params") or {}

        if self.fail_next_action is not None:
            code, message = self.fail_next_action
            self.fail_next_action = None
            self.paused = True
            self.reason = PauseReason.API_PAUSED
            return error_response(req_id, code, message, paused=True, reason=self.reason)

        if self.paused:
            return error_response(
                req_id,
                "AI_PAUSED",
                f"bridge is paused ({self.reason.value}); press F8 to take over",
                paused=True,
                reason=self.reason,
            )

        data = self._apply_action(action, params)
        self.tick += 1
        if action == "stop_all":
            return {
                "type": "response",
                "reqId": req_id,
                "ok": True,
                "paused": self.paused,
                "pauseReason": self.reason.value,
                "data": {"stopped": True},
            }
        response = action_ok_response(req_id)
        response["data"] = data
        return response

    def _apply_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        player = self.state.get("player") or {}
        if action == "look_at":
            if "yaw" in params:
                player["yaw"] = float(params["yaw"])
            if "pitch" in params:
                player["pitch"] = float(params["pitch"])
            if "pos" in params and len(params["pos"]) == 3:
                player["yaw"] = float(player.get("yaw", 0.0)) + 15.0
            return {"completed": True}

        if action == "move_step":
            position = list(player.get("pos", [0.0, 64.0, 0.0]))
            position[0] = float(position[0]) + 0.6
            player["pos"] = position
            return {"completed": True}

        if action == "select_hotbar":
            player["heldSlot"] = int(params.get("slot", 0))
            return {"heldSlot": player["heldSlot"]}

        if action == "mine_block":
            target = params.get("pos")
            if target is not None:
                self.state["nearbyBlocks"] = [
                    block
                    for block in self.state.get("nearbyBlocks", [])
                    if list(block.get("pos", [])) != list(target)
                ]
                self.state["crosshair"] = {"hitType": "MISS"}
            return {"mined": True}

        if action == "interact_block":
            gui = self.state.setdefault(
                "openGui",
                {"isOpen": False, "windowId": None, "guiClass": None, "containerSlots": []},
            )
            if gui.get("isOpen"):
                gui["isOpen"] = False
                gui["windowId"] = None
                gui["guiClass"] = None
                gui["containerSlots"] = []
            else:
                gui["isOpen"] = True
                gui["windowId"] = 0
                gui["guiClass"] = "net.minecraft.client.gui.inventory.GuiCrafting"
                gui["containerSlots"] = [{"slotNumber": 0, "item": None}]
            return {"interacted": True}

        if action == "use_item":
            slots = (self.state.get("inventory") or {}).get("slots") or []
            for item in slots:
                if item.get("slot") == player.get("heldSlot") and int(item.get("count", 0)) > 1:
                    item["count"] = int(item["count"]) - 1
                    break
            return {"used": True}

        if action in ("window_click", "window_click_batch"):
            if action == "window_click_batch":
                clicks = params.get("clicks") or [{}]
                params = clicks[0] if clicks else {}
            gui = self.state.get("openGui") or {}
            if gui.get("isOpen"):
                cursor = (self.state.get("inventory") or {}).get("cursorItem")
                gui.setdefault("containerSlots", []).append(
                    {"slotNumber": int(params.get("slot", 0)), "item": cursor}
                )
                self.state["inventory"]["cursorItem"] = None
            return {"clicked": True}

        if action == "close_gui":
            gui = self.state.get("openGui") or {}
            gui["isOpen"] = False
            gui["windowId"] = None
            gui["guiClass"] = None
            gui["containerSlots"] = []
            self.state["openGui"] = gui
            return {"closed": True}

        if action == "stop_all":
            return {"stopped": True}

        return {"completed": True}


class MockHealthServer:
    """Tiny HTTP server for the ``GET /health`` + ``GET /quests`` probe tests."""

    def __init__(
        self,
        payload: dict[str, Any] | None = None,
        quests: dict[str, Any] | None = None,
    ) -> None:
        self.payload = payload or {
            "status": "ok",
            "mod": "gtnhaibridge",
            "paused": True,
            "pauseReason": "INITIAL_SAFE_DEFAULT",
            "tick": 42,
            "wsClients": 1,
        }
        self.quests = quests or {
            "available": True,
            "questCount": 1,
            "quests": [
                {"id": "first_quest", "isComplete": False, "isUnlocked": True, "canClaim": False}
            ],
        }
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        if self._server is None:
            raise RuntimeError("health server is not running")
        return f"{self.base_url}/health"

    @property
    def quests_url(self) -> str:
        if self._server is None:
            raise RuntimeError("health server is not running")
        return f"{self.base_url}/quests"

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("health server is not running")
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> "MockHealthServer":
        payload = self.payload
        quests = self.quests

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - stdlib naming
                if self.path == "/health":
                    document = payload
                elif self.path == "/quests":
                    document = quests
                else:
                    self.send_error(404)
                    return
                body = json.dumps(document).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=UTF-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:  # pragma: no cover - silence
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
