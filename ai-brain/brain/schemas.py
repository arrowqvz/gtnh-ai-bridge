"""Pydantic v2 models mirroring ``protocol/schema.json`` (protocol version 1.1.0).

Everything on the wire is camelCase; Python attributes use snake_case and are
serialised back to camelCase via :class:`BridgeModel`.  The module also exposes
the atomic action parameter models required by the architecture contract
(``look_at`` .. ``stop_all`` + the 1.1.0 ``open_inventory`` action) plus small
helpers used by the bridge client, compressor and planner.
"""

from __future__ import annotations

import json
import math
import uuid
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal, Mapping, TypeAlias

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel

# ---------------------------------------------------------------------------
# Enumerations (kept byte-for-byte in sync with protocol/schema.json)
# ---------------------------------------------------------------------------


class PauseReason(str, Enum):
    """``definitions.PauseReason``."""

    NONE = "NONE"
    INITIAL_SAFE_DEFAULT = "INITIAL_SAFE_DEFAULT"
    USER_HOTKEY_F8 = "USER_HOTKEY_F8"
    PLAYER_DIED = "PLAYER_DIED"
    DIMENSION_CHANGED = "DIMENSION_CHANGED"
    WORLD_UNLOADED = "WORLD_UNLOADED"
    DISCONNECTED = "DISCONNECTED"
    API_PAUSED = "API_PAUSED"

    @classmethod
    def from_wire(cls, value: Any, default: "PauseReason | None" = None) -> "PauseReason | None":
        try:
            return cls(str(value))
        except (ValueError, TypeError):
            return default


class ErrorCode(str, Enum):
    """``messages.serverToClientResponse.error.code``."""

    AI_PAUSED = "AI_PAUSED"
    NOT_IN_WORLD = "NOT_IN_WORLD"
    INVALID_REQUEST = "INVALID_REQUEST"
    UNKNOWN_COMMAND = "UNKNOWN_COMMAND"
    ACTION_ABORTED = "ACTION_ABORTED"
    ACTION_TIMEOUT = "ACTION_TIMEOUT"
    OUT_OF_REACH = "OUT_OF_REACH"
    EXECUTION_ERROR = "EXECUTION_ERROR"


class EventName(str, Enum):
    """``messages.serverToClientEvent.event``."""

    MANUAL_OVERRIDE_CHANGED = "MANUAL_OVERRIDE_CHANGED"
    SAFETY_AUTO_PAUSED = "SAFETY_AUTO_PAUSED"
    BRIDGE_HELLO = "BRIDGE_HELLO"
    IN_GAME_TRIGGER = "IN_GAME_TRIGGER"
    CHAT_MESSAGE = "CHAT_MESSAGE"
    WAKEWORD_TRIGGERED = "WAKEWORD_TRIGGERED"


class Command(str, Enum):
    """``messages.clientToServer.cmd``."""

    PING = "ping"
    GET_STATE = "get_state"
    GET_QUESTS = "get_quests"
    GET_RECIPES = "get_recipes"
    GET_INTRO = "get_intro"
    GET_CHAT = "get_chat"
    GET_WAKEWORDS = "get_wakewords"
    MANAGE_WAKEWORDS = "manage_wakewords"
    GET_TRIGGERS = "get_triggers"
    ACK_TRIGGERS = "ack_triggers"
    SET_PAUSED = "set_paused"
    ACTION = "action"


class ActionName(str, Enum):
    """``messages.clientToServer.action`` — the atomic actions (1.4.0)."""

    LOOK_AT = "look_at"
    MOVE_STEP = "move_step"
    SELECT_HOTBAR = "select_hotbar"
    MINE_BLOCK = "mine_block"
    INTERACT_BLOCK = "interact_block"
    USE_ITEM = "use_item"
    WINDOW_CLICK = "window_click"
    WINDOW_CLICK_BATCH = "window_click_batch"
    OPEN_INVENTORY = "open_inventory"
    CLOSE_GUI = "close_gui"
    SCREENSHOT = "screenshot"
    GUI_CLICK = "gui_click"
    ATTACK_ENTITY = "attack_entity"
    QUEST_ACTION = "quest_action"
    SEND_CHAT = "send_chat"
    SET_FLIGHT = "set_flight"
    OC_INPUT = "oc_input"
    STOP_ALL = "stop_all"


