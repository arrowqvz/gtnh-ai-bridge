"""DeepSeek planner: turns a compressed state snapshot into one atomic action.

The planner is deliberately strict: the model must answer with a single JSON
object, the action name must be one of the ten protocol actions and the params
must validate against the matching Pydantic model from :mod:`brain.schemas`.
Anything else raises :class:`DecisionError` whose message is fed back to the
model as a correction on the next round.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping, Protocol, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .compressor import StateCompressor
from .config import Settings, load_settings
from .schemas import (
    ACTION_PARAM_MODELS,
    ActionName,
    CloseGuiParams,
    InteractBlockParams,
    LookAtParams,
    SelectHotbarParams,
    StateSnapshot,
    parse_action_params,
)

LOGGER = logging.getLogger("gtnh_ai_brain.planner")

#: Wire style parameter examples injected into the system prompt.
ACTION_PARAM_EXAMPLES: dict[ActionName, dict[str, Any]] = {
    ActionName.LOOK_AT: {"pos": [12, 64, -4]},
    ActionName.MOVE_STEP: {"direction": "forward", "ticks": 10},
    ActionName.SELECT_HOTBAR: {"slot": 3},
    ActionName.MINE_BLOCK: {"pos": [11, 64, -4], "maxTicks": 200},
    ActionName.INTERACT_BLOCK: {"pos": [11, 64, -4], "side": 2},
    ActionName.USE_ITEM: {"ticks": 2},
    ActionName.WINDOW_CLICK: {"slot": 1, "button": 0, "mode": 0},
    ActionName.WINDOW_CLICK_BATCH: {"clicks": [{"slot": 1, "button": 0}], "delayTicks": 1},
    ActionName.OPEN_INVENTORY: {},
    ActionName.CLOSE_GUI: {},
    ActionName.SCREENSHOT: {"maxDimension": 1280},
    ActionName.GUI_CLICK: {"x": 0.5, "y": 0.5, "normalized": True},
    ActionName.ATTACK_ENTITY: {"maxRange": 4.0},
    ActionName.QUEST_ACTION: {"op": "claim", "questId": "AAAAAAAAAAAAAAAAAAAAAA=="},
    ActionName.SEND_CHAT: {"message": "/home"},
    ActionName.SET_FLIGHT: {"flying": True},
    ActionName.OC_INPUT: {"text": "ls", "enter": True},
    ActionName.STOP_ALL: {},
}

SYSTEM_PROMPT = """You are the decision layer of a Minecraft 1.7.10 GTNH (GregTech New Horizons) client takeover system.
A Java client mod exposes an atomic action bridge; you receive a compressed state snapshot and must pick exactly ONE atomic action.

Reply with a single JSON object and nothing else (no markdown, no prose):
{"action": "<action name or null>", "params": {...}, "reasoning": "<one short sentence>", "say": "<optional short chat text>", "stop": false, "goal_achieved": false}

Available actions and their params:
- look_at: {"pos": [x, y, z]} or {"yaw": <degrees>, "pitch": <degrees>}
- move_step: {"direction": "forward|back|left|right|jump|sneak|sprint", "ticks": 1-200} or {"dx": 1.0, "dz": 0.0, "ticks": 10}
- select_hotbar: {"slot": 0-8}
- mine_block: {"pos": [x, y, z], "maxTicks": 1-72000} (omit pos to mine the crosshair target)
- interact_block: {"pos": [x, y, z], "side": 0-5} (omit pos to right-click the crosshair target)
- use_item: {"ticks": 1-200}
- window_click: {"slot": <container slotNumber>, "button": 0-8, "mode": 0-6}
- window_click_batch: {"clicks": [{"slot": .., "button": ..}], "delayTicks": 0-20, "closeWhenDone": false}
- open_inventory: {} (open the 2x2 player crafting inventory: 0 = output, 1..4 = grid, 9..35 = main inv, 36..44 = hotbar)
- close_gui: {} 
- stop_all: {"reason": "..."}

