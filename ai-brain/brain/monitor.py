"""Post-action verification and the closed-loop planner/monitor controller.

Two responsibilities live here:

* :class:`Monitor` compares the state snapshot *before* and *after* an atomic
  action and produces a correction hint when the action had no visible effect
  (or was rejected by the bridge),
* :class:`ClosedLoopBrain` wires :class:`~brain.bridge_client.BridgeClient` and
  the DeepSeek :class:`~brain.planner.Planner` into a loop that

  - suspends immediately on ``AI_PAUSED`` or an F8 / safety event
    (``MANUAL_OVERRIDE_CHANGED`` / ``SAFETY_AUTO_PAUSED``), cancelling any
    in-flight inference,
  - feeds action failures back to the model as a correction,
  - stops after the configured step/retry budget.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .compressor import StateCompressor
from .config import Settings
from .planner import (
    DecisionError,
    DecisionMaker,
    PlannerError,
)
from .schemas import (
    ActionName,
    BridgeRequestRejected,
    BridgeResponse,
    ErrorCode,
    PauseReason,
    StateSnapshot,
    coerce_action_name,
)

LOGGER = logging.getLogger("gtnh_ai_brain.monitor")


# ---------------------------------------------------------------------------
# Verification result
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class VerificationResult:
    """Outcome of a post-action state comparison."""

    ok: bool
    reason: str = ""
    correction: str | None = None
    changed: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "correction": self.correction,
            "changed": list(self.changed),
        }


_CORRECTIONS: dict[ActionName, str] = {
    ActionName.LOOK_AT: "The player's view did not change. Re-check the target coordinates and retry look_at.",
    ActionName.MOVE_STEP: "The player did not move. Check for obstacles, walls or a paused bridge; try fewer ticks or another direction.",
    ActionName.SELECT_HOTBAR: "The selected hotbar slot did not change. Pick a slot in 0..8 that contains an item.",
    ActionName.MINE_BLOCK: "The block is still there. Move closer, look at it first, or raise maxTicks.",
    ActionName.INTERACT_BLOCK: "The interaction did not register. Make sure the crosshair hits the block before interacting.",
    ActionName.USE_ITEM: "Using the item had no visible effect. Check the held item and the target.",
    ActionName.WINDOW_CLICK: "The container slot did not change. Verify slotNumber and that the GUI is still open.",
    ActionName.WINDOW_CLICK_BATCH: "The container clicks did not change anything. Verify the slotNumber list and the open GUI.",
    ActionName.OPEN_INVENTORY: "The player inventory did not open. Retry open_inventory before clicking slots.",
    ActionName.CLOSE_GUI: "The container is still open. Retry close_gui.",
    ActionName.STOP_ALL: "An action is still running. Send stop_all again and re-read the state.",
}

_CODE_CORRECTIONS: dict[ErrorCode, str] = {
    ErrorCode.AI_PAUSED: "The bridge is paused. Do NOT retry the action; wait for the user to press F8 or resume via set_paused.",
    ErrorCode.NOT_IN_WORLD: "No world/player is loaded. Wait and re-read the state before acting.",
    ErrorCode.INVALID_REQUEST: "The bridge rejected the request shape. Fix the action parameters.",
    ErrorCode.UNKNOWN_COMMAND: "The bridge does not know that command. Use one of the documented actions.",
    ErrorCode.ACTION_ABORTED: "The action was aborted (pause or stop_all). Re-read the state before retrying.",
    ErrorCode.ACTION_TIMEOUT: "The action timed out. Prefer a smaller, simpler step and re-check the state.",
    ErrorCode.OUT_OF_REACH: "The target is out of reach (1.7.10 reach is 4.5 blocks). Walk closer or raise the range and retry.",
    ErrorCode.EXECUTION_ERROR: "The client failed to execute the action. Re-read the state and pick a different approach.",
}


def _item_signature(item: Any) -> tuple[Any, ...] | None:
    if item is None:
        return None
    return (
        item.item,
        item.meta,
        item.count,
        item.damage,
        item.max_damage,
        item.tool_material,
    )


def _inventory_signature(snapshot: StateSnapshot) -> tuple[Any, ...]:
    inventory = snapshot.inventory
    if inventory is None:
        return ()
    slots = tuple(sorted((item.slot, _item_signature(item)) for item in inventory.slots))
    return (_item_signature(inventory.cursor_item), slots)


def _gui_signature(snapshot: StateSnapshot) -> tuple[Any, ...]:
    gui = snapshot.open_gui
    if gui is None:
        return ()
    slots = tuple(sorted((slot.slot_number, _item_signature(slot.item)) for slot in gui.container_slots))
    return (gui.is_open, gui.window_id, gui.gui_class, slots)


def _crosshair_signature(snapshot: StateSnapshot) -> tuple[Any, ...]:
    crosshair = snapshot.crosshair
    if crosshair is None:
        return ()
    return (
        crosshair.hit_type.value,
        crosshair.block,
        crosshair.meta,
        tuple(crosshair.pos) if crosshair.pos else None,
        crosshair.entity_id,
    )


def _get_pos(snapshot: StateSnapshot) -> list[float] | None:
    if snapshot.player is None:
        return None
    return list(snapshot.player.pos)


def _distance3(a: Sequence[float] | None, b: Sequence[float] | None) -> float:
    if not a or not b or len(a) < 3 or len(b) < 3:
        return 0.0
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def _target_pos(params: Mapping[str, Any] | None) -> list[int] | None:
    if not params:
        return None
    raw = params.get("pos")
    if raw is None or not isinstance(raw, (list, tuple)) or len(raw) != 3:
        return None
    try:
        return [int(value) for value in raw]
    except (TypeError, ValueError):
        return None


class Monitor:
    """Compares before/after snapshots and derives correction feedback."""

    def __init__(self, *, poll_attempts: int = 2, poll_delay: float = 0.2) -> None:
        self.poll_attempts = max(1, poll_attempts)
        self.poll_delay = max(0.0, poll_delay)

    # -- public API ------------------------------------------------------

    def verify(
        self,
        before: StateSnapshot,
        after: StateSnapshot | None,
        action: ActionName | str | None,
        params: Mapping[str, Any] | None = None,
        response: BridgeResponse | None = None,
    ) -> VerificationResult:
        """Verify that *action* had the expected observable effect."""

        if response is not None and not response.ok:
            return self._from_error(response)

        if after is None:
            return VerificationResult(
                ok=False,
                reason="No post-action state snapshot is available.",
                correction="Read the state again before planning the next action.",
            )

        if not after.in_world:
            return VerificationResult(
                ok=False,
                reason="The world/player disappeared after the action.",
                correction="Stop acting; wait for the world to load again.",
            )

        action_enum = coerce_action_name(action) if action is not None else None
        diff = self._diff(before, after, params)

        if action_enum is None:
            return VerificationResult(ok=True, reason="no action to verify", changed=self._changed(diff))

        if after.paused and action_enum is not ActionName.STOP_ALL:
            return VerificationResult(
                ok=False,
                reason=f"Bridge paused ({after.pause_reason.value}) right after the action.",
                correction=_CODE_CORRECTIONS[ErrorCode.AI_PAUSED],
                changed=self._changed(diff),
            )

        ok, reason = self._expectation(action_enum, before, after, params, diff)
        correction = None if ok else _CORRECTIONS.get(action_enum, "The action had no observable effect.")
        return VerificationResult(ok=ok, reason=reason, correction=correction, changed=self._changed(diff))

    async def verify_after(
        self,
        client: Any,
        before: StateSnapshot,
        action: ActionName | str | None,
        params: Mapping[str, Any] | None = None,
        *,
        response: BridgeResponse | None = None,
        attempts: int | None = None,
        delay: float | None = None,
        timeout: float | None = None,
    ) -> VerificationResult:
        """Poll ``get_state`` a few times, then verify the last snapshot."""

        polls = self.poll_attempts if attempts is None else max(1, attempts)
        pause = self.poll_delay if delay is None else max(0.0, delay)
        result: VerificationResult | None = None
        for attempt in range(polls):
            if attempt:
                await asyncio.sleep(pause)
            try:
                after = await client.get_state(timeout=timeout)
            except BridgeRequestRejected as exc:
                return VerificationResult(
                    ok=False,
                    reason=f"State read was rejected: {exc}",
                    correction=_CODE_CORRECTIONS.get(exc.code, "Re-read the state."),
                )
            except Exception as exc:  # noqa: BLE001 - transport problems
                return VerificationResult(
                    ok=False,
                    reason=f"State read failed: {exc}",
                    correction="Re-read the state before the next action.",
                )
            result = self.verify(before, after, action, params=params, response=response)
            if result.ok:
                return result
        return result or VerificationResult(
            ok=False,
            reason="No state snapshot could be read.",
            correction="Re-read the state before the next action.",
        )

    # -- internals -------------------------------------------------------

    @staticmethod
    def _from_error(response: BridgeResponse) -> VerificationResult:
        code = response.error_code or ErrorCode.EXECUTION_ERROR
        message = response.error.message if response.error else "bridge rejected the action"
        correction = _CODE_CORRECTIONS.get(code, "Re-read the state and adjust the plan.")
        if code is ErrorCode.AI_PAUSED:
            reason = f"Bridge refused the action: {code.value} ({message}); inference must pause."
        else:
            reason = f"Bridge refused the action: {code.value} ({message})."
        return VerificationResult(ok=False, reason=reason, correction=correction)

    @staticmethod
    def _changed(diff: Mapping[str, bool]) -> tuple[str, ...]:
        return tuple(name for name, value in diff.items() if value and name != "any")

    def _diff(
        self,
        before: StateSnapshot,
        after: StateSnapshot,
        params: Mapping[str, Any] | None,
    ) -> dict[str, bool]:
        diff: dict[str, bool] = {}
        diff["tick_advanced"] = after.tick > before.tick

        before_pos, after_pos = _get_pos(before), _get_pos(after)
        diff["pos_changed"] = _distance3(before_pos, after_pos) > 0.05
        if before.player is not None and after.player is not None:
            diff["look_changed"] = (
                abs(after.player.yaw - before.player.yaw) > 0.5
                or abs(after.player.pitch - before.player.pitch) > 0.5
            )
            diff["held_slot_changed"] = after.player.held_slot != before.player.held_slot
            diff["health_changed"] = abs(after.player.health - before.player.health) > 0.01
        else:
            diff["look_changed"] = False
            diff["held_slot_changed"] = False
            diff["health_changed"] = False

        before_cursor = _item_signature(before.cursor_item)
        after_cursor = _item_signature(after.cursor_item)
        diff["cursor_changed"] = before_cursor != after_cursor
        diff["inventory_changed"] = _inventory_signature(before) != _inventory_signature(after)
        diff["gui_opened"] = (not before.gui_open) and after.gui_open
        diff["gui_closed"] = before.gui_open and (not after.gui_open)
        diff["gui_changed"] = _gui_signature(before) != _gui_signature(after)
        diff["container_changed"] = self._container_signature(before) != self._container_signature(after)
        diff["crosshair_changed"] = _crosshair_signature(before) != _crosshair_signature(after)

        before_blocks = {(block.block, tuple(block.pos)) for block in before.nearby_blocks}
        after_blocks = {(block.block, tuple(block.pos)) for block in after.nearby_blocks}
        diff["nearby_changed"] = before_blocks != after_blocks

        target = _target_pos(params)
        if target is not None:
            before_block = before.find_block(target)
            after_block = after.find_block(target)
            diff["target_block_gone"] = before_block is not None and after_block is None
            diff["target_block_changed"] = (
                before_block is not None
                and after_block is not None
                and (before_block.block, before_block.meta) != (after_block.block, after_block.meta)
            )
        else:
            diff["target_block_gone"] = False
            diff["target_block_changed"] = False

        diff["active_action_finished"] = (
            before.active_action is not None and after.active_action is None
        )
        diff["any"] = any(value for name, value in diff.items() if name != "any")
        return diff

    @staticmethod
    def _container_signature(snapshot: StateSnapshot) -> tuple[Any, ...]:
        gui = snapshot.open_gui
        if gui is None:
            return ()
        return tuple(sorted((slot.slot_number, _item_signature(slot.item)) for slot in gui.container_slots))

    @staticmethod
    def _expectation(
        action: ActionName,
        before: StateSnapshot,
        after: StateSnapshot,
        params: Mapping[str, Any] | None,
        diff: Mapping[str, bool],
    ) -> tuple[bool, str]:
        if action is ActionName.LOOK_AT:
            ok = diff["look_changed"] or diff["crosshair_changed"]
            return ok, "view/crosshair updated" if ok else "the view did not change"

        if action is ActionName.MOVE_STEP:
            ok = diff["pos_changed"]
            return ok, "player moved" if ok else "the player did not move"

        if action is ActionName.SELECT_HOTBAR:
            wanted = params.get("slot") if params else None
            if wanted is not None and after.player is not None:
                ok = after.player.held_slot == int(wanted)
                return ok, f"held slot is {after.player.held_slot}" if ok else f"expected hotbar slot {wanted}"
            return diff["held_slot_changed"], "hotbar slot changed" if diff["held_slot_changed"] else "hotbar slot unchanged"

        if action is ActionName.MINE_BLOCK:
            ok = (
                diff["target_block_gone"]
                or diff["target_block_changed"]
                or diff["nearby_changed"]
                or diff["inventory_changed"]
                or diff["crosshair_changed"]
            )
            return ok, "block removed/inventory changed" if ok else "the block is still present"

        if action is ActionName.INTERACT_BLOCK:
            ok = diff["gui_opened"] or diff["gui_changed"] or diff["inventory_changed"] or diff["nearby_changed"]
            return ok, "interaction had an effect" if ok else "the interaction had no visible effect"

        if action is ActionName.USE_ITEM:
            ok = (
                diff["inventory_changed"]
                or diff["look_changed"]
                or diff["pos_changed"]
                or diff["health_changed"]
                or diff["cursor_changed"]
            )
            return ok, "item use had an effect" if ok else "item use had no visible effect"

        if action in (ActionName.WINDOW_CLICK, ActionName.WINDOW_CLICK_BATCH):
            ok = diff["container_changed"] or diff["cursor_changed"] or diff["inventory_changed"] or diff["gui_closed"]
            return ok, "container changed" if ok else "the container did not change"

        if action is ActionName.OPEN_INVENTORY:
            ok = diff["gui_opened"] or diff["gui_changed"] or diff["container_changed"]
            return ok, "inventory opened" if ok else "the player inventory did not open"

        if action is ActionName.CLOSE_GUI:
            ok = not after.gui_open
            return ok, "GUI closed" if ok else "the GUI is still open"

        if action is ActionName.STOP_ALL:
            ok = after.active_action is None
            return ok, "nothing is running" if ok else f"still running: {after.active_action}"

        return diff["any"], "state changed" if diff["any"] else "no observable change"


# ---------------------------------------------------------------------------
# Loop scaffolding
# ---------------------------------------------------------------------------


class PauseGate:
    """Async gate that blocks the reasoning loop while the bridge is paused."""

    def __init__(self) -> None:
        self._active = asyncio.Event()
        self._active.set()
        self._pause = asyncio.Event()
        self._reason: str | None = None

    @property
    def paused(self) -> bool:
        return not self._active.is_set()

    @property
    def reason(self) -> str | None:
        return self._reason

    def suspend(self, reason: str | None = None) -> None:
        self._reason = reason or "paused"
        self._active.clear()
        self._pause.set()

    def resume(self) -> None:
        self._reason = None
        self._active.set()
        self._pause.clear()

    async def wait_active(self) -> None:
        await self._active.wait()

    async def wait_pause(self) -> None:
        await self._pause.wait()


@dataclass(slots=True)
class LoopReport:
    """Outcome of one closed-loop run."""

    goal: str | None = None
    steps: int = 0
    api_calls: int = 0
    finished: bool = False
    stop_reason: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    pauses: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "steps": self.steps,
            "api_calls": self.api_calls,
            "finished": self.finished,
            "stop_reason": self.stop_reason,
            "actions": list(self.actions),
            "pauses": list(self.pauses),
            "errors": list(self.errors),
        }


class ClosedLoopBrain:
    """Planner -> bridge action -> monitor -> correction loop."""

    def __init__(
        self,
        client: Any,
        planner: DecisionMaker,
        monitor: Monitor | None = None,
        *,
        compressor: StateCompressor | None = None,
        settings: Settings | None = None,
        interval_seconds: float = 0.35,
        max_steps: int = 25,
        max_retries: int = 3,
        logger: logging.Logger | None = None,
    ) -> None:
        self.client = client
        self.planner = planner
        self.monitor = monitor or Monitor()
        self.compressor = compressor or StateCompressor()
        self.settings = settings
        self.interval_seconds = interval_seconds
        self.max_steps = max_steps
        self.max_retries = max_retries
        self.logger = logger or LOGGER

        self.gate = PauseGate()
        self.history: list[str] = []
        self.feedback: str | None = None
        self.report = LoopReport()

        self._running = False
        self._stop_requested = False
        self._unsubscribe: Callable[[], None] | None = None

    # -- lifecycle -------------------------------------------------------

    async def run(self, goal: str | None = None) -> LoopReport:
        """Run until the planner stops, the budget is exhausted or a pause blocks."""

        if self._running:
            raise RuntimeError("ClosedLoopBrain is already running")
        self._running = True
        self._stop_requested = False
        self.gate.resume()
        self.feedback = None
        self.history.clear()
        report = LoopReport(goal=goal)
        retries = 0
        self._unsubscribe = self.client.add_event_listener(self._on_event)
        if getattr(self.client, "paused", False):
            reason = self._bridge_pause_reason()
            self.gate.suspend(reason)
            report.pauses.append(reason)
        try:
            while not self._stop_requested and report.steps < self.max_steps:
                await self.gate.wait_active()
                if self._stop_requested:
                    break
                if getattr(self.client, "paused", False):
                    self._suspend(self._bridge_pause_reason(), report)
                    continue

                try:
                    snapshot = await self.client.get_state()
                except BridgeRequestRejected as exc:
                    if exc.code is ErrorCode.AI_PAUSED:
                        self._suspend(f"AI_PAUSED ({exc.message})", report)
                        continue
                    report.errors.append(str(exc))
                    self.feedback = f"Reading the world state failed: {exc}"
                    retries += 1
                    if retries >= self.max_retries:
                        report.stop_reason = "state read kept failing"
                        break
                    await asyncio.sleep(self.interval_seconds)
                    continue
                except Exception as exc:  # noqa: BLE001 - transport errors
                    report.errors.append(str(exc))
                    report.stop_reason = f"bridge error: {exc}"
                    break

                if not snapshot.in_world:
                    report.stop_reason = "no world loaded"
                    break
                if snapshot.paused:
                    self._suspend(f"{snapshot.pause_reason.value}", report)
                    continue
                if self.gate.paused:
                    continue

                try:
                    decision = await self._decide_with_pause(snapshot, goal, report)
                except (DecisionError, PlannerError) as exc:
                    self.feedback = f"Your previous reply was unusable: {exc}"
                    report.errors.append(self.feedback)
                    retries += 1
                    if retries >= self.max_retries:
                        report.stop_reason = "planner kept failing"
                        break
                    await asyncio.sleep(self.interval_seconds)
                    continue

                if decision is None:
                    report.pauses.append("inference interrupted by pause")
                    continue
                if decision.stop or decision.goal_achieved:
                    report.finished = True
                    report.stop_reason = f"planner finished: {decision.reasoning or 'goal reached'}"
                    break
                if decision.action is None:
                    self.feedback = f"No action selected: {decision.reasoning}"
                    retries += 1
                    if retries >= self.max_retries:
                        report.stop_reason = "planner proposed no action"
                        break
                    await asyncio.sleep(self.interval_seconds)
                    continue

                report.steps += 1
                entry: dict[str, Any] = {
                    "step": report.steps,
                    "action": decision.action.value,
                    "params": decision.params,
                    "reasoning": decision.reasoning,
                }
                self.logger.info(
                    "step %d: %s %s", report.steps, decision.action.value, decision.params
                )
                try:
                    response = await self.client.send_action(decision.action, decision.params)
                except BridgeRequestRejected as exc:  # pragma: no cover - defensive
                    response = exc.response
                except Exception as exc:  # noqa: BLE001 - transport errors
                    report.errors.append(str(exc))
                    report.stop_reason = f"bridge error: {exc}"
                    break

                result = await self._verify(decision, snapshot, response)
                entry["ok"] = bool(response.ok and result.ok)
                entry["verification"] = result.reason
                report.actions.append(entry)

                if response.ok and result.ok:
                    self.feedback = None
                    retries = 0
                else:
                    feedback = f"Previous action {decision.summary()} failed: {result.reason}"
                    if result.correction:
                        feedback += f" {result.correction}"
                    self.feedback = feedback
                    report.errors.append(feedback)
                    retries += 1
                    if retries >= self.max_retries:
                        report.stop_reason = "too many consecutive failures"
                        break

                self.history.append(self._history_line(decision, result, response))
                if len(self.history) > 20:
                    del self.history[:-20]
                await asyncio.sleep(self.interval_seconds)
        finally:
            if self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None
            self._running = False

        if not report.stop_reason:
            report.stop_reason = "stop requested" if self._stop_requested else "max steps reached"
        self.report = report
        return report

    def request_stop(self, reason: str = "stop requested") -> None:
        """Ask the loop to stop and unblock a suspended gate."""

        self._stop_requested = True
        self.gate.resume()
        self.logger.info("closed loop stop requested: %s", reason)

    def suspend(self, reason: str = "manual pause") -> None:
        self.gate.suspend(reason)

    def resume(self) -> None:
        self.gate.resume()

    # -- internals -------------------------------------------------------

    def _on_event(self, event: Any) -> None:
        if event.paused:
            reason = f"{event.event.value}:{event.pause_reason.value}"
            if event.detail:
                reason = f"{reason} ({event.detail})"
            self.gate.suspend(reason)
            self.logger.info("reasoning loop suspended: %s", reason)
        else:
            self.gate.resume()
            self.logger.info("reasoning loop resumed (%s)", event.event.value)

    def _bridge_pause_reason(self) -> str:
        reason = getattr(self.client, "pause_reason", PauseReason.INITIAL_SAFE_DEFAULT)
        return reason.value if isinstance(reason, PauseReason) else str(reason)

    def _suspend(self, reason: str, report: LoopReport) -> None:
        self.gate.suspend(reason)
        report.pauses.append(reason)
        self.logger.info("reasoning loop suspended: %s", reason)

    async def _decide_with_pause(
        self,
        snapshot: StateSnapshot,
        goal: str | None,
        report: LoopReport,
    ) -> Any:
        """Run inference, but cancel it as soon as a pause lands."""

        if self.gate.paused:
            return None
        decide_task = asyncio.create_task(
            self.planner.decide(
                snapshot,
                goal=goal,
                feedback=self.feedback,
                history=list(self.history),
            ),
            name="gtnh-brain-decide",
        )
        pause_task = asyncio.create_task(self.gate.wait_pause(), name="gtnh-brain-pause")
        try:
            done, _ = await asyncio.wait(
                {decide_task, pause_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if decide_task in done:
                report.api_calls += 1
                return decide_task.result()
            decide_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await decide_task
            return None
        finally:
            pause_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pause_task

    async def _verify(
        self,
        decision: Any,
        before: StateSnapshot,
        response: BridgeResponse,
    ) -> VerificationResult:
        try:
            return await self.monitor.verify_after(
                self.client,
                before,
                decision.action,
                decision.params,
                response=response,
            )
        except Exception as exc:  # noqa: BLE001 - verification must never kill the loop
            return VerificationResult(
                ok=False,
                reason=f"verification failed: {exc}",
                correction="Re-read the state and continue carefully.",
            )

    @staticmethod
    def _history_line(decision: Any, result: VerificationResult, response: BridgeResponse) -> str:
        status = "ok" if response.ok and result.ok else "failed"
        return f"{decision.summary()} -> {status} ({result.reason})"


__all__ = [
    "ClosedLoopBrain",
    "LoopReport",
    "Monitor",
    "PauseGate",
    "VerificationResult",
]