class HitType(str, Enum):
    """``definitions.CrosshairInfo.hitType``."""

    MISS = "MISS"
    BLOCK = "BLOCK"
    ENTITY = "ENTITY"


class MoveDirection(str, Enum):
    """Relative walking direction understood by ``move_step``."""

    FORWARD = "forward"
    BACK = "back"
    LEFT = "left"
    RIGHT = "right"
    JUMP = "jump"
    SNEAK = "sneak"
    SPRINT = "sprint"


# ---------------------------------------------------------------------------
# Base model & primitives
# ---------------------------------------------------------------------------

IntVec3: TypeAlias = Annotated[list[int], Field(min_length=3, max_length=3)]
FloatVec3: TypeAlias = Annotated[list[float], Field(min_length=3, max_length=3)]


class BridgeModel(BaseModel):
    """Wire compatible base model: camelCase aliases, tolerant of extra keys."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="ignore",
        validate_default=True,
    )


class ProtocolError(ValueError):
    """Raised when a bridge document does not match the protocol."""


def new_req_id(prefix: str = "ai-") -> str:
    """Return a fresh unique request id."""

    return f"{prefix}{uuid.uuid4().hex}"


# ---------------------------------------------------------------------------
# definitions
# ---------------------------------------------------------------------------


class ItemInfo(BridgeModel):
    """``definitions.ItemInfo`` — supports GT.ToolStats NBT and vanilla damage."""

    slot: int | None = None
    item: str
    meta: int
    count: int
    display_name: str
    damage: int | None = None
    max_damage: int | None = None
    tool_material: str | None = None
    has_nbt: bool = False
    is_food: bool = False
    food_heal: int | None = None
    tool_classes: list[str] = Field(default_factory=list)
    harvest_levels: dict[str, int] = Field(default_factory=dict)
    tinkers_harvest_level: int | None = None
    tinkers_tool_level: int | None = None
    tinkers_tool_xp: int | None = None
    tinkers_broken: bool = False
    tinkers_modifiers: int | None = None
    is_food_container: bool = False
    lunchbag_contents: list[dict[str, Any]] = Field(default_factory=list)
    energy_stored: int | None = None
    max_energy_stored: int | None = None
    is_travel_staff: bool = False

    # -- durability helpers (GT5 ToolStats & vanilla) -------------------

    @property
    def durability_max(self) -> int | None:
        """Maximum durability when this stack exposes any."""

        if self.max_damage is None or self.max_damage <= 0:
            return None
        return self.max_damage

    @property
    def durability_remaining(self) -> int | None:
        """Remaining durability (``maxDamage - damage``) when known."""

        maximum = self.durability_max
        if maximum is None:
            return None
        damage = self.damage or 0
        return max(0, maximum - damage)

    @property
    def durability_percent(self) -> float | None:
        """Remaining durability as a 0..100 percentage when known."""

        maximum = self.durability_max
        remaining = self.durability_remaining
        if maximum is None or remaining is None:
            return None
        return round(100.0 * remaining / maximum, 2)

    @property
    def is_gt_tool(self) -> bool:
        """``True`` when ``GT.ToolStats`` provided a material (GT5 tool)."""

        return bool(self.tool_material)

    @property
    def is_damageable(self) -> bool:
        return self.durability_max is not None

    @property
    def registry_id(self) -> str:
        """``modid:name:meta`` - the compact id used in prompts."""

        return f"{self.item}:{self.meta}"

    @property
    def is_edible(self) -> bool:
        """``True`` for food items (1.1.0 ``isFood`` flag / known food names)."""

        return self.is_food

    def label(self) -> str:
        name = self.display_name or self.item
        return f"{name} ({self.registry_id} x{self.count})"


class BlockInfo(BridgeModel):
    """``definitions.BlockInfo``."""

    block: str
    meta: int
    display_name: str
    pos: IntVec3
    dist: float | None = None
    tier: int | None = None
    tier_name: str | None = None
    is_wood: bool = False
    solid: bool | None = None
    harvest_tool: str | None = None
    harvest_level: int | None = None
    sign_text: list[str] | None = None

    @property
    def tier_label(self) -> str:
        """Human readable tier (falls back to a name derived from ``tier``)."""

        if self.tier_name:
            return self.tier_name
        return {0: "INTERACTIVE", 1: "OTHER", 2: "TERRAIN"}.get(
            self.tier if self.tier is not None else -1, "?"
        )

    @property
    def is_safe_ground(self) -> bool:
        """``True`` only when the bridge explicitly reported a solid block."""

        return self.solid is True


class PlayerInfo(BridgeModel):
    """``definitions.PlayerInfo``."""

    pos: FloatVec3
    motion: FloatVec3 | None = None
    yaw: float
    pitch: float
    health: float
    max_health: float
    food: int
    saturation: float | None = None
    held_slot: int = Field(ge=0, le=8)
    on_ground: bool
    in_water: bool = False
    air: int | None = None
    allow_flying: bool = False
    is_flying: bool = False
    fly_speed: float | None = None
    is_dead: bool = False
    dimension: int
    hurt_time: int = 0
    world_time: int | None = None

    #: 1.7.10 ``player.pos[1]`` is the eye position (feet + 1.62).
    EYE_HEIGHT: ClassVar[float] = 1.62

    @property
    def feet_y(self) -> int:
        """Feet block Y, compensating the 1.62 eye height offset."""

        return int(math.floor(self.pos[1] - self.EYE_HEIGHT))

    @property
    def is_hurt(self) -> bool:
        """``True`` when the client reports a fresh damage tick."""

        return self.hurt_time > 0

    @property
    def day_phase(self) -> str:
        """Day/night phase derived from ``worldTime`` (0..23999)."""

        if self.world_time is None:
            return "UNKNOWN"
        phase = self.world_time % 24000
        if phase < 12000:
            return "DAY"
        if phase < 13000:
            return "DUSK WARNING"
        return "PITCH-BLACK NIGHT DANGER"


class CrosshairInfo(BridgeModel):
    """``definitions.CrosshairInfo``."""

    hit_type: HitType
    pos: IntVec3 | None = None
    side: int | None = Field(default=None, ge=0, le=5)
    block: str | None = None
    meta: int | None = None
    display_name: str | None = None
    entity_name: str | None = None
    entity_id: int | None = None

    @property
    def is_block_hit(self) -> bool:
        return self.hit_type is HitType.BLOCK

    @property
    def is_entity_hit(self) -> bool:
        return self.hit_type is HitType.ENTITY


class ContainerSlot(BridgeModel):
    """One ``openGui.containerSlots`` entry."""

    slot_number: int
    slot_index: int | None = None
    is_player_inventory: bool | None = None
    is_phantom: bool = False
    slot_group: str | None = None
    item: ItemInfo | None = None


class DropInfo(BridgeModel):
    """``definitions.DropInfo`` (1.1.0) — an ``EntityItem`` near the player."""

    entity_id: int
    pos: FloatVec3
    dist: float | None = None
    item: ItemInfo | None = None

    def label(self) -> str:
        if self.item is None:
            return f"drop#{self.entity_id} (unknown item)"
        return self.item.label()


class HostileInfo(BridgeModel):
    """``definitions.HostileInfo`` (1.1.0) — an ``IMob`` near the player."""

    entity_id: int
    name: str
    pos: FloatVec3
    dist: float | None = None
    health: float = 0.0

    def label(self) -> str:
        distance = f" d={self.dist:.1f}" if self.dist is not None else ""
        return f"{self.name} (id={self.entity_id}) hp={self.health:g}{distance}"


class QuestInfo(BridgeModel):
    """``definitions.QuestInfo`` (1.1.0) — one BetterQuesting quest."""

    id: str
    is_complete: bool | None
    is_unlocked: bool | None
    can_claim: bool | None


class QuestProgress(BridgeModel):
    """``definitions.QuestProgress`` (1.1.0) — answer of ``get_quests``.

    Besides the per-quest ``quests`` list, BetterQuesting 3.8.x exports flat
    id collections (``completedIds`` / ``unlockedIds`` / ``claimableIds``) that
    the local quest book reader (:mod:`quest_cli`) uses to diff progress.  They
    are accepted in both camelCase and snake_case form and default to empty
    lists so older bridge builds keep validating.
    """

    available: bool
    quests: list[QuestInfo]
    completed_ids: list[str] = Field(default_factory=list)
    unlocked_ids: list[str] = Field(default_factory=list)
    claimable_ids: list[str] = Field(default_factory=list)
    reason: str | None = None
    mod: str | None = None
    player_uuid: str | None = None
    quest_count: int | None = None
    completed_count: int | None = None
    unlocked_count: int | None = None
    claimable_count: int | None = None
    tick: int | None = None
    paused: bool | None = None
    pause_reason: PauseReason | None = None

    # -- flat-id helpers ------------------------------------------------

    @property
    def completed_set(self) -> set[str]:
        """``completedIds`` as a set (kept verbatim for the caller to normalise)."""

        return set(self.completed_ids)

    @property
    def unlocked_set(self) -> set[str]:
        return set(self.unlocked_ids)

    @property
    def claimable_set(self) -> set[str]:
        return set(self.claimable_ids)


class OpenGuiInfo(BridgeModel):
    """``definitions.OpenGuiInfo``."""

    is_open: bool
    window_id: int | None = None
    gui_class: str | None = None
    screen_class: str | None = None
    gui_meta: dict[str, Any] | None = None
    container_slots: list[ContainerSlot] = Field(default_factory=list)

    @property
    def occupied_slots(self) -> list[ContainerSlot]:
        return [slot for slot in self.container_slots if slot.item is not None]

    @property
    def empty_slot_count(self) -> int:
        return sum(1 for slot in self.container_slots if slot.item is None)

    @property
    def ae2(self) -> dict[str, Any] | None:
        if isinstance(self.gui_meta, dict) and isinstance(self.gui_meta.get("ae2"), dict):
            return self.gui_meta["ae2"]
        return None

    @property
    def oc(self) -> dict[str, Any] | None:
        if isinstance(self.gui_meta, dict) and isinstance(self.gui_meta.get("oc"), dict):
            return self.gui_meta["oc"]
        return None


class InventoryInfo(BridgeModel):
    """``definitions.StateSnapshot.inventory``."""

    cursor_item: ItemInfo | None = None
    held_item: ItemInfo | None = None
    offhand_item: ItemInfo | None = None
    armor: list[ItemInfo | None] = Field(default_factory=list)
    slots: list[ItemInfo] = Field(default_factory=list)


class StateSnapshot(BridgeModel):
    """``definitions.StateSnapshot`` — the full client state."""

    in_world: bool
    tick: int
    paused: bool
    pause_reason: PauseReason
    active_action: str | None = None
    player: PlayerInfo | None = None
    crosshair: CrosshairInfo | None = None
    nearby_blocks: list[BlockInfo] = Field(default_factory=list)
    nearby_blocks_truncated: bool = False
    nearby_blocks_total_found: int | None = None
    nearby_drops: list[DropInfo] = Field(default_factory=list)
    nearby_hostiles: list[HostileInfo] = Field(default_factory=list)
    inventory: InventoryInfo | None = None
    open_gui: OpenGuiInfo | None = None
    pending_trigger_count: int = 0
    latest_trigger: dict[str, Any] | None = None

    # -- convenience accessors ------------------------------------------

    @property
    def cursor_item(self) -> ItemInfo | None:
        return self.inventory.cursor_item if self.inventory else None

    @property
    def player_pos(self) -> list[float] | None:
        return list(self.player.pos) if self.player is not None else None

    @property
    def feet_y(self) -> int | None:
        """Feet block Y (eye position minus the 1.62 offset)."""

        return self.player.feet_y if self.player is not None else None

    @property
    def is_hurt(self) -> bool:
        return bool(self.player and self.player.hurt_time > 0)

    @property
    def has_hostiles(self) -> bool:
        return bool(self.nearby_hostiles)

    @property
    def held_item(self) -> ItemInfo | None:
        if self.inventory is None or self.player is None:
            return None
        held = self.player.held_slot
        for item in self.inventory.slots:
            if item.slot == held:
                return item
        return None

    @property
    def is_active(self) -> bool:
        return self.in_world and not self.paused

    @property
    def gui_open(self) -> bool:
        return bool(self.open_gui and self.open_gui.is_open)

    def find_block(self, pos: list[int] | tuple[int, int, int]) -> BlockInfo | None:
        wanted = list(pos)
        for block in self.nearby_blocks:
            if block.pos == wanted:
                return block
        return None


# ---------------------------------------------------------------------------
# messages
# ---------------------------------------------------------------------------


class BridgeError(BridgeModel):
    """``messages.serverToClientResponse.error``."""

    code: ErrorCode
    message: str = ""


class BridgeRequest(BridgeModel):
    """``messages.clientToServer``."""

    type: Literal["request"] = "request"
    req_id: str
    cmd: Command
    action: ActionName | None = None
    params: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_action_command(self) -> "BridgeRequest":
        if self.cmd is Command.ACTION and self.action is None:
            raise ValueError("action is required when cmd == 'action'")
        if self.action is not None and self.cmd is not Command.ACTION:
            raise ValueError("action is only valid when cmd == 'action'")
        return self


class BridgeResponse(BridgeModel):
    """``messages.serverToClientResponse``."""

    type: Literal["response"] = "response"
    req_id: str
    ok: bool
    paused: bool
    pause_reason: PauseReason
    error: BridgeError | None = None
    data: dict[str, Any] | None = None

    @property
    def error_code(self) -> ErrorCode | None:
        return self.error.code if self.error else None

    @property
    def error_text(self) -> str:
        if self.error is None:
            return ""
        return f"{self.error.code.value}: {self.error.message}"

    def require_ok(self) -> "BridgeResponse":
        """Raise :class:`BridgeRequestRejected` when the bridge refused."""

        if not self.ok:
            raise BridgeRequestRejected(self)
        return self

    def state(self) -> StateSnapshot | None:
        """Parse ``data`` as a :class:`StateSnapshot` when possible."""

        if not self.data:
            return None
        try:
            return StateSnapshot.model_validate(self.data)
        except ValidationError:
            return None


class BridgeRequestRejected(RuntimeError):
    """Bridge answered a request with ``ok = false``."""

    def __init__(self, response: BridgeResponse) -> None:
        self.response = response
        self.code = response.error_code or ErrorCode.EXECUTION_ERROR
        self.message = response.error.message if response.error else "bridge request was rejected"
        super().__init__(f"{self.code.value}: {self.message}")


class BridgeEvent(BridgeModel):
    """``messages.serverToClientEvent`` — pushed asynchronously to every session."""

    type: Literal["event"] = "event"
    event: EventName
    paused: bool
    pause_reason: PauseReason
    detail: str | None = None
    tick: int
    data: dict[str, Any] | None = None

    @property
    def is_pause(self) -> bool:
        return self.paused

    @property
    def is_manual_override(self) -> bool:
        return self.event is EventName.MANUAL_OVERRIDE_CHANGED

    @property
    def is_safety_pause(self) -> bool:
        return self.event is EventName.SAFETY_AUTO_PAUSED

    @property
    def is_hello(self) -> bool:
        return self.event is EventName.BRIDGE_HELLO

    @property
    def is_emergency_takeover(self) -> bool:
        """F8 style emergency takeover (manual override or any safety pause)."""

        return self.paused and (
            self.is_manual_override or self.is_safety_pause or self.pause_reason is PauseReason.USER_HOTKEY_F8
        )


ServerMessage: TypeAlias = BridgeResponse | BridgeEvent


# ---------------------------------------------------------------------------
# Atomic action parameter models (10 actions)
# ---------------------------------------------------------------------------


class ActionParams(BridgeModel):
    """Base class for the ten atomic action payloads."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="allow",
        validate_default=True,
    )

    action: ClassVar[ActionName]

    def to_params(self) -> dict[str, Any]:
        """Serialise to the wire ``params`` object (camelCase, no nulls/defaults)."""

        return self.model_dump(
            mode="json", by_alias=True, exclude_none=True, exclude_defaults=True
        )


