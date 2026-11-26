"""Planner, monitor and closed-loop controller tests (offline, fake DeepSeek)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from brain.config import ConfigError, Settings, find_workspace_root
from brain.monitor import ClosedLoopBrain, Monitor, PauseGate, VerificationResult
from brain.planner import (
    DecisionError,
    HeuristicPlanner,
    PlanDecision,
    Planner,
    PlannerError,
)
from brain.samples import (
    action_ok_response,
    error_response,
    manual_override_event,
    sample_not_in_world_dict,
    sample_paused_state_dict,
    sample_state,
    sample_state_dict,
)
from brain.schemas import (
    ActionName,
    BridgeEvent,
    BridgeRequestRejected,
    BridgeResponse,
    ErrorCode,
    EventName,
    PauseReason,
    StateSnapshot,
)
from tests.helpers import deep_copy_json, run_async

PROJECT_ROOT = find_workspace_root()


def make_settings(**overrides) -> Settings:
    values = {
        "workspace_root": PROJECT_ROOT,
        "deepseek_api_key": "sk-test-1234567890",
        "deepseek_base_url": "https://api.deepseek.com",
        "deepseek_model": "deepseek-chat",
    }
    values.update(overrides)
    return Settings(**values)


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=reply))]
        )


class FakeOpenAI:
    def __init__(self, replies):
        self.chat = SimpleNamespace(completions=FakeCompletions(replies))


def state_from(payload: dict) -> StateSnapshot:
    return StateSnapshot.model_validate(payload)


# ---------------------------------------------------------------------------
# Planner decision parsing
# ---------------------------------------------------------------------------


def test_parse_decision_plain_and_fenced_json():
    decision = Planner.parse_decision(
        '{"action": "look_at", "params": {"pos": [1.0, 64.0, 2.0]}, "reasoning": "look"}'
    )
    assert decision.action is ActionName.LOOK_AT
    assert decision.params["pos"] == [1.0, 64.0, 2.0]

    fenced = Planner.parse_decision(
        "```json\n"
        '{"action": "select_hotbar", "params": {"slot": 4}, "reasoning": "tool"}\n'
        "```"
    )
    assert fenced.action is ActionName.SELECT_HOTBAR
    assert fenced.params == {"slot": 4}

    prose = Planner.parse_decision(
        'Sure, here is the plan: {"action": "close_gui", "params": {}, "reasoning": "close"} done.'
    )
    assert prose.action is ActionName.CLOSE_GUI


def test_parse_decision_null_action_drops_params():
    decision = Planner.parse_decision('{"action": null, "params": {"slot": 1}, "reasoning": "wait"}')
    assert decision.action is None
    assert decision.params == {}
    assert decision.reasoning == "wait"


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        '{"action": "teleport"}',
        '{"action": "select_hotbar", "params": {"slot": 12}}',
        '{"action": "look_at", "params": {}}',
        '{"action": "window_click_batch", "params": {"clicks": []}}',
    ],
)
def test_parse_decision_rejects_unusable_output(raw):
    with pytest.raises(DecisionError):
        Planner.parse_decision(raw)


def test_action_catalog_has_all_actions():
    catalog = Planner.action_catalog()
    assert set(catalog) == {action.value for action in ActionName}
    assert catalog["look_at"]["model"] == "LookAtParams"


# ---------------------------------------------------------------------------
# Planner / DeepSeek interaction
# ---------------------------------------------------------------------------


def test_planner_decide_sends_compressed_state_and_goal():
    reply = json.dumps(
        {
            "action": "interact_block",
            "params": {"pos": [11, 64, -4], "side": 2},
            "reasoning": "open the crafting table",
            "stop": False,
        }
    )
    fake = FakeOpenAI([reply])
    planner = Planner(make_settings(), client=fake)

    decision = run_async(planner.decide(sample_state(), goal="craft a pickaxe"))

    assert decision.action is ActionName.INTERACT_BLOCK
    assert decision.params == {"pos": [11, 64, -4], "side": 2}
    call = fake.chat.completions.calls[0]
    assert call["model"] == "deepseek-chat"
    assert call["response_format"] == {"type": "json_object"}
    system_message, user_message = call["messages"]
    assert system_message["role"] == "system"
    assert "ONE atomic action" in system_message["content"]
    assert "goal: craft a pickaxe" in user_message["content"]
    assert "CURSOR: Oak Wood Planks" in user_message["content"]
    assert "GT tool 50.0%" in user_message["content"]
    assert planner.calls == 1


def test_planner_includes_feedback_in_the_next_prompt():
    fake = FakeOpenAI(['{"action": "look_at", "params": {"pos": [1, 64, 2]}, "reasoning": "look"}'])
    planner = Planner(make_settings(), client=fake)
    run_async(planner.decide(sample_state(), feedback="the block is still there"))
    content = fake.chat.completions.calls[0]["messages"][-1]["content"]
    assert "Feedback from the previous step" in content
    assert "the block is still there" in content


def test_planner_wraps_transport_errors():
    fake = FakeOpenAI([RuntimeError("connection reset")])
    planner = Planner(make_settings(), client=fake)
    with pytest.raises(PlannerError):
        run_async(planner.decide(sample_state()))


def test_planner_client_requires_an_api_key():
    planner = Planner(make_settings(deepseek_api_key=""), client=None)
    with pytest.raises(ConfigError):
        _ = planner.client


def test_planner_settings_control_the_model():
    planner = Planner(make_settings(deepseek_model="deepseek-reasoner"), client=FakeOpenAI([]))
    assert planner.model == "deepseek-reasoner"
    assert planner.settings.deepseek_base_url == "https://api.deepseek.com"


def test_planner_builds_an_async_openai_client_for_deepseek():
    planner = Planner(make_settings(deepseek_api_key="sk-fake-key-123456"))
    client = planner.client
    assert client.base_url.host == "api.deepseek.com"
    assert str(client.base_url).rstrip("/") == "https://api.deepseek.com"
    assert planner.client is client  # lazily cached
    assert hasattr(client.chat.completions, "create")
    assert hasattr(client.models, "list")


# ---------------------------------------------------------------------------
# Heuristic (offline) planner
# ---------------------------------------------------------------------------


def test_heuristic_planner_closes_gui_with_cursor_item():
    decision = run_async(HeuristicPlanner().decide(sample_state()))
    assert decision.action is ActionName.CLOSE_GUI


def test_heuristic_planner_waits_while_paused():
    snapshot = state_from(sample_paused_state_dict())
    decision = run_async(HeuristicPlanner().decide(snapshot))
    assert decision.action is None
    assert "paused" in decision.reasoning.lower()


def test_heuristic_planner_stops_outside_a_world():
    snapshot = state_from(sample_not_in_world_dict())
    decision = run_async(HeuristicPlanner().decide(snapshot))
    assert decision.stop is True


def test_heuristic_planner_targets_interactive_blocks():
    payload = sample_state_dict()
    payload["inventory"]["cursorItem"] = None
    payload["openGui"] = {"isOpen": False, "windowId": None, "guiClass": None, "containerSlots": []}
    payload["crosshair"] = {"hitType": "MISS"}
    decision = run_async(HeuristicPlanner().decide(state_from(payload)))
    assert decision.action is ActionName.LOOK_AT
    assert decision.params["pos"] == [11.0, 64.0, -4.0]


def test_heuristic_planner_stops_when_the_held_tool_is_worn():
    payload = sample_state_dict()
    payload["inventory"]["cursorItem"] = None
    payload["openGui"] = {"isOpen": False, "windowId": None, "guiClass": None, "containerSlots": []}
    for item in payload["inventory"]["slots"]:
        if item["slot"] == 3:
            item["damage"] = 2350
    decision = run_async(HeuristicPlanner().decide(state_from(payload)))
    assert decision.stop is True
    assert "worn" in decision.reasoning.lower()


# ---------------------------------------------------------------------------
# Monitor verification
# ---------------------------------------------------------------------------


def _after(**changes) -> StateSnapshot:
    payload = deep_copy_json(sample_state_dict())
    for dotted, value in changes.items():
        target = payload
        parts = dotted.split("__")
        for part in parts[:-1]:
            target = target[part]
        target[parts[-1]] = value
    return state_from(payload)


def test_monitor_accepts_a_successful_move():
    before = sample_state()
    after = _after(player__pos=[11.1, 64.0, -3.5])
    result = Monitor().verify(before, after, ActionName.MOVE_STEP, {"direction": "forward"})
    assert result.ok is True
    assert "pos_changed" in result.changed


def test_monitor_flags_an_ineffective_look_at():
    before = sample_state()
    after = sample_state()
    result = Monitor().verify(before, after, ActionName.LOOK_AT, {"pos": [1.0, 64.0, 2.0]})
    assert result.ok is False
    assert result.correction is not None
    assert "view" in result.correction.lower()


def test_monitor_verifies_select_hotbar_slot():
    before = sample_state()
    after = _after(player__heldSlot=5)
    assert Monitor().verify(before, after, ActionName.SELECT_HOTBAR, {"slot": 5}).ok is True
    mismatch = Monitor().verify(before, after, ActionName.SELECT_HOTBAR, {"slot": 4})
    assert mismatch.ok is False
    assert "slot" in mismatch.reason.lower()


def test_monitor_verifies_mined_block_removal():
    payload = sample_state_dict()
    payload["nearbyBlocks"] = [
        block for block in payload["nearbyBlocks"] if block["pos"] != [11, 64, -4]
    ]
    after = StateSnapshot.model_validate(payload)
    ok = Monitor().verify(sample_state(), after, ActionName.MINE_BLOCK, {"pos": [11, 64, -4]})
    assert ok.ok is True
    assert "target_block_gone" in ok.changed

    unchanged = Monitor().verify(sample_state(), sample_state(), ActionName.MINE_BLOCK, {"pos": [11, 64, -4]})
    assert unchanged.ok is False


def test_monitor_verifies_gui_interaction_and_close():
    before = _after(openGui__isOpen=False)
    after = sample_state()
    assert Monitor().verify(before, after, ActionName.INTERACT_BLOCK, {"pos": [11, 64, -4]}).ok is True

    closed = _after(openGui__isOpen=False)
    assert Monitor().verify(sample_state(), closed, ActionName.CLOSE_GUI, {}).ok is True
    still_open = Monitor().verify(sample_state(), sample_state(), ActionName.CLOSE_GUI, {})
    assert still_open.ok is False


def test_monitor_flags_ai_paused_responses():
    response = BridgeResponse.model_validate(
        error_response("req-1", "AI_PAUSED", "bridge is paused", paused=True, reason=PauseReason.API_PAUSED)
    )
    result = Monitor().verify(sample_state(), sample_state(), ActionName.MOVE_STEP, {}, response=response)
    assert result.ok is False
    assert "AI_PAUSED" in result.reason
    assert result.correction is not None and "paused" in result.correction.lower()


def test_monitor_flags_missing_world_after_action():
    after = state_from(sample_not_in_world_dict())
    result = Monitor().verify(sample_state(), after, ActionName.MOVE_STEP, {})
    assert result.ok is False
    assert "world" in result.reason.lower()


def test_monitor_verifies_stop_all():
    before = _after(activeAction="mine_block")
    after = _after(activeAction=None)
    assert Monitor().verify(before, after, ActionName.STOP_ALL, {}).ok is True
    running = Monitor().verify(before, before, ActionName.STOP_ALL, {})
    assert running.ok is False


class SequenceStateClient:
    def __init__(self, states):
        self.states = list(states)
        self.calls = 0

    async def get_state(self, timeout=None):
        self.calls += 1
        if len(self.states) > 1:
            return self.states.pop(0)
        return self.states[0]


def test_monitor_verify_after_polls_for_a_change():
    before = sample_state()
    unchanged = sample_state()
    moved = _after(player__pos=[10.5, 64.0, -2.0])
    client = SequenceStateClient([unchanged, moved])
    monitor = Monitor(poll_attempts=2, poll_delay=0.0)
    result = run_async(monitor.verify_after(client, before, ActionName.MOVE_STEP, {}, attempts=2, delay=0.0))
    assert result.ok is True
    assert client.calls == 2


# ---------------------------------------------------------------------------
# Closed loop: fake bridge + scripted planner/monitor
# ---------------------------------------------------------------------------


class FakeBridgeClient:
    def __init__(self, *, paused: bool = False, reason: PauseReason = PauseReason.NONE) -> None:
        self._state = sample_state()
        self.paused = paused
        self.pause_reason = reason
        self.listeners: list = []
        self.actions: list[tuple[str, dict]] = []
        self.responses: list[BridgeResponse] = []
        self.get_state_calls = 0

    def add_event_listener(self, listener):
        self.listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self.listeners:
                self.listeners.remove(listener)

        return unsubscribe

    def push(self, event: BridgeEvent) -> None:
        self.paused = event.paused
        self.pause_reason = event.pause_reason
        for listener in list(self.listeners):
            listener(event)

    async def get_state(self, timeout=None) -> StateSnapshot:
        self.get_state_calls += 1
        return self._state

    async def send_action(self, action, params=None, timeout=None) -> BridgeResponse:
        name = action.value if isinstance(action, ActionName) else str(action)
        self.actions.append((name, dict(params or {})))
        if self.responses:
            response = self.responses.pop(0)
        else:
            response = BridgeResponse.model_validate(action_ok_response("fake"))
        if not response.ok:
            self.paused = response.paused
            self.pause_reason = response.pause_reason
        return response


class ScriptedPlanner:
    def __init__(self, decisions) -> None:
        self.decisions = list(decisions)
        self.calls: list[dict] = []

    async def decide(self, snapshot, goal=None, feedback=None, history=None) -> PlanDecision:
        self.calls.append({"goal": goal, "feedback": feedback, "history": list(history or [])})
        decision = self.decisions.pop(0) if self.decisions else PlanDecision(stop=True)
        if isinstance(decision, BaseException):
            raise decision
        return decision


class SlowPlanner:
    def __init__(self, delay: float = 1.0) -> None:
        self.delay = delay
        self.calls = 0
        self.cancelled = 0

    async def decide(self, snapshot, goal=None, feedback=None, history=None) -> PlanDecision:
        self.calls += 1
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return PlanDecision(stop=True, reasoning="slow")


class ScriptedMonitor:
    def __init__(self, results) -> None:
        self.results = list(results)
        self.calls: list[dict] = []

    async def verify_after(self, client, before, action, params=None, *, response=None) -> VerificationResult:
        self.calls.append({"action": action, "params": params, "response": response})
        return self.results.pop(0) if self.results else VerificationResult(True, "ok")


def test_closed_loop_records_feedback_and_stops():
    async def scenario() -> None:
        client = FakeBridgeClient()
        planner = ScriptedPlanner(
            [
                PlanDecision(action=ActionName.MOVE_STEP, params={"direction": "forward"}, reasoning="walk"),
                PlanDecision(action=ActionName.SELECT_HOTBAR, params={"slot": 2}, reasoning="switch"),
                PlanDecision(stop=True, goal_achieved=True, reasoning="done"),
            ]
        )
        monitor = ScriptedMonitor(
            [
                VerificationResult(True, "player moved"),
                VerificationResult(False, "hotbar slot unchanged", "choose a different slot"),
            ]
        )
        brain = ClosedLoopBrain(client, planner, monitor, interval_seconds=0.0, max_steps=5)

        report = await brain.run(goal="test the loop")

        assert report.steps == 2
        assert report.finished is True
        assert [entry["ok"] for entry in report.actions] == [True, False]
        assert "choose a different slot" in report.errors[0]
        assert len(planner.calls) == 3
        assert planner.calls[0]["feedback"] is None
        assert "choose a different slot" in planner.calls[-1]["feedback"]
        assert planner.calls[-1]["goal"] == "test the loop"
        assert planner.calls[-1]["history"] and "move_step" in planner.calls[-1]["history"][0]
        assert client.actions == [
            ("move_step", {"direction": "forward"}),
            ("select_hotbar", {"slot": 2}),
        ]
        assert report.stop_reason.startswith("planner finished")

    run_async(scenario())


def test_closed_loop_suspends_while_paused_and_resumes():
    async def scenario() -> None:
        client = FakeBridgeClient(paused=True, reason=PauseReason.USER_HOTKEY_F8)
        planner = ScriptedPlanner([PlanDecision(stop=True, reasoning="done")])
        brain = ClosedLoopBrain(client, planner, ScriptedMonitor([]), interval_seconds=0.0, max_steps=2)

        task = asyncio.create_task(brain.run(goal="resume me"))
        await asyncio.sleep(0.05)
        assert planner.calls == []
        assert brain.gate.paused is True

        client.push(BridgeEvent.model_validate(manual_override_event(False)))
        report = await asyncio.wait_for(task, timeout=2.0)

        assert report.pauses and "USER_HOTKEY_F8" in report.pauses[0]
        assert planner.calls and planner.calls[0]["goal"] == "resume me"
        assert report.finished is True

    run_async(scenario())


def test_f8_event_cancels_in_flight_inference():
    async def scenario() -> None:
        client = FakeBridgeClient()
        planner = SlowPlanner(delay=1.0)
        brain = ClosedLoopBrain(client, planner, ScriptedMonitor([]), interval_seconds=0.0, max_steps=3)

        task = asyncio.create_task(brain.run(goal="cancel me"))
        await asyncio.sleep(0.05)
        client.push(BridgeEvent.model_validate(manual_override_event(True)))
        await asyncio.sleep(0.15)

        assert planner.calls == 1
        assert planner.cancelled == 1

        brain.request_stop("test finished")
        report = await asyncio.wait_for(task, timeout=2.0)
        assert report.steps == 0
        assert "inference interrupted by pause" in report.pauses
        assert report.stop_reason == "stop requested"

    run_async(scenario())


def test_closed_loop_pauses_on_ai_paused_action_response():
    async def scenario() -> None:
        client = FakeBridgeClient()
        client.responses.append(
            BridgeResponse.model_validate(
                error_response(
                    "req",
                    "AI_PAUSED",
                    "bridge is paused",
                    paused=True,
                    reason=PauseReason.API_PAUSED,
                )
            )
        )
        planner = ScriptedPlanner(
            [PlanDecision(action=ActionName.MINE_BLOCK, params={"pos": [11, 64, -4]}, reasoning="mine")]
        )
        brain = ClosedLoopBrain(
            client, planner, Monitor(poll_attempts=1, poll_delay=0.0), interval_seconds=0.0, max_steps=2
        )
        task = asyncio.create_task(brain.run(goal="mine"))
        await asyncio.sleep(0.1)
        assert brain.gate.paused is True
        brain.request_stop("test finished")
        report = await asyncio.wait_for(task, timeout=2.0)

        assert report.actions and report.actions[0]["ok"] is False
        assert any("AI_PAUSED" in error for error in report.errors)
        assert any("API_PAUSED" in pause for pause in report.pauses)

    run_async(scenario())


def test_closed_loop_suspends_when_get_state_reports_ai_paused():
    class RejectingClient(FakeBridgeClient):
        async def get_state(self, timeout=None):
            raise BridgeRequestRejected(
                BridgeResponse.model_validate(
                    error_response("state", "AI_PAUSED", "paused", paused=True)
                )
            )

    async def scenario() -> None:
        client = RejectingClient()
        planner = ScriptedPlanner([PlanDecision(stop=True)])
        brain = ClosedLoopBrain(client, planner, ScriptedMonitor([]), interval_seconds=0.0, max_steps=2)

        task = asyncio.create_task(brain.run(goal="never"))
        await asyncio.sleep(0.1)
        assert brain.gate.paused is True
        assert planner.calls == []
        brain.request_stop("test finished")
        report = await asyncio.wait_for(task, timeout=2.0)
        assert report.steps == 0
        assert any(pause.startswith("AI_PAUSED") for pause in report.pauses)

    run_async(scenario())


def test_pause_gate_blocks_and_resumes():
    async def scenario() -> None:
        gate = PauseGate()
        assert gate.paused is False
        await asyncio.wait_for(gate.wait_active(), timeout=0.1)

        gate.suspend("F8")
        assert gate.paused is True
        assert gate.reason == "F8"
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(gate.wait_active(), timeout=0.05)
        await asyncio.wait_for(gate.wait_pause(), timeout=0.1)

        gate.resume()
        assert gate.paused is False
        await asyncio.wait_for(gate.wait_active(), timeout=0.1)

    run_async(scenario())
