"""Compressor tests: terrain merging, cursor item, GT durability, containers."""

from __future__ import annotations

import json

import pytest

from brain.compressor import (
    BlockKind,
    CompressorOptions,
    StateCompressor,
    classify_block,
    describe_item,
    durability_text,
    estimate_tokens,
    item_label,
)
from brain.samples import make_block, make_item, sample_not_in_world_dict, sample_state, sample_state_dict
from brain.schemas import ItemInfo, StateSnapshot


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "block, expected",
    [
        ("minecraft:stone", BlockKind.TERRAIN),
        ("minecraft:dirt", BlockKind.TERRAIN),
        ("minecraft:cobblestone", BlockKind.TERRAIN),
        ("minecraft:grass", BlockKind.TERRAIN),
        ("minecraft:gravel", BlockKind.TERRAIN),
        ("minecraft:sand", BlockKind.TERRAIN),
        ("minecraft:crafting_table", BlockKind.INTERACTIVE),
        ("minecraft:chest", BlockKind.INTERACTIVE),
        ("minecraft:furnace", BlockKind.INTERACTIVE),
        ("gregtech:gt.blockmachines", BlockKind.INTERACTIVE),
        ("appliedenergistics2:tile.BlockChest", BlockKind.INTERACTIVE),
        ("chisel:marble", BlockKind.OTHER),
        ("minecraft:redstone_block", BlockKind.OTHER),
        ("minecraft:planks", BlockKind.OTHER),
    ],
)
def test_classify_block(block, expected):
    assert classify_block(block) is expected


def test_classify_uses_display_name_for_machines():
    machine = make_block("some:modblock", 0, "Electric Macerator", (0, 64, 0), 2.0)
    assert classify_block(StateSnapshot.model_validate({"inWorld": True, "tick": 1, "paused": False, "pauseReason": "NONE", "nearbyBlocks": [machine]}).nearby_blocks[0]) is BlockKind.INTERACTIVE


# ---------------------------------------------------------------------------
# Item formatting
# ---------------------------------------------------------------------------


def test_item_labels_and_durability_text():
    wrench = ItemInfo.model_validate(
        make_item(
            "gregtech:gt.metatool.01",
            0,
            1,
            "Bronze Wrench",
            damage=38,
            max_damage=100,
            tool_material="Bronze",
        )
    )
    assert item_label(wrench) == "Bronze Wrench [gregtech:gt.metatool.01:0 x1]"
    text = durability_text(wrench)
    assert text is not None
    assert "GT tool 62.0%" in text
    assert "62/100 left" in text
    assert "material=Bronze" in text
    assert describe_item(wrench) == "Bronze Wrench [gregtech:gt.metatool.01:0 x1] -- " + text

    torch = ItemInfo.model_validate(make_item("minecraft:torch", 0, 12, "Torch"))
    assert durability_text(torch) is None
    assert describe_item(torch) == "Torch [minecraft:torch:0 x12]"


# ---------------------------------------------------------------------------
# Full compression
# ---------------------------------------------------------------------------


def test_compressed_state_highlights_the_important_parts():
    snapshot = sample_state()
    text = StateCompressor().compress(snapshot, goal="craft a wooden pickaxe")

    # goal / status header
    assert "goal: craft a wooden pickaxe" in text
    assert "ACTIVE(NONE)" in text
    assert "inWorld=True" in text

    # interactive blocks are kept, terrain is collapsed
    assert 'Crafting Table [minecraft:crafting_table:0]' in text
    assert "Basic Macerator" in text
    assert "terrain merged: stone x20, dirt x12, cobblestone x4, gravel x2" in text
    assert "[minecraft:stone:0]" not in text
    assert "total=42 interactive=3 terrain_merged=38 other=1" in text

    # cursor item is highlighted
    assert "## Cursor item (carried on the mouse)" in text
    assert "CURSOR: Oak Wood Planks" in text

    # held GT tool durability percentage
    assert "GT tool 50.0%" in text
    assert "1200/2400 left" in text
    # inventory GT tool durability percentage
    assert "GT tool 62.0%" in text
    assert "62/100 left" in text
    assert "material=Bronze" in text

    # open container slots
    assert "class=net.minecraft.client.gui.inventory.GuiCrafting" in text
    assert "slots=10 occupied=3 empty=7" in text
    assert "[1] Oak Wood Planks" in text
    assert "[3] Stick" in text

    # vanilla durability still shown
    assert "durability 54.5%" in text
    assert "*held*" in text


def test_compression_is_token_efficient():
    snapshot = sample_state()
    text = StateCompressor().compress(snapshot)
    raw = json.dumps(snapshot.model_dump(mode="json", by_alias=True, exclude_none=True))
    assert estimate_tokens(text) < estimate_tokens(raw)
    assert len(text) < len(raw)


def test_terrain_only_state_is_merged_and_has_no_interactives():
    payload = sample_state_dict()
    payload["nearbyBlocks"] = [
        make_block("minecraft:stone", 0, "Stone", (x, 63, 0), 1.0 + x * 0.1) for x in range(5)
    ] + [make_block("minecraft:dirt", 0, "Dirt", (x, 63, 1), 1.0 + x * 0.1) for x in range(3)]
    snapshot = StateSnapshot.model_validate(payload)
    text = StateCompressor().compress(snapshot)
    assert "stone x5" in text
    assert "dirt x3" in text
    assert "- interactive: none" in text
    assert "terrain_merged=8" in text


def test_terrain_kind_limit_reports_remaining_kinds():
    snapshot = sample_state()
    compressor = StateCompressor(CompressorOptions(max_terrain_kinds=1))
    text = compressor.compress(snapshot)
    assert "stone x20" in text
    assert "+3 more kinds" in text
    assert "dirt x12" not in text


def test_cursor_section_mentions_empty_cursor():
    payload = sample_state_dict()
    payload["inventory"]["cursorItem"] = None
    snapshot = StateSnapshot.model_validate(payload)
    text = StateCompressor().compress(snapshot)
    assert "empty (nothing on the cursor)" in text


def test_not_in_world_snapshot_compresses_safely():
    snapshot = StateSnapshot.model_validate(sample_not_in_world_dict())
    text = StateCompressor().compress(snapshot)
    assert "PAUSED(INITIAL_SAFE_DEFAULT)" in text
    assert "inWorld=False" in text
    assert "no player loaded" in text
    assert "## Open container" in text and "- none" in text
    assert "empty inventory" in text


def test_summary_structure():
    snapshot = sample_state()
    summary = StateCompressor().summarize(snapshot, goal="get a pickaxe")
    assert summary["tick"] == 1234
    assert summary["goal"] == "get a pickaxe"
    assert summary["nearby"]["total"] == 42
    assert summary["nearby"]["terrain_total"] == 38
    assert summary["nearby"]["terrain_kinds"] == 4
    assert len(summary["nearby"]["interactive"]) == 3
    assert summary["held_item"]["durability_percent"] == 50.0
    assert summary["cursor_item"]["registry_id"] == "minecraft:planks:0"
    assert summary["open_gui"]["occupied_slot_count"] == 3
    assert summary["open_gui"]["empty_slot_count"] == 7
    assert summary["inventory"]["held_slot"] == 3
    assert summary["raw_token_estimate"] > 0


def test_interactive_blocks_sorted_by_distance():
    snapshot = sample_state()
    text = StateCompressor().compress(snapshot)
    crafting = text.index("Crafting Table [minecraft:crafting_table:0] @")
    chest = text.index("Chest [minecraft:chest:0] @")
    macerator = text.index("Basic Macerator")
    assert crafting < chest < macerator