Hard rules:
1. Emit exactly one action per reply. If nothing should be done, use "action": null and explain in reasoning.
2. The state header shows PAUSED/ACTIVE. Never plan mutating actions for a PAUSED state.
3. If the "Cursor item" section is not empty, put the item down first: window_click on an empty slot (or close_gui) before world actions.
4. Watch the held GT tool: below ~15% remaining durability, switch to another hotbar slot or stop.
5. Prefer interactive blocks (crafting table, chest, GT machine) over terrain; terrain blocks in the merged line are almost never useful targets.
6. If the crosshair reports MISS, look_at the target before mining/interacting.
7. Only use coordinates that appear in the snapshot. Keep params minimal and valid.
8. When the goal is complete, impossible, or unsafe, set "stop": true and explain in reasoning.
"""

_HISTORY_LIMIT = 10


# ---------------------------------------------------------------------------
# Decision model & errors
# ---------------------------------------------------------------------------


class PlanDecision(BaseModel):
    """One planner decision."""

    model_config = ConfigDict(extra="ignore")

    action: ActionName | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    reasoning: str = ""
    say: str | None = None
    stop: bool = False
    goal_achieved: bool = False

    def summary(self) -> str:
        if self.action is None:
            return "no action"
        return f"{self.action.value} {json.dumps(self.params, sort_keys=True)}"


class PlannerError(RuntimeError):
    """The DeepSeek call failed (network, quota, empty answer)."""


class DecisionError(ValueError):
    """The model answered with an unusable decision; message is the correction."""


class DecisionMaker(Protocol):
    """Anything that can turn a snapshot into a :class:`PlanDecision`."""

    async def decide(
        self,
        snapshot: StateSnapshot,
        goal: str | None = None,
        feedback: str | None = None,
        history: Sequence[str] | None = None,
    ) -> PlanDecision: ...


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------


class Planner:
    """DeepSeek backed planner (:class:`AsyncOpenAI`, ``deepseek-chat``)."""

    def __init__(
        self,
        settings: Settings | None = None,
        client: Any | None = None,
        *,
        model: str | None = None,
        compressor: StateCompressor | None = None,
        temperature: float = 0.2,
        max_tokens: int = 900,
        system_prompt: str = SYSTEM_PROMPT,
        timeout_seconds: float | None = None,
    ) -> None:
        self.settings = settings or load_settings()
        self._client = client
        self.model = model or self.settings.deepseek_model
        self.compressor = compressor or StateCompressor()
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.system_prompt = system_prompt
        self.timeout_seconds = timeout_seconds or self.settings.deepseek_timeout_seconds
        self.last_raw_response: str | None = None
        self.calls = 0

    # -- client ----------------------------------------------------------

    @property
    def client(self) -> Any:
        """Lazily build the ``AsyncOpenAI`` client pointed at DeepSeek."""

        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(
                api_key=self.settings.require_api_key(),
                base_url=self.settings.deepseek_base_url,
                timeout=self.timeout_seconds,
            )
        return self._client

    # -- prompt ----------------------------------------------------------

    def build_messages(
        self,
        snapshot: StateSnapshot,
        goal: str | None = None,
        feedback: str | None = None,
        history: Sequence[str] | None = None,
    ) -> list[dict[str, str]]:
        """Build the chat messages sent to DeepSeek."""

        messages: list[dict[str, str]] = [{"role": "system", "content": self.system_prompt}]
        if history:
            recent = list(history)[-_HISTORY_LIMIT:]
            messages.append(
                {
                    "role": "user",
                    "content": "## Recent steps\n" + "\n".join(f"- {line}" for line in recent),
                }
            )
        user_parts = [self.compressor.compress(snapshot, goal=goal)]
        if feedback:
            user_parts.append("## Feedback from the previous step\n" + str(feedback).strip())
        user_parts.append('Reply with one JSON object now.')
        messages.append({"role": "user", "content": "\n\n".join(user_parts)})
        return messages

    # -- API -------------------------------------------------------------

    async def complete(self, messages: Sequence[Mapping[str, str]]) -> str:
        """Call ``chat.completions`` and return the raw assistant text."""

        client = self.client
        self.calls += 1
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        try:
            response = await client.chat.completions.create(
                response_format={"type": "json_object"}, **kwargs
            )
        except TypeError:
            # Some OpenAI compatible gateways reject response_format.
            response = await client.chat.completions.create(**kwargs)

        choices = getattr(response, "choices", None) or []
        if not choices:
            raise PlannerError("DeepSeek returned no choices")
        content = getattr(getattr(choices[0], "message", None), "content", None)
        if not content:
            raise PlannerError("DeepSeek returned an empty assistant message")
        self.last_raw_response = str(content)
        return str(content)

    async def decide(
        self,
        snapshot: StateSnapshot,
        goal: str | None = None,
        feedback: str | None = None,
        history: Sequence[str] | None = None,
    ) -> PlanDecision:
        """Ask DeepSeek for the next action and validate it strictly."""

        messages = self.build_messages(snapshot, goal=goal, feedback=feedback, history=history)
        try:
            raw = await self.complete(messages)
        except PlannerError:
            raise
        except Exception as exc:  # noqa: BLE001 - SDK/network errors
            raise PlannerError(f"DeepSeek request failed: {exc}") from exc
        return self.parse_decision(raw)

    # -- validation ------------------------------------------------------

    @staticmethod
    def parse_decision(raw: str) -> PlanDecision:
        """Parse + validate the model answer, raising :class:`DecisionError`."""

        text = (raw or "").strip()
        text = _strip_code_fence(text)
        if not text:
            raise DecisionError("The reply was empty; answer with a single JSON object.")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DecisionError(
                f"The reply was not valid JSON ({exc.msg}). Answer with exactly one JSON object."
            ) from exc
        if not isinstance(payload, dict):
            raise DecisionError(
                f"The reply was a JSON {type(payload).__name__}, expected a JSON object."
            )
        try:
            decision = PlanDecision.model_validate(payload)
        except ValidationError as exc:
            raise DecisionError(f"Invalid decision JSON: {exc}. Fix the fields and retry.") from exc

        if decision.action is None:
            return decision.model_copy(update={"params": {}})

        example = ACTION_PARAM_EXAMPLES.get(decision.action, {})
        try:
            params_model = parse_action_params(decision.action, decision.params)
        except (ValidationError, ValueError) as exc:
            raise DecisionError(
                f"Invalid params for action '{decision.action.value}': {exc}. "
                f"Expected something like {json.dumps(example)}."
            ) from exc
        return decision.model_copy(update={"params": params_model.to_params()})

    @staticmethod
    def action_catalog() -> dict[str, dict[str, Any]]:
        """Metadata about the ten actions, used by ``--check`` and docs."""

        return {
            action.value: {
                "model": ACTION_PARAM_MODELS[action].__name__,
                "example": ACTION_PARAM_EXAMPLES.get(action, {}),
            }
            for action in ActionName
        }


# ---------------------------------------------------------------------------
# Offline fallback planner
# ---------------------------------------------------------------------------


class HeuristicPlanner:
    """Deterministic planner used for ``--dry-run`` and offline tests."""

    def __init__(self, compressor: StateCompressor | None = None) -> None:
        self.compressor = compressor or StateCompressor()

    async def decide(
        self,
        snapshot: StateSnapshot,
        goal: str | None = None,
        feedback: str | None = None,
        history: Sequence[str] | None = None,
    ) -> PlanDecision:
        if not snapshot.in_world:
            return PlanDecision(reasoning="no world is loaded", stop=True)
        if snapshot.paused:
            return PlanDecision(
                reasoning=f"bridge paused ({snapshot.pause_reason.value}); waiting for takeover"
            )

        cursor = snapshot.cursor_item
        if cursor is not None:
            if snapshot.gui_open:
                return PlanDecision(
                    action=ActionName.CLOSE_GUI,
                    params=CloseGuiParams(
                        window_id=snapshot.open_gui.window_id if snapshot.open_gui else None
                    ).to_params(),
                    reasoning="cursor carries an item; close the GUI to put it down",
                )
            return PlanDecision(reasoning="cursor carries an item but no GUI is open")

        if snapshot.gui_open:
            return PlanDecision(
                action=ActionName.CLOSE_GUI,
                params=CloseGuiParams(
                    window_id=snapshot.open_gui.window_id if snapshot.open_gui else None
                ).to_params(),
                reasoning="close the open container before continuing",
            )

        held = snapshot.held_item
        if held is not None and held.durability_percent is not None and held.durability_percent <= 15.0:
            return PlanDecision(
                reasoning=f"held tool is worn ({held.durability_percent:.1f}% left); ask for a new tool",
                stop=True,
            )

        crosshair = snapshot.crosshair
        if crosshair is not None and crosshair.is_block_hit and crosshair.pos is not None:
            return PlanDecision(
                action=ActionName.INTERACT_BLOCK,
                params=InteractBlockParams(pos=crosshair.pos, side=crosshair.side).to_params(),
                reasoning="interact with the block under the crosshair",
            )

        from .compressor import BlockKind, classify_block

        interactive = [
            block for block in snapshot.nearby_blocks if classify_block(block) is BlockKind.INTERACTIVE
        ]
        if interactive:
            target = min(
                interactive, key=lambda block: block.dist if block.dist is not None else float("inf")
            )
            return PlanDecision(
                action=ActionName.LOOK_AT,
                params=LookAtParams(pos=[float(value) for value in target.pos]).to_params(),
                reasoning=f"look at the nearest interactive block ({target.block})",
            )

        if snapshot.player is not None and snapshot.player.held_slot != 0:
            return PlanDecision(
                action=ActionName.SELECT_HOTBAR,
                params=SelectHotbarParams(slot=0).to_params(),
                reasoning="no obvious target; select the first hotbar slot",
            )

        return PlanDecision(action=None, reasoning="nothing useful to do")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _strip_code_fence(text: str) -> str:
    """Remove ```json fences and any prose around the JSON object."""

    match = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if match:
        text = match.group(1).strip()
    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    return text.strip()


__all__ = [
    "ACTION_PARAM_EXAMPLES",
    "DecisionError",
    "DecisionMaker",
    "HeuristicPlanner",
    "PlanDecision",
    "Planner",
    "PlannerError",
    "SYSTEM_PROMPT",
]