class LookAtParams(ActionParams):
    """Turn the head towards a point (or explicit ``yaw``/``pitch``)."""

    action: ClassVar[ActionName] = ActionName.LOOK_AT

    pos: FloatVec3 | None = None
    yaw: float | None = None
    pitch: float | None = Field(default=None, ge=-90.0, le=90.0)
    exact: bool = False

    @model_validator(mode="after")
    def _require_target(self) -> "LookAtParams":
        if self.pos is None and (self.yaw is None or self.pitch is None):
            raise ValueError("look_at requires 'pos' or both 'yaw' and 'pitch'")
        return self


class MoveStepParams(ActionParams):
    """Take a bounded walking step (relative direction or dx/dz vector)."""

    action: ClassVar[ActionName] = ActionName.MOVE_STEP

    direction: MoveDirection | None = None
    dx: float | None = Field(default=None, ge=-10.0, le=10.0)
    dz: float | None = Field(default=None, ge=-10.0, le=10.0)
    ticks: int = Field(default=10, ge=1, le=200)
    sprint: bool = False
    sneak: bool = False
    jump: bool = False

    @model_validator(mode="after")
    def _require_direction(self) -> "MoveStepParams":
        if self.direction is None and self.dx is None and self.dz is None:
            raise ValueError("move_step requires 'direction' or a 'dx'/'dz' vector")
        return self


