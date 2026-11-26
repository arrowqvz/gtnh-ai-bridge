"""Tests for ``ai-brain/quest_cli.py`` — the local GTNH 2.9.2 quest book reader.

Covered areas:

* signed 64 bit Quest UUID encoding/decoding (``struct.pack('>qq', ...)`` +
  ``urlsafe_b64encode``) including negative high/low words,
* ``zh_CN.lang`` parsing (``%n`` newlines, ``§x`` colour codes, padded ids),
* split ``DefaultQuests/Quests|QuestLines`` + ``QuestLinesOrder.txt`` loading and
  the monolithic ``DefaultQuests.json`` fallback,
* ``AND`` / ``OR`` / ``XOR`` prerequisite evaluation and the ``type:1 == 1``
  implicit (visual only) prerequisite filtering,
* online bridge (``/quests`` + ``/state``) and local save file dual mode,
* inventory diffing with ``Damage=32767`` wildcards and OreDict families
  (logs / planks / sticks) plus the ``current`` / ``detail`` / ``search`` /
  ``chapters`` subcommands and the workspace-root launcher.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import quest_cli
from brain.schemas import ItemInfo, QuestProgress

# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------

CHAPTER_A = (0, 0, "AndSoItBegins", "And So, It Begins", "由此开始")
CHAPTER_B = (0, 100, "Tier0StoneAge", "Tier 0 - Stone Age", "第0阶 - 石器时代")

CHAPTERS = (CHAPTER_A, CHAPTER_B)


def key(high: int, low: int) -> str:
    return quest_cli.encode_uuid(high, low)


def quest_file_name(high: int, low: int) -> str:
    return f"Quest-{quest_cli.encode_uuid(high, low)}.json"


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def item(item_id: str, count: int = 1, damage: int = 0, oredict: str = "") -> dict:
    return {"Count:3": count, "Damage:2": damage, "OreDict:8": oredict, "id:8": item_id}


def retrieval(*items: dict) -> dict:
    return {
        "index:3": 0,
        "taskID:8": "bq_standard:retrieval",
        "requiredItems:9": {f"{index}:10": stack for index, stack in enumerate(items)},
    }


def fluid_task(fluid: str, amount: int) -> dict:
    return {
        "index:3": 0,
        "taskID:8": "bq_standard:fluid",
        "requiredFluids:9": {"0:10": {"Amount:3": amount, "FluidName:8": fluid}},
    }


def hunt_task(target: str, required: int) -> dict:
    return {
        "index:3": 0,
        "taskID:8": "bq_standard:hunt",
        "required:3": required,
        "target:8": target,
        "damageType:8": "",
    }


def quest_doc(
    high: int,
    low: int,
    name: str,
    *,
    desc: str = "",
    is_main: int = 1,
    logic: str = "AND",
    prereqs: tuple[tuple[int, int, int], ...] = (),
    tasks: tuple[dict, ...] = (),
    rewards: tuple[dict, ...] = (),
) -> dict:
    """Build a BetterQuesting quest file (``:<type>`` suffixed NBT keys)."""

    return {
        "preRequisites:9": {
            f"{index}:10": {
                "questIDHigh:4": prereq[0],
                "questIDLow:4": prereq[1],
                "type:1": prereq[2],
            }
            for index, prereq in enumerate(prereqs)
        },
        "properties:10": {
            "betterquesting:10": {
                "name:8": name,
                "desc:8": desc,
                "isMain:1": is_main,
                "questLogic:8": logic,
            }
        },
        "questIDHigh:4": high,
        "questIDLow:4": low,
        "rewards:9": {
            f"{index}:10": {
                "index:3": index,
                "rewardID:8": "bq_standard:item",
                "rewards:9": {f"{i}:10": stack for i, stack in enumerate([reward])},
            }
            for index, reward in enumerate(rewards)
        },
        "tasks:9": {f"{index}:10": task for index, task in enumerate(tasks)},
    }


def chapter_folder(chapter: tuple) -> str:
    high, low, slug = chapter[0], chapter[1], chapter[2]
    return f"{slug}-{quest_cli.encode_uuid_padded(high, low)}"


def chapter_for(high: int, low: int) -> tuple:
    for chapter in CHAPTERS:
        if (chapter[0], chapter[1]) == (high, low):
            return chapter
    raise AssertionError(f"unknown chapter {high}:{low}")


QUEST_FIXTURES: tuple[tuple[tuple[int, int], dict, int, int], ...] = (
    (
        (0, 0),
        quest_doc(
            0,
            0,
            "§9§lYour First Night",
            desc="Hello newcomer!%nStay alive tonight.",
            is_main=1,
            tasks=(retrieval(item("minecraft:dirt", 8)),),
            rewards=(item("minecraft:apple", 1),),
        ),
        24,
        0,
    ),
    (
        (0, 1),
        quest_doc(
            0,
            1,
            "Side Quest",
            is_main=0,
            prereqs=((0, 0, 0),),
            tasks=(
                retrieval(
                    item("", 2, 0, "stickWood"),
                    item("minecraft:planks", 4, 32767),
                    item("", 2, 0, "logWood"),
                ),
            ),
        ),
        24,
        192,
    ),
    ((0, 10), quest_doc(0, 10, "Node A", is_main=0), 0, 240),
    ((0, 11), quest_doc(0, 11, "Node B", is_main=0), 48, 240),
    (
        (0, 2),
        quest_doc(0, 2, "AND Quest", is_main=1, prereqs=((0, 0, 1), (0, 10, 0))),
        24,
        96,
    ),
    (
        (0, 3),
        quest_doc(
            0,
            3,
            "OR Quest",
            is_main=1,
            logic="OR",
            prereqs=((0, 10, 0), (0, 11, 0)),
        ),
        24,
        144,
    ),
    ((0, 4), quest_doc(0, 4, "Implicit Only", is_main=1, prereqs=((0, 0, 1),)), 24, 48),
    (
        (0, 5),
        quest_doc(
            0,
            5,
            "Fluid Quest",
            is_main=0,
            prereqs=((0, 4, 0),),
            tasks=(fluid_task("for.honey", 1000),),
        ),
        24,
        288,
    ),
    (
        (0, 6),
        quest_doc(
            0,
            6,
            "Hunt Quest",
            is_main=0,
            prereqs=((0, 4, 0),),
            tasks=(hunt_task("Zombie", 5),),
        ),
        72,
        288,
    ),
    ((0, 20), quest_doc(0, 20, "Stone Age Start", is_main=1), 0, 0),
)


def write_lang(root: Path) -> Path:
    path = (
        root
        / "config"
        / "txloader"
        / "forceload"
        / "betterquesting"
        / "lang"
        / "zh_CN.lang"
    )
    lines = [
        "### Quest Lines ###",
        "",
        "## Quest Line: And So, It Begins",
        f"betterquesting.questline.{key(0, 0)}.name=由此开始",
        f"betterquesting.questline.{key(0, 0)}.desc=最初的阶段",
        f"betterquesting.questline.{key(0, 100)}.name=第0阶 - 石器时代",
        "",
        "# Quest: Your First Night",
        f"betterquesting.quest.{key(0, 0)}.name=§9§l你的第一个夜晚",
        f"betterquesting.quest.{key(0, 0)}.desc=你好，新员工！%n今晚请活下去。",
        f"betterquesting.quest.{key(0, 4)}.name=仅隐式前置",
        f"betterquesting.quest.{key(0, 2)}.name=与门任务",
        f"betterquesting.quest.{key(0, 3)}.name=或门任务",
        f"betterquesting.quest.{key(0, 20)}.name=石器时代起点",
        "",
        "# Padded key (tolerated) and junk lines",
        "betterquesting.quest.AAAAAAAAAAAAAAAAAAAAAQ==.name=废弃的燧石问题",
        "betterquesting.quest.not-a-uuid.name=ignored",
        "malformed line",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def build_split_instance(root: Path) -> Path:
    """Create a realistic BetterQuesting 3.8.x split directory instance."""

    database = root / "config" / "betterquesting" / "DefaultQuests"
    for chapter in CHAPTERS:
        high, low, _slug, name_en, _name_zh = chapter
        folder = chapter_folder(chapter)
        write_json(
            database / "QuestLines" / folder / "QuestLine.json",
            {
                "properties:10": {
                    "betterquesting:10": {
                        "desc:8": f"{name_en} description",
                        "name:8": name_en,
                    }
                },
                "questLineIDHigh:4": high,
                "questLineIDLow:4": low,
            },
        )

    for (high, low), document, pos_x, pos_y in QUEST_FIXTURES:
        chapter = CHAPTER_B if (high, low) == (0, 20) else CHAPTER_A
        folder = chapter_folder(chapter)
        write_json(database / "Quests" / folder / quest_file_name(high, low), document)
        write_json(
            database / "QuestLines" / folder / quest_file_name(high, low),
            {
                "questIDHigh:4": high,
                "questIDLow:4": low,
                "sizeX:3": 24,
                "sizeY:3": 24,
                "x:3": pos_x,
                "y:3": pos_y,
            },
        )

    order_lines = [f"{key(chapter[0], chapter[1])}: {chapter[3]}" for chapter in CHAPTERS]
    (database / "QuestLinesOrder.txt").write_text(
        "\n".join(order_lines) + "\n", encoding="utf-8"
    )
    write_json(database / "QuestSettings.json", {"settings:10": {}})
    write_lang(root)
    return root



@pytest.fixture()
def instance_root(tmp_path: Path) -> Path:
    root = tmp_path / "instance"
    build_split_instance(root)
    return root


@pytest.fixture()
def book(instance_root: Path) -> quest_cli.QuestBook:
    return quest_cli.load_quest_book(instance_root)


# ---------------------------------------------------------------------------
# Signed 64 bit UUID codec
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "high, low",
    [
        (0, 0),
        (0, 42),
        (0, 1508),
        (1, -1),
        (-1, 0),
        (0, -1),
        (2**63 - 1, -(2**63)),
        (-1234567890123, 9876543210987),
        (2142225562593673653, -8441065433407616811),
    ],
)
def test_uuid_matches_struct_pack_and_roundtrips(high: int, low: int) -> None:
    padded = quest_cli.encode_uuid_padded(high, low)
    assert padded == base64.urlsafe_b64encode(struct.pack(">qq", high, low)).decode("ascii")
    assert len(padded) == 24 and padded.endswith("==")

    key_form = quest_cli.encode_uuid(high, low)
    assert key_form == padded.rstrip("=")
    assert len(key_form) == 22 and "=" not in key_form

    assert quest_cli.decode_quest_uuid(padded) == (high, low)
    assert quest_cli.decode_quest_uuid(key_form) == (high, low)
    assert quest_cli.normalize_quest_key(padded) == key_form
    assert quest_cli.normalize_quest_key(key_form) == key_form


def test_uuid_known_vectors() -> None:
    assert quest_cli.encode_uuid_padded(0, 0) == "AAAAAAAAAAAAAAAAAAAAAA=="
    assert quest_cli.encode_uuid(0, 0) == "AAAAAAAAAAAAAAAAAAAAAA"
    assert quest_cli.encode_uuid_padded(0, 1508) == "AAAAAAAAAAAAAAAAAAAF5A=="
    # Real GTNH 2.9.2 quest with a negative low word (Get Your Priorities Straight).
    assert (
        quest_cli.encode_uuid(2142225562593673653, -8441065433407616811)
        == "Hbq2zJcoQbWK20-2A-kI1Q"
    )
    assert quest_cli.decode_quest_uuid("__________8AAAAAAAAAAA") == (-1, 0)
    assert quest_cli.decode_quest_uuid("f_________-AAAAAAAAAAA") == (
        2**63 - 1,
        -(2**63),
    )


def test_uuid_accepts_numeric_and_pair_forms() -> None:
    assert quest_cli.decode_quest_uuid(42) == (0, 42)
    assert quest_cli.decode_quest_uuid("42") == (0, 42)
    assert quest_cli.decode_quest_uuid("-1:7") == (-1, 7)
    assert quest_cli.normalize_quest_key("42") == key(0, 42)
    # Hyphen-less Java UUID hex form (used by the bridge client test stubs).
    assert quest_cli.decode_quest_uuid("aaaaaaaa000000000000000000000001") == (
        -6148914694099828736,
        1,
    )
    assert quest_cli.normalize_quest_key(
        "aaaaaaaa000000000000000000000001"
    ) == key(-6148914694099828736, 1)
    assert quest_cli.decode_quest_uuid("not-a-uuid") is None
    assert quest_cli.decode_quest_uuid("") is None
    assert quest_cli.decode_quest_uuid(None) is None
    assert quest_cli.normalize_quest_key(object()) is None


def test_wrap_int64_twos_complement() -> None:
    assert quest_cli.wrap_int64(0) == 0
    assert quest_cli.wrap_int64(-1) == -1
    assert quest_cli.wrap_int64(2**63) == -(2**63)
    assert quest_cli.wrap_int64(2**64 + 5) == 5


# ---------------------------------------------------------------------------
# zh_CN.lang localization
# ---------------------------------------------------------------------------


def test_lang_parsing_strips_colors_and_expands_newlines(tmp_path: Path) -> None:
    path = tmp_path / "zh_CN.lang"
    path.write_text(
        "\n".join(
            [
                "### Quest Lines ###",
                f"betterquesting.questline.{key(0, 0)}.name=由此开始",
                f"betterquesting.questline.{key(0, 0)}.desc=最初的阶段",
                f"betterquesting.quest.{key(0, 0)}.name=§9§l你的第一个夜晚",
                f"betterquesting.quest.{key(0, 0)}.desc=你好%n第二段%n§a绿色文本",
                f"betterquesting.quest.{key(0, 1)}.name=废弃的燧石问题",
                f"betterquesting.quest.{quest_cli.encode_uuid_padded(0, 2)}.name=带填充键名",
                "betterquesting.quest.not-a-uuid.name=ignored",
                "# a comment",
                "malformed line without equals",
                "",
            ]
        ),
        encoding="utf-8",
    )
    database = quest_cli.LangDatabase.load(path)

    root = database.quest(key(0, 0))
    assert root.name == "你的第一个夜晚"
    assert root.desc == "你好\n第二段\n绿色文本"
    assert bool(root)

    assert database.questline(key(0, 0)).name == "由此开始"
    assert database.questline(key(0, 0)).desc == "最初的阶段"
    # Padded ids in the .lang file are still resolvable.
    assert database.quest(key(0, 2)).name == "带填充键名"
    # Unknown ids yield an empty entry instead of raising.
    assert database.quest(key(0, 99)) == quest_cli.LangEntry()
    assert not database.quest(key(0, 99))
    assert len(database) == 4  # 3 quest names + 1 quest line name


def test_lang_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(quest_cli.QuestDataError):
        quest_cli.LangDatabase.load(tmp_path / "nope.lang")


def test_lang_empty_database() -> None:
    database = quest_cli.LangDatabase.empty()
    assert len(database) == 0
    assert database.quest("AAAAAAAAAAAAAAAAAAAAAA").name == ""


def test_clean_text_helpers() -> None:
    assert quest_cli.strip_minecraft_colors("§9§lHello §r§aWorld") == "Hello World"
    assert quest_cli.clean_text("a%nb") == "a\nb"
    assert quest_cli.clean_text("a\\nb") == "a\nb"
    assert quest_cli.clean_text(None) == ""
    assert quest_cli.description_points("one%n%ntwo%nthree%nfour") == [
        "one",
        "two",
        "three",
    ]


# ---------------------------------------------------------------------------
# Quest database loading
# ---------------------------------------------------------------------------


def test_split_database_loading(book: quest_cli.QuestBook) -> None:
    assert book.source == "split"
    assert len(book.quests) == len(QUEST_FIXTURES)
    assert book.database_path is not None
    assert book.database_path.name == "DefaultQuests"

    root = book.quest(0)
    assert root is not None
    assert root.key_padded == "AAAAAAAAAAAAAAAAAAAAAA=="
    assert root.name_en == "Your First Night"  # § codes stripped
    assert root.desc_en == "Hello newcomer!\nStay alive tonight."
    assert root.is_main
    assert root.logic == "AND"
    assert root.prereq_keys == ()
    assert bool(book.lang)
    assert book.quest_title(root) == ("你的第一个夜晚", "Your First Night")
    assert root.rewards[0].item_id == "minecraft:apple"

    # Numeric, Base64 (padded/unpadded) and ``high:low`` lookups all resolve.
    assert book.quest("2").key == key(0, 2)
    assert book.quest(key(0, 2)).low == 2
    assert book.quest(quest_cli.encode_uuid_padded(0, 2)).low == 2
    assert book.quest("0:2").low == 2
    assert book.quest(9999) is None


def test_chapters_and_ordering(book: quest_cli.QuestBook) -> None:
    assert [chapter.key for chapter in book.chapters] == [key(0, 0), key(0, 100)]
    assert book.chapters[0].name_en == "And So, It Begins"
    assert book.chapter_title(book.chapters[0]) == ("由此开始", "And So, It Begins")
    assert book.chapter_title(book.chapters[1])[0] == "第0阶 - 石器时代"

    ordered = book.ordered_quests()
    assert [quest.low for quest in ordered[:4]] == [0, 4, 2, 3]
    assert ordered[-1].low == 20

    assert book.chapter_of(book.quest(2)).key == key(0, 0)
    assert book.chapter_of(book.quest(20)).key == key(0, 100)

    assert book.chapter_matches("Tier 0") == {key(0, 100)}
    assert book.chapter_matches("100") == {key(0, 100)}
    assert book.chapter_matches("由此开始") == {key(0, 0)}
    assert book.chapter_matches("does-not-exist") == set()


def test_task_parsing(book: quest_cli.QuestBook) -> None:
    side = book.quest(1)
    (task,) = side.tasks
    assert task.kind == "retrieval"
    assert task.task_id == "bq_standard:retrieval"
    assert [entry.ore_dict for entry in task.items] == ["stickWood", "", "logWood"]
    planks = task.items[1]
    assert planks.item_id == "minecraft:planks"
    assert planks.meta == quest_cli.ANY_META
    assert planks.any_meta
    assert planks.count == 4

    fluid = book.quest(5).tasks[0]
    assert fluid.kind == "fluid"
    assert fluid.fluids[0].fluid == "for.honey"
    assert fluid.fluids[0].amount == 1000

    hunt = book.quest(6).tasks[0]
    assert hunt.kind == "hunt"
    assert hunt.target == "Zombie"
    assert hunt.required == 5


def test_chapter_key_from_dirname() -> None:
    padded = quest_cli.encode_uuid_padded(0, 100)
    assert quest_cli.chapter_key_from_dirname(
        f"Tier0StoneAge-{padded}"
    ) == quest_cli.encode_uuid(0, 100)
    assert quest_cli.chapter_key_from_dirname(
        f"Slug-{quest_cli.encode_uuid(2142225562593673653, -8441065433407616811)}"
    ) == "Hbq2zJcoQbWK20-2A-kI1Q"
    assert quest_cli.chapter_key_from_dirname("NoUuidHere") is None


def test_quest_lines_order_parsing(tmp_path: Path) -> None:
    path = tmp_path / "QuestLinesOrder.txt"
    path.write_text(
        f"# comment\n{key(0, 0)}: And So, It Begins\n\n{key(0, 100)}: Tier 0 - Stone Age\n",
        encoding="utf-8",
    )
    entries = quest_cli.parse_quest_lines_order(path)
    assert entries == [(key(0, 0), "And So, It Begins"), (key(0, 100), "Tier 0 - Stone Age")]
    assert quest_cli.parse_quest_lines_order(tmp_path / "missing.txt") == []


def test_monolithic_database_fallback(tmp_path: Path) -> None:
    instance = tmp_path / "mono"
    document = {
        "quests": [
            quest_doc(0, 0, "Monolithic Root", tasks=(retrieval(item("minecraft:log", 2)),)),
            quest_doc(0, 1, "Monolithic Follow Up", prereqs=((0, 0, 0),)),
        ],
        "questLines": [
            {
                "properties:10": {
                    "betterquesting:10": {"name:8": "Monolithic Line"}
                },
                "questLineIDHigh:4": 0,
                "questLineIDLow:4": 0,
                "quests": [
                    {"questIDHigh:4": 0, "questIDLow:4": 0, "x:3": 0, "y:3": 0},
                    {"questIDHigh:4": 0, "questIDLow:4": 1, "x:3": 0, "y:3": 48},
                ],
            }
        ],
    }
    write_json(instance / "config" / "betterquesting" / "DefaultQuests.json", document)

    book = quest_cli.load_quest_book(instance)
    assert book.source == "monolithic"
    assert set(book.quests) == {key(0, 0), key(0, 1)}
    assert book.chapters[0].name_en == "Monolithic Line"
    assert book.quest(1).prereq_keys == (key(0, 0),)
    assert book.quest(1).chapters == (key(0, 0),)
    # No zh_CN.lang next to it -> English fallback.
    assert book.quest_title(book.quest(0)) == ("Monolithic Root", "Monolithic Root")


def test_monolithic_file_inside_database_dir(tmp_path: Path) -> None:
    instance = tmp_path / "mono2"
    database = instance / "config" / "betterquesting" / "DefaultQuests"
    write_json(
        database / "DefaultQuests.json",
        {"quests": [quest_doc(0, 0, "Inner Root")], "questLines": []},
    )
    book = quest_cli.load_quest_book(instance)
    assert book.source == "monolithic"
    assert book.quest(0).name_en == "Inner Root"


def test_locate_database_from_minecraft_root(tmp_path: Path, instance_root: Path) -> None:
    minecraft = tmp_path / "mc"
    target = minecraft / "versions" / "GTNH 2.9.2"
    target.mkdir(parents=True)
    (target / "config" / "betterquesting" / "DefaultQuests" / "Quests").mkdir(parents=True)
    (target / "config" / "betterquesting" / "DefaultQuests" / "Quests" / "x.json").write_text(
        "{}", encoding="utf-8"
    )
    located = quest_cli.locate_quest_database(minecraft)
    assert located == target / "config" / "betterquesting" / "DefaultQuests"
    assert quest_cli.locate_quest_database(tmp_path / "missing") is None


def test_load_quest_book_without_database(tmp_path: Path) -> None:
    with pytest.raises(quest_cli.QuestDataError):
        quest_cli.load_quest_book(tmp_path / "empty")


def test_parse_quest_rejects_garbage() -> None:
    assert quest_cli.parse_quest(None) is None
    assert quest_cli.parse_quest({"questIDHigh:4": 0}) is None
    assert quest_cli.parse_item_stack({}) is None


# ---------------------------------------------------------------------------
# Unlock logic: AND / OR / XOR + implicit prerequisites
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "logic, prereqs, completed, expected",
    [
        ("AND", (), (), True),
        ("AND", (key(0, 10),), (), False),
        ("AND", (key(0, 10), key(0, 11)), (key(0, 10),), False),
        ("AND", (key(0, 10), key(0, 11)), (key(0, 10), key(0, 11)), True),
        ("OR", (key(0, 10), key(0, 11)), (key(0, 10),), True),
        ("OR", (key(0, 10), key(0, 11)), (), False),
        ("XOR", (key(0, 10), key(0, 11)), (key(0, 10),), True),
        ("XOR", (key(0, 10), key(0, 11)), (key(0, 10), key(0, 11)), False),
        ("NAND", (key(0, 10), key(0, 11)), (key(0, 10),), True),
        ("NAND", (key(0, 10), key(0, 11)), (key(0, 10), key(0, 11)), False),
    ],
)
def test_evaluate_unlock(logic, prereqs, completed, expected) -> None:
    assert quest_cli.evaluate_unlock(logic, prereqs, completed) is expected


def test_implicit_prerequisites_gate_unlocking_like_bq_38(book: quest_cli.QuestBook) -> None:
    root = book.quest(0)
    and_quest = book.quest(2)
    or_quest = book.quest(3)
    implicit_only = book.quest(4)

    # In BetterQuesting 3.8.x-GTNH, type:1 == 1 (IMPLICIT) hides the GUI line
    # across chapters while STILL gating QuestInstance.isUnlocked(UUID).
    assert and_quest.implicit_keys == (root.key,)
    assert and_quest.prereq_keys == (key(0, 10),)
    assert implicit_only.prereq_keys == ()
    assert implicit_only.implicit_keys == (root.key,)

    unlocked = quest_cli.compute_unlocked(book, set())
    assert root.key in unlocked
    assert implicit_only.key not in unlocked
    assert and_quest.key not in unlocked
    assert or_quest.key not in unlocked

    after_a = quest_cli.compute_unlocked(book, {key(0, 10)})
    assert and_quest.key not in after_a  # still requires implicit root (0, 0)
    assert or_quest.key in after_a
    assert key(0, 10) in after_a  # completed quests stay unlocked

    after_root_and_a = quest_cli.compute_unlocked(book, {root.key, key(0, 10)})
    assert implicit_only.key in after_root_and_a
    assert and_quest.key in after_root_and_a


def test_compute_unlocked_includes_completed(book: quest_cli.QuestBook) -> None:
    unlocked = quest_cli.compute_unlocked(book, {key(0, 11)})
    assert key(0, 11) in unlocked
    assert key(0, 3) in unlocked  # OR satisfied by Node B


# ---------------------------------------------------------------------------
# Progress parsing: bridge documents and local save files
# ---------------------------------------------------------------------------


def test_parse_progress_document_list_with_flags() -> None:
    payload = [
        {"questIDHigh:4": 0, "questIDLow:4": 10, "completed:1": 1, "claimed:1": 0},
        {"questIDHigh:4": 0, "questIDLow:4": 11, "completed:1": 0, "claimed:1": 1},
        {"questIDHigh:4": 0, "questIDLow:4": 12, "completed:1": 1, "claimed:1": 1},
    ]
    completed, claimed = quest_cli.parse_progress_document(payload)
    assert completed == {key(0, 10), key(0, 12)}
    assert claimed == {key(0, 11), key(0, 12)}


def test_parse_progress_document_without_flags_defaults_to_completed() -> None:
    payload = [{"questIDHigh:4": 0, "questIDLow:4": 10}]
    completed, claimed = quest_cli.parse_progress_document(payload)
    assert completed == {key(0, 10)}
    assert claimed == set()


def test_parse_progress_document_container_and_flat_ids() -> None:
    container = {
        "quests:9": {
            "0:10": {"questIDHigh:4": 0, "questIDLow:4": 10, "completed:1": 1},
            "1:10": {"questIDHigh:4": 0, "questIDLow": 11, "completed:1": 0},
        }
    }
    completed, _ = quest_cli.parse_progress_document(container)
    assert completed == {key(0, 10)}

    flat = {"completedIds": ["AAAAAAAAAAAAAAAAAAAAAA", "2"], "unlockedIds": [key(0, 4)]}
    completed, claimed = quest_cli.parse_progress_document(flat)
    assert completed == {key(0, 0), key(0, 2)}
    assert claimed == set()

    string_id = [{"questID": "AAAAAAAAAAAAAAAAAAAAAA"}]
    assert quest_cli.parse_progress_document(string_id)[0] == {key(0, 0)}


def test_parse_progress_document_keyed_uuid_maps() -> None:
    payload = {
        "quests": {
            key(0, 10): {"completed:1": 1, "claimed:1": 1},
            key(0, 11): {"completed:1": 0},
            key(0, 12): True,
            key(0, 13): False,
        }
    }
    completed, claimed = quest_cli.parse_progress_document(payload)
    assert completed == {key(0, 10), key(0, 12)}
    assert claimed == {key(0, 10)}
    # BQ index wrappers ("0:10") must never be mistaken for quest ids.
    indexed = {"quests:9": {"0:10": {"questIDHigh:4": 0, "questIDLow:4": 7}}}
    assert quest_cli.parse_progress_document(indexed)[0] == {key(0, 7)}


def test_parse_quest_id_set_forms() -> None:
    assert quest_cli.parse_quest_id_set(None) == set()
    assert quest_cli.parse_quest_id_set("42") == {key(0, 42)}
    assert quest_cli.parse_quest_id_set(42) == {key(0, 42)}
    assert quest_cli.parse_quest_id_set([key(0, 1), "2", 3]) == {
        key(0, 1),
        key(0, 2),
        key(0, 3),
    }
    assert quest_cli.parse_quest_id_set(
        {key(0, 1): True, key(0, 2): False}
    ) == {key(0, 1)}
    assert quest_cli.parse_quest_id_set(["garbage"]) == set()


def progress_entry(
    high: int, low: int, *, completed: bool = True, claimed: bool = False
) -> dict:
    return {
        "completed:1": 1 if completed else 0,
        "claimed:1": 1 if claimed else 0,
        "questIDHigh:4": high,
        "questIDLow:4": low,
        "timestamp:4": 1,
    }


def add_progress(
    world_dir: Path,
    payload,
    *,
    split: bool = False,
    mtime: float | None = None,
) -> Path:
    betterquesting = world_dir / "betterquesting"
    if split:
        for index, entry in enumerate(payload):
            write_json(betterquesting / "QuestProgress" / f"entry-{index}.json", entry)
    else:
        write_json(betterquesting / "QuestProgress.json", payload)
    (world_dir / "level.dat").write_bytes(b"level")
    stamp = time.time() if mtime is None else mtime
    os.utime(world_dir / "level.dat", (stamp, stamp))
    return world_dir


def test_missing_save_means_no_progress(instance_root: Path) -> None:
    snapshot = quest_cli.load_local_progress(instance_root)
    assert snapshot.completed == set()
    assert snapshot.source == "none"
    assert snapshot.save_path is None


def test_saves_dir_resolves_through_minecraft_versions(tmp_path: Path) -> None:
    minecraft = tmp_path / "mc"
    version = minecraft / "versions" / "GTNH 2.9.2"
    build_split_instance(version)
    add_progress(version / "saves" / "WorldAlpha", [progress_entry(0, 10)])

    assert quest_cli.resolve_saves_dir(minecraft) == version / "saves"
    snapshot = quest_cli.load_local_progress(minecraft)
    assert snapshot.world == "WorldAlpha"
    assert snapshot.completed == {key(0, 10)}
    # An instance without any saves falls back to ``<instance>/saves``.
    assert quest_cli.resolve_saves_dir(tmp_path / "empty") == tmp_path / "empty" / "saves"


def test_latest_save_and_split_progress(instance_root: Path) -> None:
    saves = instance_root / "saves"
    add_progress(
        saves / "WorldAlpha",
        [progress_entry(0, 10)],
        mtime=time.time() - 500,
    )
    add_progress(
        saves / "WorldBeta",
        [progress_entry(0, 11), progress_entry(0, 0, claimed=True)],
        split=True,
        mtime=time.time(),
    )
    add_progress(saves / "WorldGamma", [], mtime=time.time() - 900)

    assert quest_cli.find_latest_save(saves).name == "WorldBeta"
    latest = quest_cli.load_local_progress(instance_root)
    assert latest.world == "WorldBeta"
    assert latest.completed == {key(0, 11), key(0, 0)}
    assert latest.claimed == {key(0, 0)}
    assert latest.source == "save:WorldBeta"

    alpha = quest_cli.load_local_progress(instance_root, save="WorldAlpha")
    assert alpha.completed == {key(0, 10)}
    assert alpha.source == "save:WorldAlpha"

    explicit = quest_cli.load_local_progress(instance_root, save=saves / "WorldBeta")
    assert explicit.completed == {key(0, 11), key(0, 0)}


def test_save_with_empty_progress_file_still_reported(instance_root: Path) -> None:
    saves = instance_root / "saves"
    add_progress(saves / "FreshWorld", [])
    snapshot = quest_cli.load_local_progress(instance_root)
    assert snapshot.world == "FreshWorld"
    assert snapshot.completed == set()
    assert snapshot.source == "save:FreshWorld"


def test_progress_merges_single_file_and_split_directory(instance_root: Path) -> None:
    world = instance_root / "saves" / "MixedWorld"
    add_progress(world, [progress_entry(0, 10)])
    # A malformed split file is skipped without breaking the valid single file.
    (world / "betterquesting" / "QuestProgress").mkdir(parents=True, exist_ok=True)
    (world / "betterquesting" / "QuestProgress" / "broken.json").write_text(
        "{not valid json", encoding="utf-8"
    )
    write_json(
        world / "betterquesting" / "QuestProgress" / "extra.json",
        {"questIDHigh:4": 0, "questIDLow:4": 11, "completed:1": 1},
    )
    snapshot = quest_cli.load_local_progress(instance_root, save=world)
    assert snapshot.completed == {key(0, 10), key(0, 11)}


# ---------------------------------------------------------------------------
# Online bridge source
# ---------------------------------------------------------------------------


def bridge_document(
    *,
    completed: tuple[str, ...] = (),
    unlocked: tuple[str, ...] = (),
    claimable: tuple[str, ...] = (),
    quests: tuple[dict, ...] = (),
    available: bool = True,
) -> dict:
    return {
        "available": available,
        "mod": "BetterQuesting",
        "questCount": len(quests),
        "completedIds": list(completed),
        "unlockedIds": list(unlocked),
        "claimableIds": list(claimable),
        "quests": list(quests),
    }


def state_document(items: tuple[dict, ...]) -> dict:
    return {"inventory": {"slots": list(items)}, "inWorld": True}


def state_item(item_id: str, meta: int, count: int, display: str, slot: int = 9) -> dict:
    return {
        "slot": slot,
        "item": item_id,
        "meta": meta,
        "count": count,
        "displayName": display,
    }


def test_parse_bridge_quests_document() -> None:
    document = bridge_document(
        completed=("AAAAAAAAAAAAAAAAAAAAAA", "2"),
        unlocked=(key(0, 4),),
        claimable=(key(0, 0),),
        quests=(
            {"id": key(0, 1), "isComplete": True, "isUnlocked": True, "canClaim": True},
            {"id": key(0, 5), "isComplete": False, "isUnlocked": True, "canClaim": False},
        ),
    )
    snapshot = quest_cli.parse_bridge_quests_document(document)
    assert snapshot.bridge_available
    assert snapshot.source == "bridge"
    assert snapshot.completed == {key(0, 0), key(0, 2), key(0, 1)}
    assert snapshot.unlocked == {key(0, 4), key(0, 1), key(0, 5)}
    assert snapshot.claimable == {key(0, 0), key(0, 1)}


def test_parse_bridge_quests_document_unavailable() -> None:
    snapshot = quest_cli.parse_bridge_quests_document(
        bridge_document(available=False)
    )
    assert not snapshot.bridge_available
    assert snapshot.source == "none"


def test_inventory_from_state() -> None:
    items = quest_cli.inventory_from_state(
        state_document(
            (
                state_item("minecraft:stick", 0, 3, "Stick", slot=10),
                {"slot": 11, "item": "minecraft:log", "meta": 0, "count": 0, "displayName": "Oak Log"},
                {"displayName": "Broken"},
            )
        )
    )
    assert len(items) == 1
    assert items[0].item == "minecraft:stick"
    assert items[0].count == 3
    assert items[0].slot == 10
    # Missing displayName falls back to the registry id.
    assert quest_cli.inventory_from_state(
        {"inventory": {"slots": [{"item": "minecraft:dirt", "meta": 0, "count": 2}]}}
    )[0].display_name == "minecraft:dirt"
    assert quest_cli.inventory_from_state({}) == []


def test_fetch_bridge_progress_with_injected_fetcher() -> None:
    calls: list[str] = []

    def fetcher(url: str, timeout: float) -> dict:
        calls.append(url)
        if url.endswith("/quests"):
            return bridge_document(completed=(key(0, 10),), unlocked=(key(0, 3),))
        if url.endswith("/state"):
            return state_document((state_item("minecraft:stick", 0, 2, "Stick"),))
        raise quest_cli.QuestDataError(f"unexpected url {url}")

    snapshot = quest_cli.fetch_bridge_progress("http://127.0.0.1:17710", fetch=fetcher)
    assert snapshot is not None
    assert calls == ["http://127.0.0.1:17710/quests", "http://127.0.0.1:17710/state"]
    assert snapshot.completed == {key(0, 10)}
    assert snapshot.unlocked == {key(0, 3)}
    assert snapshot.inventory[0].item == "minecraft:stick"


def test_fetch_bridge_progress_offline_returns_none() -> None:
    def fetcher(url: str, timeout: float) -> dict:
        raise quest_cli.QuestDataError("connection refused")

    assert quest_cli.fetch_bridge_progress("http://127.0.0.1:1", fetch=fetcher) is None


def test_fetch_bridge_progress_state_failure_keeps_quests() -> None:
    def fetcher(url: str, timeout: float) -> dict:
        if url.endswith("/quests"):
            return bridge_document(completed=(key(0, 10),))
        raise quest_cli.QuestDataError("no state")

    snapshot = quest_cli.fetch_bridge_progress("http://127.0.0.1:1", fetch=fetcher)
    assert snapshot is not None
    assert snapshot.completed == {key(0, 10)}
    assert snapshot.inventory == []


def test_bridge_endpoint_normalisation() -> None:
    assert quest_cli.bridge_endpoint("http://127.0.0.1:17710") == (
        "http://127.0.0.1:17710/quests"
    )
    assert quest_cli.bridge_endpoint("http://127.0.0.1:17710/") == (
        "http://127.0.0.1:17710/quests"
    )
    assert quest_cli.bridge_endpoint("http://127.0.0.1:17710/quests") == (
        "http://127.0.0.1:17710/quests"
    )


class _BridgeHandler(BaseHTTPRequestHandler):
    payloads: dict[str, dict] = {}

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        payload = self.payloads.get(self.path)
        if payload is None:
            self.send_error(404)
            return
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # pragma: no cover - keep tests quiet
        return None


def test_fetch_bridge_progress_over_real_http() -> None:
    _BridgeHandler.payloads = {
        "/quests": bridge_document(completed=(key(0, 10),), unlocked=(key(0, 2),)),
        "/state": state_document((state_item("minecraft:log", 0, 4, "Oak Log"),)),
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BridgeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        snapshot = quest_cli.fetch_bridge_progress(base_url, timeout=3.0)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)

    assert snapshot is not None
    assert snapshot.completed == {key(0, 10)}
    assert snapshot.unlocked == {key(0, 2)}
    assert snapshot.inventory[0].count == 4


# ---------------------------------------------------------------------------
# Dual mode merging
# ---------------------------------------------------------------------------


def test_merge_progress_unions_bridge_and_save(book: quest_cli.QuestBook, instance_root: Path) -> None:
    add_progress(
        instance_root / "saves" / "WorldAlpha", [progress_entry(0, 10)]
    )
    local = quest_cli.load_local_progress(instance_root)
    bridge = quest_cli.ProgressSnapshot(
        completed={key(0, 11)},
        unlocked={key(0, 5)},
        claimable={key(0, 10)},
        inventory=[],
        source="bridge",
        bridge_available=True,
    )
    merged = quest_cli.merge_progress(book, bridge, local)

    assert merged.completed == {key(0, 10), key(0, 11)}
    assert merged.source == "bridge+save"
    assert merged.bridge_available
    assert merged.claimable == {key(0, 10)}
    # Unlocks are re-evaluated from the merged completed set.
    assert key(0, 2) not in merged.unlocked  # AND still requires implicit root (0, 0)
    assert key(0, 3) in merged.unlocked  # OR via Node A already completed
    assert key(0, 1) not in merged.unlocked  # side quest still needs the root quest


def test_merge_progress_filters_unknown_ids(book: quest_cli.QuestBook) -> None:
    bridge = quest_cli.ProgressSnapshot(
        completed={key(0, 10), key(0, 999)},
        source="bridge",
        bridge_available=True,
    )
    merged = quest_cli.merge_progress(book, bridge, None)
    assert merged.completed == {key(0, 10)}
    assert merged.source == "bridge"
    assert key(0, 999) not in merged.unlocked


def test_merge_progress_without_any_source(book: quest_cli.QuestBook) -> None:
    merged = quest_cli.merge_progress(book, None, None)
    assert merged.source == "none"
    assert merged.completed == set()
    assert key(0, 0) in merged.unlocked  # initial root quest
    assert key(0, 2) not in merged.unlocked


def test_collect_progress_falls_back_to_local_save(
    book: quest_cli.QuestBook, instance_root: Path
) -> None:
    add_progress(instance_root / "saves" / "WorldAlpha", [progress_entry(0, 10)])

    def offline_fetcher(url: str, timeout: float) -> dict:
        raise quest_cli.QuestDataError("bridge offline")

    snapshot = quest_cli.collect_progress(
        book,
        instance_root,
        bridge_url="http://127.0.0.1:1",
        fetch=offline_fetcher,
    )
    assert snapshot.source == "save:WorldAlpha"
    assert snapshot.completed == {key(0, 10)}
    assert key(0, 3) in snapshot.unlocked
    assert key(0, 2) not in snapshot.unlocked


def test_collect_progress_offline_never_calls_the_bridge(
    book: quest_cli.QuestBook, instance_root: Path
) -> None:
    add_progress(instance_root / "saves" / "WorldAlpha", [progress_entry(0, 10)])

    def forbidden(url: str, timeout: float) -> dict:  # pragma: no cover - must not run
        raise AssertionError("bridge must not be contacted in --offline mode")

    snapshot = quest_cli.collect_progress(
        book, instance_root, bridge_url="http://127.0.0.1:17710", offline=True, fetch=forbidden
    )
    assert snapshot.source == "save:WorldAlpha"


def test_collect_progress_prefers_bridge_when_online(
    book: quest_cli.QuestBook, instance_root: Path
) -> None:
    def fetcher(url: str, timeout: float) -> dict:
        if url.endswith("/quests"):
            return bridge_document(completed=(key(0, 11),), unlocked=(key(0, 3),))
        return state_document(())

    snapshot = quest_cli.collect_progress(
        book, instance_root, bridge_url="http://127.0.0.1:17710", fetch=fetcher
    )
    assert snapshot.source == "bridge"
    assert snapshot.completed == {key(0, 11)}
    assert snapshot.bridge_available


# ---------------------------------------------------------------------------
# Inventory diffing: Damage=32767 wildcard + OreDict
# ---------------------------------------------------------------------------


def make_item(item_id: str, meta: int, count: int, display: str = "") -> ItemInfo:
    return ItemInfo(item=item_id, meta=meta, count=count, display_name=display or item_id)


def test_damage_32767_matches_any_meta() -> None:
    slots = [
        make_item("minecraft:wool", 0, 2, "White Wool"),
        make_item("minecraft:wool", 14, 1, "Red Wool"),
        make_item("minecraft:wool", 14, 4, "Red Wool"),
    ]
    required = quest_cli.RequiredItem(item_id="minecraft:wool", meta=32767, count=3)
    assert required.any_meta
    assert quest_cli.count_matching_items(slots, required) == 7
    assert not quest_cli.missing_materials(
        (
            quest_cli.QuestTask(
                task_id="bq_standard:retrieval", kind="retrieval", items=(required,)
            ),
        ),
        slots,
    )


def test_exact_meta_does_not_match_other_metadata() -> None:
    slots = [make_item("minecraft:wool", 14, 4, "Red Wool")]
    required = quest_cli.RequiredItem(item_id="minecraft:wool", meta=0, count=1)
    assert quest_cli.count_matching_items(slots, required) == 0


def test_oredict_wood_families() -> None:
    logs = [
        make_item("minecraft:log", 0, 2, "Oak Wood"),
        make_item("minecraft:log2", 1, 3, "Dark Oak Wood"),
        make_item("minecraft:planks", 0, 5, "Oak Wood Planks"),
    ]
    assert quest_cli.item_matches_oredict("minecraft:log", 0, "Oak Wood", "logWood")
    assert quest_cli.item_matches_oredict("minecraft:log2", 1, "Dark Oak Wood", "logWood")
    assert not quest_cli.item_matches_oredict(
        "minecraft:planks", 0, "Oak Wood Planks", "logWood"
    )
    assert not quest_cli.item_matches_oredict("minecraft:stone", 0, "Stone", "logWood")

    planks = quest_cli.RequiredItem(ore_dict="plankWood", count=4)
    assert quest_cli.count_matching_items(logs, planks) == 5

    sticks = [make_item("minecraft:stick", 0, 6, "Stick")]
    for ore in ("stickWood", "woodStick"):
        assert quest_cli.item_matches_oredict("minecraft:stick", 0, "Stick", ore)
        assert quest_cli.count_matching_items(
            sticks, quest_cli.RequiredItem(ore_dict=ore, count=2)
        ) == 6

    wool = [make_item("minecraft:wool", 3, 2, "Light Blue Wool")]
    assert quest_cli.item_matches_oredict("minecraft:wool", 3, "Light Blue Wool", "blockWool")


def test_oredict_families_cover_modded_and_localised_names() -> None:
    # Modded registry ids and the zh_CN display names the client reports.
    assert quest_cli.item_matches_oredict("Forestry:log1", 0, "", "logWood")
    assert quest_cli.item_matches_oredict("minecraft:log", 0, "橡木原木", "logWood")
    assert quest_cli.item_matches_oredict("minecraft:planks", 0, "橡木木板", "plankWood")
    assert quest_cli.item_matches_oredict("minecraft:stick", 0, "木棍", "stickWood")
    assert quest_cli.item_matches_oredict("minecraft:wool", 0, "白色羊毛", "blockWool")
    # Non-wood items that merely contain "log" in their id never match.
    assert not quest_cli.item_matches_oredict(
        "buildcraft:blockQuarry", 0, "采石场", "logWood"
    )
    assert not quest_cli.item_matches_oredict(
        "logisticspipes:pipe", 0, "物流管道", "logWood"
    )
    # Families stay disjoint.
    assert not quest_cli.item_matches_oredict("minecraft:log", 0, "橡木原木", "plankWood")
    assert not quest_cli.item_matches_oredict(
        "minecraft:planks", 0, "橡木木板", "stickWood"
    )


def test_oredict_generic_token_matching() -> None:
    assert quest_cli.item_matches_oredict(
        "gregtech:gt.metaitem.01", 11305, "Iron Plate", "plateIron"
    )
    assert quest_cli.item_matches_oredict("minecraft:redstone", 0, "Redstone", "dustRedstone")
    assert not quest_cli.item_matches_oredict(
        "minecraft:iron_ingot", 0, "Iron Ingot", "plateSteel"
    )
    assert quest_cli.item_matches_oredict("gregtech:gt.integratedcircuit", 2, "Advanced Circuit", "circuitAdvanced")


def test_missing_materials_aggregates_across_tasks() -> None:
    tasks = (
        quest_cli.QuestTask(
            task_id="bq_standard:retrieval",
            kind="retrieval",
            items=(quest_cli.RequiredItem(item_id="minecraft:log", count=2),),
        ),
        quest_cli.QuestTask(
            task_id="bq_standard:crafting",
            kind="crafting",
            items=(quest_cli.RequiredItem(item_id="minecraft:log", count=3),),
        ),
    )
    slots = [make_item("minecraft:log", 0, 1, "Oak Wood")]
    statuses = quest_cli.requirement_status(tasks, slots)
    assert len(statuses) == 1
    assert statuses[0].required_count == 5
    assert statuses[0].have == 1
    assert statuses[0].missing == 4
    assert statuses[0].label() == "minecraft:log:0 x4"

    missing = quest_cli.missing_materials(tasks, slots)
    assert [entry.to_dict() for entry in missing] == [
        {
            "registry": "minecraft:log:0",
            "item": "minecraft:log",
            "meta": 0,
            "ore_dict": "",
            "required": 5,
            "have": 1,
            "missing": 4,
        }
    ]


def test_requirement_status_reports_satisfied_materials() -> None:
    task = quest_cli.QuestTask(
        task_id="bq_standard:retrieval",
        kind="retrieval",
        items=(
            quest_cli.RequiredItem(item_id="minecraft:dirt", count=8),
            quest_cli.RequiredItem(ore_dict="logWood", count=2),
        ),
    )
    slots = [
        make_item("minecraft:dirt", 0, 8, "Dirt"),
        make_item("minecraft:log", 0, 1, "Oak Wood"),
    ]
    statuses = quest_cli.requirement_status((task,), slots)
    by_registry = {status.registry: status for status in statuses}
    assert by_registry["minecraft:dirt:0"].missing == 0
    assert by_registry["ore:logWood"].missing == 1
    assert [status.registry for status in quest_cli.missing_materials((task,), slots)] == [
        "ore:logWood"
    ]


def test_non_item_tasks_do_not_require_inventory() -> None:
    task = quest_cli.QuestTask(
        task_id="bq_standard:checkbox", kind="checkbox"
    )
    assert quest_cli.requirement_status((task,), []) == []
    assert task.label() == "手动勾选确认"


# ---------------------------------------------------------------------------
# Selection & subcommands
# ---------------------------------------------------------------------------


def test_select_current_quests_defaults_to_mainline(book: quest_cli.QuestBook) -> None:
    progress = quest_cli.merge_progress(book, None, None)
    selected = quest_cli.select_current_quests(book, progress)
    assert [quest.low for quest in selected] == [0, 20]
    assert all(quest.is_main for quest in selected)

    with_side = quest_cli.select_current_quests(book, progress, include_side=True)
    assert 10 in [quest.low for quest in with_side]  # node A is unlocked, side


def test_select_current_quests_respects_completed_and_chapter(
    book: quest_cli.QuestBook,
) -> None:
    progress = quest_cli.merge_progress(
        book, None, quest_cli.ProgressSnapshot(completed={key(0, 0), key(0, 10)}, source="save:x")
    )
    assert [quest.low for quest in quest_cli.select_current_quests(book, progress)] == [
        4,
        2,
        3,
        20,
    ]
    chapter_b = quest_cli.select_current_quests(book, progress, chapter="Tier 0")
    assert [quest.low for quest in chapter_b] == [20]
    limited = quest_cli.select_current_quests(book, progress, limit=2)
    assert [quest.low for quest in limited] == [4, 2]
    unlimited = quest_cli.select_current_quests(book, progress, limit=0)
    assert len(unlimited) == 4
    assert quest_cli.select_current_quests(book, progress, chapter="nope") == []


def run_cli(argv: list[str], **kwargs) -> int:
    parser = quest_cli.build_parser()
    args = parser.parse_args(argv)
    return quest_cli.run(args, **kwargs)


def test_current_command_text_output(instance_root: Path, capsys) -> None:
    code = run_cli(["current", "--instance", str(instance_root), "--offline"])
    captured = capsys.readouterr().out
    assert code == 0
    assert "你的第一个夜晚" in captured
    assert "你的第一个夜晚 (Your First Night)" in captured
    assert "由此开始" in captured
    assert "还缺材料" in captured
    assert "minecraft:dirt:0 x8" in captured
    assert "AND Quest" not in captured
    assert "Side Quest" not in captured


def test_current_command_json_output(instance_root: Path, capsys) -> None:
    code = run_cli(
        ["current", "--instance", str(instance_root), "--offline", "--json"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["source"] == "none"
    assert payload["count"] == 2
    assert [quest["numeric_id"] for quest in payload["quests"]] == ["0", "20"]
    root = payload["quests"][0]
    assert root["name"] == "你的第一个夜晚"
    assert root["name_en"] == "Your First Night"
    assert root["chapter"] == "由此开始"
    assert root["is_main"] is True
    assert root["tasks"][0]["kind"] == "retrieval"
    assert root["tasks"][0]["items"][0]["registry"] == "minecraft:dirt:0"
    assert root["missing"][0]["missing"] == 8


def test_current_command_uses_local_save_progress(instance_root: Path, capsys) -> None:
    add_progress(instance_root / "saves" / "WorldAlpha", [progress_entry(0, 10)])
    code = run_cli(
        ["current", "--instance", str(instance_root), "--offline", "--json"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["source"] == "save:WorldAlpha"
    assert payload["completed"] == 1
    assert [quest["numeric_id"] for quest in payload["quests"]] == [
        "0",
        "3",
        "20",
    ]


def test_current_command_include_side_and_limit(instance_root: Path, capsys) -> None:
    add_progress(
        instance_root / "saves" / "WorldAlpha",
        [progress_entry(0, 10), progress_entry(0, 0)],
    )
    code = run_cli(
        [
            "current",
            "--instance",
            str(instance_root),
            "--offline",
            "--include-side",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [quest["numeric_id"] for quest in payload["quests"]] == [
        "4",
        "2",
        "3",
        "1",
        "11",
        "20",
    ]

    code = run_cli(
        ["current", "--instance", str(instance_root), "--offline", "--json", "--limit", "2"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["count"] == 2


def test_current_command_chapter_filter(instance_root: Path, capsys) -> None:
    code = run_cli(
        [
            "current",
            "--instance",
            str(instance_root),
            "--offline",
            "--json",
            "--chapter",
            "Tier 0",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [quest["numeric_id"] for quest in payload["quests"]] == ["20"]

    code = run_cli(
        [
            "current",
            "--instance",
            str(instance_root),
            "--offline",
            "--json",
            "--chapter",
            "100",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert [quest["numeric_id"] for quest in payload["quests"]] == ["20"]

    code = run_cli(
        [
            "current",
            "--instance",
            str(instance_root),
            "--offline",
            "--json",
            "--chapter",
            "不存在",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["count"] == 0


def test_current_command_with_bridge_inventory(instance_root: Path, capsys) -> None:
    def fetcher(url: str, timeout: float) -> dict:
        if url.endswith("/quests"):
            return bridge_document(completed=(key(0, 10),))
        return state_document(
            (
                state_item("minecraft:dirt", 0, 6, "Dirt", slot=9),
                state_item("minecraft:dirt", 0, 4, "Dirt", slot=10),
            )
        )

    args = quest_cli.build_parser().parse_args(
        ["current", "--instance", str(instance_root), "--json"]
    )
    code = quest_cli.run(args, fetcher=fetcher)
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["source"] == "bridge"
    root = payload["quests"][0]
    assert root["numeric_id"] == "0"
    assert root["tasks"][0]["items"][0]["have"] == 10
    assert root["tasks"][0]["items"][0]["missing"] == 0
    assert root["missing"] == []


def test_detail_command(instance_root: Path, capsys) -> None:
    code = run_cli(
        ["detail", "2", "--instance", str(instance_root), "--offline"]
    )
    captured = capsys.readouterr().out
    assert code == 0
    assert "与门任务 (AND Quest)" in captured
    assert "跨章隐式前置 (type:1=1，同样参与解锁判定)" in captured
    assert key(0, 10) in captured

    code = run_cli(
        ["detail", "AAAAAAAAAAAAAAAAAAAAAA==", "--instance", str(instance_root), "--offline", "--json"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["numeric_id"] == "0"
    assert payload["completed"] is False
    assert payload["unlocked"] is True
    assert payload["rewards"][0]["item"] == "minecraft:apple"
    assert payload["full_description"].startswith("你好，新员工")


def test_detail_command_accepts_titles(instance_root: Path, capsys) -> None:
    code = run_cli(
        ["detail", "AND Quest", "--instance", str(instance_root), "--offline"]
    )
    captured = capsys.readouterr().out
    assert code == 0
    assert "AND Quest" in captured


def test_detail_command_unknown_quest(instance_root: Path, capsys) -> None:
    code = run_cli(
        ["detail", "999999", "--instance", str(instance_root), "--offline"]
    )
    assert code == 3
    assert "未找到任务" in capsys.readouterr().out


def test_search_command(instance_root: Path, capsys) -> None:
    code = run_cli(["search", "Node", "--instance", str(instance_root), "--offline"])
    captured = capsys.readouterr().out
    assert code == 0
    assert "Node A" in captured
    assert "Node B" in captured
    assert "命中 2 个任务" in captured

    code = run_cli(
        ["search", "第一", "--instance", str(instance_root), "--offline", "--json"]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["quests"][0]["name"] == "你的第一个夜晚"


def test_chapters_command(instance_root: Path, capsys) -> None:
    code = run_cli(["chapters", "--instance", str(instance_root), "--offline", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["count"] == 2
    chapter_a = payload["chapters"][0]
    assert chapter_a["name"] == "由此开始"
    assert chapter_a["name_en"] == "And So, It Begins"
    assert chapter_a["total"] == 9
    assert chapter_a["completed"] == 0

    code = run_cli(["chapters", "--instance", str(instance_root), "--offline"])
    captured = capsys.readouterr().out
    assert code == 0
    assert "GTNH 2.9.2 任务章节" in captured


def test_run_with_bad_instance(tmp_path: Path, capsys) -> None:
    code = run_cli(["current", "--instance", str(tmp_path / "nope"), "--offline"])
    assert code == 2
    assert "不存在" in capsys.readouterr().err


def test_run_with_instance_without_database(tmp_path: Path, capsys) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    code = run_cli(["current", "--instance", str(empty), "--offline"])
    assert code == 2
    assert "没有任务数据库" in capsys.readouterr().err


def test_main_entry_point(instance_root: Path, capsys) -> None:
    code = quest_cli.main(
        ["current", "--instance", str(instance_root), "--offline", "--limit", "1"]
    )
    captured = capsys.readouterr().out
    assert code == 0
    assert "你的第一个夜晚" in captured


def test_main_without_command_prints_help(capsys) -> None:
    code = quest_cli.main([])
    captured = capsys.readouterr().out
    assert code == 1
    assert "usage:" in captured or "current" in captured


# ---------------------------------------------------------------------------
# Instance discovery
# ---------------------------------------------------------------------------


def test_discover_instance_explicit(instance_root: Path) -> None:
    discovered = quest_cli.discover_instance_dir(
        str(instance_root), env={}, workspace_root=instance_root
    )
    assert discovered == instance_root


def test_discover_instance_from_process_env(instance_root: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    discovered = quest_cli.discover_instance_dir(
        None,
        env={"GTNH_INSTANCE_DIR": str(instance_root)},
        workspace_root=workspace,
    )
    assert discovered == instance_root


def test_discover_instance_from_env_file(instance_root: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / ".env").write_text(
        f"GTNH_INSTANCE_DIR={instance_root}\n", encoding="utf-8"
    )
    discovered = quest_cli.discover_instance_dir(
        None, env={}, workspace_root=workspace
    )
    assert discovered == instance_root


def test_discover_instance_falls_back_to_common_paths(
    instance_root: Path, tmp_path: Path, monkeypatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(
        quest_cli, "DEFAULT_INSTANCE_DIR", tmp_path / "missing-default"
    )
    monkeypatch.setattr(
        quest_cli, "common_instance_candidates", lambda root=None: [instance_root]
    )
    discovered = quest_cli.discover_instance_dir(
        None, env={}, workspace_root=workspace
    )
    assert discovered == instance_root


def test_discover_instance_missing_everything(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(
        quest_cli, "DEFAULT_INSTANCE_DIR", tmp_path / "missing-default"
    )
    monkeypatch.setattr(quest_cli, "common_instance_candidates", lambda root=None: [])
    with pytest.raises(quest_cli.InstanceNotFoundError) as error:
        quest_cli.discover_instance_dir(None, env={}, workspace_root=workspace)
    assert "GTNH_INSTANCE_DIR" in str(error.value)


def test_default_instance_constant_points_at_gtnh_292() -> None:
    assert "GTNH 2.9.2" in str(quest_cli.DEFAULT_INSTANCE_DIR)
    assert str(quest_cli.DEFAULT_INSTANCE_DIR).endswith("GTNH 2.9.2")


def test_env_file_parsing(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "\n".join(
            [
                "# comment",
                'GTNH_INSTANCE_DIR="C:/path with spaces/GTNH 2.9.2"',
                "BRIDGE_HTTP_URL=http://127.0.0.1:17710",
                "export EXTRA=1",
                "",
            ]
        ),
        encoding="utf-8",
    )
    values = quest_cli.parse_env_file(path)
    assert values["GTNH_INSTANCE_DIR"] == "C:/path with spaces/GTNH 2.9.2"
    assert values["EXTRA"] == "1"
    assert quest_cli.parse_env_file(tmp_path / "missing.env") == {}


def test_resolve_bridge_url_precedence(instance_root: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / ".env").write_text(
        "BRIDGE_HTTP_URL=http://127.0.0.1:19999\n", encoding="utf-8"
    )
    assert (
        quest_cli.resolve_bridge_url(
            "http://127.0.0.1:1", env={}, workspace_root=workspace
        )
        == "http://127.0.0.1:1"
    )
    assert (
        quest_cli.resolve_bridge_url(None, env={}, workspace_root=workspace)
        == "http://127.0.0.1:19999"
    )
    assert (
        quest_cli.resolve_bridge_url(
            None,
            env={"BRIDGE_HTTP_URL": "http://127.0.0.1:18888"},
            workspace_root=workspace,
        )
        == "http://127.0.0.1:18888"
    )
    assert (
        quest_cli.resolve_bridge_url(None, env={}, workspace_root=tmp_path / "empty")
        == quest_cli.DEFAULT_BRIDGE_HTTP_URL
    )


# ---------------------------------------------------------------------------
# QuestProgress schema extension
# ---------------------------------------------------------------------------


def test_quest_progress_accepts_camel_case_id_lists() -> None:
    progress = QuestProgress.model_validate(
        {
            "available": True,
            "quests": [],
            "completedIds": ["AAAAAAAAAAAAAAAAAAAAAA", "2"],
            "unlockedIds": ["AAAAAAAAAAAAAAAAAAAAAQ=="],
            "claimableIds": [],
        }
    )
    assert progress.completed_ids == ["AAAAAAAAAAAAAAAAAAAAAA", "2"]
    assert progress.unlocked_ids == ["AAAAAAAAAAAAAAAAAAAAAQ=="]
    assert progress.claimable_ids == []
    assert progress.completed_set == {"AAAAAAAAAAAAAAAAAAAAAA", "2"}
    assert progress.model_dump(by_alias=True)["completedIds"] == [
        "AAAAAAAAAAAAAAAAAAAAAA",
        "2",
    ]


def test_quest_progress_accepts_snake_case_and_defaults() -> None:
    progress = QuestProgress.model_validate(
        {
            "available": False,
            "quests": [],
            "completed_ids": ["x"],
            "unlocked_ids": ["y"],
            "claimable_ids": ["z"],
        }
    )
    assert progress.completed_ids == ["x"]
    assert progress.unlocked_ids == ["y"]
    assert progress.claimable_ids == ["z"]

    default = QuestProgress.model_validate({"available": True, "quests": []})
    assert default.completed_ids == []
    assert default.unlocked_ids == []
    assert default.claimable_ids == []
    # Defaults must be independent lists, not a shared mutable default.
    default.completed_ids.append("mutated")
    assert QuestProgress.model_validate({"available": True, "quests": []}).completed_ids == []


# ---------------------------------------------------------------------------
# Workspace-root launcher (auto venv re-exec)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def root_launcher(workspace_root: Path):
    path = workspace_root / "quest_cli.py"
    assert path.is_file()
    spec = importlib.util.spec_from_file_location("root_quest_cli_launcher", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_root_launcher_targets_ai_brain_script(root_launcher, workspace_root: Path) -> None:
    assert root_launcher.TARGET_SCRIPT == workspace_root / "ai-brain" / "quest_cli.py"
    assert root_launcher.TARGET_SCRIPT.is_file()
    assert root_launcher.missing_modules(("json", "base64")) == []
    venv_python = root_launcher.venv_python_path(root_launcher.AI_BRAIN_DIR)
    assert venv_python is not None and venv_python.is_file()


def test_root_launcher_reexecs_through_venv(
    root_launcher, tmp_path: Path, monkeypatch
) -> None:
    fake_python = tmp_path / "python.exe"
    fake_python.write_bytes(b"")
    fake_target = tmp_path / "quest_cli.py"
    fake_target.write_text("# target\n", encoding="utf-8")
    recorded: list[list[str]] = []

    monkeypatch.setattr(root_launcher, "missing_modules", lambda modules=None: ["pydantic"])
    monkeypatch.setattr(sys, "argv", ["quest_cli.py", "current", "--json"])

    code = root_launcher.ensure_runtime(
        fake_target,
        venv_python=fake_python,
        call=lambda command: recorded.append(list(command)) or 7,
    )
    assert code == 7
    assert recorded == [
        [str(fake_python), str(fake_target), "current", "--json"]
    ]


def test_root_launcher_reports_missing_venv(root_launcher, tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(root_launcher, "missing_modules", lambda modules=None: ["pydantic"])
    monkeypatch.setattr(root_launcher, "venv_python_path", lambda base=None: None)
    code = root_launcher.ensure_runtime(tmp_path / "quest_cli.py")
    assert code == 1
    assert "missing Python packages" in capsys.readouterr().err


def test_root_launcher_no_reexec_when_dependencies_present(root_launcher, monkeypatch) -> None:
    monkeypatch.setattr(root_launcher, "missing_modules", lambda modules=None: [])
    assert root_launcher.ensure_runtime() is None


# ---------------------------------------------------------------------------
# Real GTNH 2.9.2 instance smoke tests (skipped when the pack is unavailable)
# ---------------------------------------------------------------------------

REAL_INSTANCE = Path(quest_cli.DEFAULT_INSTANCE_DIR)


@pytest.fixture(scope="module")
def real_book():
    if not REAL_INSTANCE.exists():
        pytest.skip("GTNH 2.9.2 instance is not installed on this machine")
    if quest_cli.locate_quest_database(REAL_INSTANCE) is None:
        pytest.skip("GTNH quest database is not present")
    return quest_cli.load_quest_book(REAL_INSTANCE)


def test_real_gtnh_quest_database_loads(real_book) -> None:
    assert real_book.source == "split"
    assert len(real_book.quests) > 3000
    assert len(real_book.chapters) >= 40
    assert len(real_book.lang) > 3000

    root = real_book.quest(0)
    assert root is not None
    assert root.name_en == "Your First Night"
    assert real_book.quest_title(root)[0] == "你的第一个夜晚"
    assert root.prereq_keys == ()
    assert root.key == quest_cli.encode_uuid(0, 0)


def test_real_gtnh_signed_uuid_quest_is_found(real_book) -> None:
    high, low = 2142225562593673653, -8441065433407616811
    signed_key = quest_cli.encode_uuid(high, low)
    assert signed_key == "Hbq2zJcoQbWK20-2A-kI1Q"
    quest = real_book.quest(signed_key)
    assert quest is not None
    assert real_book.quest_title(quest)[0] == "捋顺优先级"


def test_real_gtnh_initial_current_contains_your_first_night(real_book, capsys) -> None:
    progress = quest_cli.merge_progress(real_book, None, None)
    selected = quest_cli.select_current_quests(real_book, progress, limit=10)
    assert any(quest.low == 0 for quest in selected)
    for quest in selected:
        assert quest.is_main
        assert quest.key not in progress.completed
