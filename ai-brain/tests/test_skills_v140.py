"""Unit tests for v1.4.0 upgrades: intro, chat/wakewords, explore_interact, flight, travel staff, AE2, OC, and skills docs."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

AI_BRAIN_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = AI_BRAIN_ROOT.parent
if str(AI_BRAIN_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_BRAIN_ROOT))

import skills_cli  # noqa: E402
from brain.samples import make_block, make_item  # noqa: E402
from brain.schemas import (  # noqa: E402
    EventName,
    OcInputParams,
    PauseReason,
    SetFlightParams,
    UseItemParams,
    parse_server_message,
)
from tests.fake_skills import FakeSkillClient, skill_state_dict  # noqa: E402


def test_intro_chat_log_and_wakewords_work_while_paused() -> None:
    raw = skill_state_dict(pos=(10.5, 63.62, -4.5), paused=True, pause_reason=PauseReason.USER_HOTKEY_F8)
    client = FakeSkillClient(raw)
    client.chat_messages = [
        {"id": 1, "sender": "Alice", "content": "hello", "text": "<Alice> hello", "matchedWakewords": []},
        {
            "id": 2,
            "sender": "Bob",
            "content": "小助手 帮我查一下 AE 缺料",
            "text": "<Bob> 小助手 帮我查一下 AE 缺料",
            "matchedWakewords": ["小助手"],
        },
    ]
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    intro_text = asyncio.run(skills.intro(as_json=False))
    assert isinstance(intro_text, str)
    assert "v1.4.0" in intro_text

    wake_add = asyncio.run(skills.wakeword("add", "小助手"))
    assert wake_add["changed"] is True
    assert "小助手" in wake_add["wakewords"]

    wake_only = asyncio.run(skills.chat_log(wakewords_only=True, as_json=True))
    assert isinstance(wake_only, dict)
    assert wake_only["count"] == 1
    assert wake_only["messages"][0]["sender"] == "Bob"

    wake_rm = asyncio.run(skills.wakeword("remove", "小助手"))
    assert wake_rm["changed"] is True


def test_chat_and_wakeword_ws_event_parsing() -> None:
    msg = parse_server_message(
        {
            "type": "event",
            "event": "WAKEWORD_TRIGGERED",
            "paused": True,
            "pauseReason": "INITIAL_SAFE_DEFAULT",
            "detail": "<Bob> @ai status",
            "tick": 42,
            "data": {"chatId": 7, "sender": "Bob", "matchedWakewords": ["@ai"]},
        }
    )
    assert msg.event is EventName.WAKEWORD_TRIGGERED
    assert msg.data is not None
    assert msg.data["sender"] == "Bob"

    chat_ev = parse_server_message(
        {
            "type": "event",
            "event": "CHAT_MESSAGE",
            "paused": False,
            "pauseReason": "NONE",
            "detail": "<Alice> hi",
            "tick": 43,
            "data": {"id": 8, "sender": "Alice", "content": "hi"},
        }
    )
    assert chat_ev.event is EventName.CHAT_MESSAGE


def test_flight_toggle_and_3d_flight_goto_ignores_empty_air_below() -> None:
    # No ground blocks at all: ground goto would abort HAZARD_DROP_OR_LAVA, flight goto flies freely in 3D!
    raw = skill_state_dict(pos=(0.5, 63.62, 0.5), blocks=[])
    raw["player"]["allowFlying"] = True
    raw["player"]["isFlying"] = False
    client = FakeSkillClient(raw, speed=1.0)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    assert SetFlightParams(flying=True).to_params() == {"flying": True}

    status = asyncio.run(skills.flight("status"))
    assert status["allowFlying"] is True
    assert status["isFlying"] is False

    res = asyncio.run(skills.goto(8.0, 72.0, 0.0, range_=2.5, fly=True, max_iterations=40))
    assert res["ok"] is True
    assert res["mode"] == "flight"
    assert client.state["player"]["isFlying"] is True
    assert client.state["player"]["pos"][1] >= 70.0


def test_flight_rejects_without_allow_flying() -> None:
    raw = skill_state_dict(pos=(0.5, 63.62, 0.5), blocks=[])
    raw["player"]["allowFlying"] = False
    client = FakeSkillClient(raw)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    with pytest.raises(skills_cli.SkillError, match="CANNOT_FLY"):
        asyncio.run(skills.flight("on"))


def test_travel_staff_energy_precheck_and_blink_vs_anchor() -> None:
    assert UseItemParams(ticks=2, sneak=True).to_params() == {"ticks": 2, "sneak": True}

    low_staff = make_item("EnderIO:itemTravelStaff", 0, 1, "Staff of Traveling", slot=1)
    low_staff["isTravelStaff"] = True
    low_staff["energyStored"] = 200
    low_staff["maxEnergyStored"] = 250000
    raw_low = skill_state_dict(pos=(0.5, 63.62, 0.5), inventory={1: low_staff})
    client_low = FakeSkillClient(raw_low)
    skills_low = skills_cli.Skills(client_low, sleep=lambda _: asyncio.sleep(0))

    with pytest.raises(skills_cli.SkillError, match="LOW_ENERGY"):
        asyncio.run(skills_low.travel(mode="blink", min_energy=1000))

    charged_staff = dict(low_staff)
    charged_staff["energyStored"] = 50000
    anchor_blk = make_block("EnderIO:blockTravelAnchor", 0, "Travel Anchor", (0, 62, 12), 12.0, solid=True)
    raw_ok = skill_state_dict(
        pos=(0.5, 63.62, 0.5),
        inventory={1: charged_staff},
        blocks=[anchor_blk],
    )
    client_ok = FakeSkillClient(raw_ok)
    skills_ok = skills_cli.Skills(client_ok, sleep=lambda _: asyncio.sleep(0), drop_delay=0.0)

    blink_res = asyncio.run(skills_ok.travel(mode="blink", yaw=0.0, pitch=0.0))
    assert blink_res["ok"] is True
    assert blink_res["mode"] == "blink"
    assert blink_res["sneak"] is True
    assert blink_res["teleported"] is True
    assert blink_res["energyAfter"] == 48500

    anchor_res = asyncio.run(skills_ok.travel(mode="anchor"))
    assert anchor_res["ok"] is True
    assert anchor_res["mode"] == "anchor"
    assert anchor_res["sneak"] is False
    assert anchor_res["targetAnchor"] == [0, 62, 12]


def test_explore_interact_runs_right_click_left_probe_and_screenshot() -> None:
    mystery = make_block("gregtech:gt.blockmachines", 1, "Unknown Device", (12, 62, -4), 2.0, solid=True)
    raw = skill_state_dict(pos=(10.5, 63.62, -4.5), blocks=[mystery])
    client = FakeSkillClient(raw, interact_gui="table")
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0), drop_delay=0.0)

    report = asyncio.run(skills.explore_interact(12, 62, -4, try_left_click=True, screenshot=True, close_after=True))
    assert report["ok"] is True
    assert report["rightClick"]["guiOpened"] is True
    assert report["leftClickProbed"] is False
    assert report["screenshot"] is not None
    assert "close_gui" in client.action_names()


def test_ae2_status_and_search_shows_missing_craft_items() -> None:
    raw = skill_state_dict(pos=(10.5, 63.62, -4.5))
    raw["openGui"] = {
        "isOpen": True,
        "windowId": 5,
        "guiClass": "appeng.client.gui.implementations.GuiCraftConfirm",
        "screenClass": "appeng.client.gui.implementations.GuiCraftConfirm",
        "guiMeta": {
            "stationKind": "ae2_craft_confirm",
            "ae2": {
                "guiKind": "ae2_craft_confirm",
                "craftConfirm": {"bytesUsed": 2048, "cpuBytesAvail": 65536, "noCPU": False},
                "missing": [{"item": "minecraft:redstone", "displayName": "Redstone", "count": 64}],
            },
        },
        "containerSlots": [],
    }
    client = FakeSkillClient(raw)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    summary = asyncio.run(skills.ae2("status", screenshot=True, as_json=False))
    assert isinstance(summary, str)
    assert "MISSING materials:" in summary
    assert "Redstone x64" in summary


def test_oc_read_run_and_ctrlc_via_cli() -> None:
    assert OcInputParams(text="ls", enter=True).to_params() == {"text": "ls", "enter": True}

    raw = skill_state_dict(pos=(10.5, 63.62, -4.5))
    raw["openGui"] = {
        "isOpen": True,
        "windowId": None,
        "guiClass": "li.cil.oc.client.gui.Screen",
        "screenClass": "li.cil.oc.client.gui.Screen",
        "guiMeta": {
            "stationKind": "oc_screen",
            "oc": {
                "guiKind": "oc_screen",
                "hasBuffer": True,
                "width": 50,
                "height": 16,
                "hasKeyboard": True,
                "powerState": True,
                "lineCount": 1,
                "lines": ["OpenOS 1.7.5"],
                "text": "OpenOS 1.7.5",
            },
        },
        "containerSlots": [],
    }
    client = FakeSkillClient(raw)
    skills = skills_cli.Skills(client, sleep=lambda _: asyncio.sleep(0))

    run_text = asyncio.run(skills.oc("run", text="ls -la", wait_ticks=4, as_json=False))
    assert isinstance(run_text, str)
    assert "# ls -la" in run_text
    assert client.oc_inputs[0]["text"] == "ls -la"
    assert client.oc_inputs[0]["enter"] is True

    ctrlc_res = asyncio.run(skills.oc("ctrlc", as_json=True))
    assert isinstance(ctrlc_res, dict)
    assert "^C" in ctrlc_res["oc"]["lines"]


def test_builtin_skills_library_and_help_exist() -> None:
    skills_dir = AI_BRAIN_ROOT / "skills"
    for name in (
        "README.md",
        "survival_and_mobility.md",
        "machines_and_crafting.md",
        "ae2_and_oc.md",
        "troubleshooting.md",
    ):
        assert (skills_dir / name).is_file(), f"missing skill doc: {name}"

    help_text = skills_cli.render_help_text()
    for token in ("intro", "chat_log", "wakeword", "flight", "travel", "explore_interact", "ae2", "oc"):
        assert token in help_text
    assert (WORKSPACE_ROOT / "SKILL.md").is_file()