class SelectHotbarParams(ActionParams):
    """Select one of the nine hotbar slots."""

    action: ClassVar[ActionName] = ActionName.SELECT_HOTBAR

    slot: int = Field(ge=0, le=8)


class MineBlockParams(ActionParams):
    """Mine the block under the crosshair or at ``pos``."""

    action: ClassVar[ActionName] = ActionName.MINE_BLOCK

    pos: IntVec3 | None = None
    max_ticks: int = Field(default=200, ge=1, le=72000)
    expected_block: str | None = None


class InteractBlockParams(ActionParams):
    """Right-click the block under the crosshair or at ``pos``."""

    action: ClassVar[ActionName] = ActionName.INTERACT_BLOCK

    pos: IntVec3 | None = None
    side: int | None = Field(default=None, ge=0, le=5)
    sneak: bool = False


class UseItemParams(ActionParams):
    """Use / hold the currently selected item for a number of ticks."""

    action: ClassVar[ActionName] = ActionName.USE_ITEM

    ticks: int = Field(default=1, ge=1, le=200)
    release: bool = True
    sneak: bool = False


class WindowClickParams(ActionParams):
    """Click one slot inside the currently open container."""

    action: ClassVar[ActionName] = ActionName.WINDOW_CLICK

    slot: int = Field(ge=0, le=200)
    button: int = Field(default=0, ge=0, le=8)
    mode: int = Field(default=0, ge=0, le=6)
    window_id: int | None = None


class WindowClickBatchParams(ActionParams):
    """Perform several container clicks in one atomic action."""

    action: ClassVar[ActionName] = ActionName.WINDOW_CLICK_BATCH

    clicks: list[WindowClickParams] = Field(min_length=1)
    delay_ticks: int = Field(default=1, ge=0, le=20)
    close_when_done: bool = False


class OpenInventoryParams(ActionParams):
    """Open the player inventory (1.1.0 ``open_inventory``)."""

    action: ClassVar[ActionName] = ActionName.OPEN_INVENTORY


class CloseGuiParams(ActionParams):
    """Close the currently open GUI."""

    action: ClassVar[ActionName] = ActionName.CLOSE_GUI

    window_id: int | None = None


class ScreenshotParams(ActionParams):
    """Capture the OpenGL framebuffer to a PNG file (1.2.0 ``screenshot``)."""

    action: ClassVar[ActionName] = ActionName.SCREENSHOT

    output_path: str | None = None
    max_dimension: int = Field(default=1280, ge=160, le=4096)
    max_ticks: int = Field(default=60, ge=1, le=200)


class GuiClickParams(ActionParams):
    """Click pixel/normalized coordinates or press a key inside an open GUI (1.3.0)."""

    action: ClassVar[ActionName] = ActionName.GUI_CLICK

    x: float | None = None
    y: float | None = None
    normalized: bool = False
    button: int = Field(default=0, ge=0, le=2)
    key_code: int | None = None
    key_char: str | None = None

    @model_validator(mode="after")
    def _require_coords_or_key(self) -> "GuiClickParams":
        if self.key_code is None and (self.x is None or self.y is None):
            raise ValueError("gui_click requires 'x' and 'y', or 'keyCode'")
        if self.normalized and (self.x is not None and not (0.0 <= self.x <= 1.0)):
            raise ValueError("normalized x must be within [0..1]")
        if self.normalized and (self.y is not None and not (0.0 <= self.y <= 1.0)):
            raise ValueError("normalized y must be within [0..1]")
        return self


class AttackEntityParams(ActionParams):
    """Aim at and strike a nearby entity or crosshair target (1.3.0)."""

    action: ClassVar[ActionName] = ActionName.ATTACK_ENTITY

    entity_id: int | None = None
    max_range: float = Field(default=4.5, ge=1.0, le=6.0)


class QuestActionParams(ActionParams):
    """Trigger BetterQuesting checkbox, claim or detect packet (1.3.0)."""

    action: ClassVar[ActionName] = ActionName.QUEST_ACTION

    op: Literal["checkbox", "claim", "detect"]
    quest_id: str = Field(min_length=1)
    task_index: int = Field(default=0, ge=0, le=64)


class SendChatParams(ActionParams):
    """Send a controlled chat line or slash command on the client thread (1.3.2)."""

    action: ClassVar[ActionName] = ActionName.SEND_CHAT

    message: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _validate_message(self) -> "SendChatParams":
        trimmed = self.message.strip()
        if not trimmed:
            raise ValueError("send_chat message must not be empty")
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch == "\u00a7" for ch in trimmed):
            raise ValueError("send_chat message contains forbidden control or formatting character")
        self.message = trimmed
        return self


class SetFlightParams(ActionParams):
    """Toggle player flight via vanilla capabilities packet (1.4.0)."""

    action: ClassVar[ActionName] = ActionName.SET_FLIGHT

    flying: bool
    lift_ticks: int | None = Field(default=None, ge=0, le=20)


class OcInputParams(ActionParams):
    """Inject text / Enter / Ctrl+C / key press into an open OpenComputers Screen (1.4.0)."""

    action: ClassVar[ActionName] = ActionName.OC_INPUT

    text: str | None = Field(default=None, max_length=512)
    enter: bool | None = None
    ctrl_c: bool = False
    key_code: int | None = None
    wait_ticks: int = Field(default=5, ge=0, le=100)

    @model_validator(mode="after")
    def _require_any_input(self) -> "OcInputParams":
        has_text = bool(self.text)
        if not has_text and not self.enter and not self.ctrl_c and self.key_code is None:
            raise ValueError("oc_input requires at least one of 'text', 'enter', 'ctrlC', or 'keyCode'")
        return self


class StopAllParams(ActionParams):
    """Cancel everything the bridge is currently doing."""

    action: ClassVar[ActionName] = ActionName.STOP_ALL

    reason: str | None = None
    clear_queue: bool = True


ACTION_PARAM_MODELS: dict[ActionName, type[ActionParams]] = {
    ActionName.LOOK_AT: LookAtParams,
    ActionName.MOVE_STEP: MoveStepParams,
    ActionName.SELECT_HOTBAR: SelectHotbarParams,
    ActionName.MINE_BLOCK: MineBlockParams,
    ActionName.INTERACT_BLOCK: InteractBlockParams,
    ActionName.USE_ITEM: UseItemParams,
    ActionName.WINDOW_CLICK: WindowClickParams,
    ActionName.WINDOW_CLICK_BATCH: WindowClickBatchParams,
    ActionName.OPEN_INVENTORY: OpenInventoryParams,
    ActionName.CLOSE_GUI: CloseGuiParams,
    ActionName.SCREENSHOT: ScreenshotParams,
    ActionName.GUI_CLICK: GuiClickParams,
    ActionName.ATTACK_ENTITY: AttackEntityParams,
    ActionName.QUEST_ACTION: QuestActionParams,
    ActionName.SEND_CHAT: SendChatParams,
    ActionName.SET_FLIGHT: SetFlightParams,
    ActionName.OC_INPUT: OcInputParams,
    ActionName.STOP_ALL: StopAllParams,
}

AnyActionParams: TypeAlias = (
    LookAtParams
    | MoveStepParams
    | SelectHotbarParams
    | MineBlockParams
    | InteractBlockParams
    | UseItemParams
    | WindowClickParams
    | WindowClickBatchParams
    | OpenInventoryParams
    | CloseGuiParams
    | ScreenshotParams
    | GuiClickParams
    | AttackEntityParams
    | QuestActionParams
    | SendChatParams
    | SetFlightParams
    | OcInputParams
    | StopAllParams
)


def coerce_action_name(value: ActionName | str) -> ActionName:
    """Return :class:`ActionName` for *value* or raise a helpful error."""

    if isinstance(value, ActionName):
        return value
    try:
        return ActionName(str(value).strip().lower())
    except ValueError as exc:
        allowed = ", ".join(action.value for action in ActionName)
        raise ValueError(f"unknown action {value!r}; expected one of: {allowed}") from exc


def parse_action_params(
    action: ActionName | str,
    params: ActionParams | Mapping[str, Any] | None = None,
) -> ActionParams:
    """Validate ``params`` for *action* and return its parameter model."""

    action_enum = coerce_action_name(action)
    if isinstance(params, ActionParams):
        if params.action is not action_enum:
            raise ValueError(f"params describe {params.action.value}, not {action_enum.value}")
        return params
    model = ACTION_PARAM_MODELS[action_enum]
    return model.model_validate(dict(params or {}))


def build_action_request(
    req_id: str,
    action: ActionName | str,
    params: ActionParams | Mapping[str, Any] | None = None,
) -> BridgeRequest:
    """Build a fully validated ``action`` request document."""

    action_enum = coerce_action_name(action)
    parsed = parse_action_params(action_enum, params)
    return BridgeRequest(
        req_id=req_id,
        cmd=Command.ACTION,
        action=action_enum,
        params=parsed.to_params(),
    )


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def parse_state_snapshot(data: Mapping[str, Any] | str | bytes) -> StateSnapshot:
    """Validate a state document (from ``get_state`` or ``GET /state``)."""

    payload: Any = data
    if isinstance(data, (str, bytes, bytearray)):
        payload = json.loads(data)
    try:
        return StateSnapshot.model_validate(payload)
    except ValidationError as exc:
        raise ProtocolError(f"invalid StateSnapshot: {exc}") from exc


def parse_server_message(raw: str | bytes | bytearray | Mapping[str, Any]) -> ServerMessage:
    """Parse one server frame.

    Distinguishes asynchronously pushed ``event`` frames (``BRIDGE_HELLO``,
    ``MANUAL_OVERRIDE_CHANGED``, ``SAFETY_AUTO_PAUSED``) from ``response``
    frames that carry a ``reqId``.  Anything else is a protocol error.
    """

    if isinstance(raw, (str, bytes, bytearray)):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"server frame is not valid JSON: {exc}") from exc
    else:
        payload = dict(raw)
    if not isinstance(payload, Mapping):
        raise ProtocolError(f"server frame must be a JSON object, got {type(payload).__name__}")

    message_type = payload.get("type")
    try:
        if message_type == "event":
            return BridgeEvent.model_validate(payload)
        if message_type == "response":
            return BridgeResponse.model_validate(payload)
    except ValidationError as exc:
        raise ProtocolError(f"invalid '{message_type}' frame: {exc}") from exc
    raise ProtocolError(f"unsupported server frame type: {message_type!r}")


__all__ = [
    "ACTION_PARAM_MODELS",
    "ActionName",
    "ActionParams",
    "AnyActionParams",
    "AttackEntityParams",
    "BlockInfo",
    "BridgeError",
    "BridgeEvent",
    "BridgeModel",
    "BridgeRequest",
    "BridgeRequestRejected",
    "BridgeResponse",
    "CloseGuiParams",
    "Command",
    "ContainerSlot",
    "CrosshairInfo",
    "DropInfo",
    "ErrorCode",
    "EventName",
    "GuiClickParams",
    "HitType",
    "HostileInfo",
    "InteractBlockParams",
    "InventoryInfo",
    "ItemInfo",
    "LookAtParams",
    "MineBlockParams",
    "MoveDirection",
    "MoveStepParams",
    "OcInputParams",
    "OpenGuiInfo",
    "OpenInventoryParams",
    "PauseReason",
    "PlayerInfo",
    "ProtocolError",
    "QuestActionParams",
    "QuestInfo",
    "QuestProgress",
    "ScreenshotParams",
    "SelectHotbarParams",
    "SendChatParams",
    "SetFlightParams",
    "StateSnapshot",
    "StopAllParams",
    "UseItemParams",
    "WindowClickBatchParams",
    "WindowClickParams",
    "build_action_request",
    "coerce_action_name",
    "new_req_id",
    "parse_action_params",
    "parse_server_message",
    "parse_state_snapshot",
]
