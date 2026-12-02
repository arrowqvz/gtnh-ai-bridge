#!/usr/bin/env python3
"""Local GTNH 2.9.2 BetterQuesting quest-book reader (``quest_cli.py``).

Everything in this tool runs **locally**: it reads the BetterQuesting 3.8.x
quest database shipped with the GTNH instance and, when the Minecraft client is
running, diffs the progress reported by the loopback bridge
(``GET http://127.0.0.1:17710/quests`` + ``/state``).  No external LLM API is
ever contacted.

Subcommands::

    python quest_cli.py current [--include-side] [--chapter X] [--limit 10] [--json]
    python quest_cli.py detail <quest_id>
    python quest_cli.py search <keyword>
    python quest_cli.py chapters

Data sources (in priority order):

1. ``--instance`` / ``GTNH_INSTANCE_DIR`` (``.env``) / the default GTNH path /
   automatic scanning of common ``.minecraft/versions/GTNH*`` locations.
2. Quest database: split ``config/betterquesting/DefaultQuests/Quests/**/*.json``
   + ``QuestLines/**/*.json`` + ``QuestLinesOrder.txt`` (BetterQuesting 3.8.x),
   with a fallback for the monolithic ``DefaultQuests.json``.
3. Chinese localization: ``config/txloader/forceload/betterquesting/lang/zh_CN.lang``
   (keys are the Base64 UUIDs *without* trailing ``=``; ``%n`` becomes a newline
   and ``\u00a7x`` colour codes are stripped).
4. Progress: live bridge first, then ``saves/<latest>/betterquesting/QuestProgress.json``
   (or ``QuestProgress/**/*.json``); with no progress at all every root quest
   (e.g. *Your First Night*) counts as unlocked.

The module re-executes itself through ``ai-brain/.venv`` when the required third
party packages are not importable, so plain ``python quest_cli.py`` works from
any directory and any interpreter.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Auto-venv bootstrap -- MUST run before importing third party packages
# ---------------------------------------------------------------------------

import argparse
import base64
import binascii
import importlib.util
import json
import os
import re
import struct
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

#: Third party packages that must be importable before continuing.
REQUIRED_MODULES: tuple[str, ...] = ("pydantic", "websockets", "dotenv")

SCRIPT_PATH = Path(__file__).resolve()
AI_BRAIN_DIR = SCRIPT_PATH.parent
WORKSPACE_ROOT = AI_BRAIN_DIR.parent


def venv_python_path(base_dir: Path | None = None) -> Path | None:
    """Return ``<workspace>/ai-brain/.venv/Scripts/python.exe`` when it exists."""

    root = Path(base_dir) if base_dir is not None else AI_BRAIN_DIR
    candidates = (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def missing_modules(modules: Iterable[str] = REQUIRED_MODULES) -> list[str]:
    """Return the subset of *modules* that cannot be imported right now."""

    missing: list[str] = []
    for name in modules:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError, AttributeError):  # pragma: no cover - broken install
            found = False
        if not found:
            missing.append(name)
    return missing


def ensure_runtime(
    argv: Sequence[str] | None = None,
    *,
    script_path: Path | None = None,
    executable: str | None = None,
    call: Callable[[Sequence[str]], int] | None = None,
    venv_python: Path | None = None,
) -> int | None:
    """Re-exec through the workspace virtualenv when dependencies are missing.

    Returns ``None`` when the current interpreter can continue, otherwise the
    exit code the caller should raise ``SystemExit`` with.
    """

    missing = missing_modules()
    if not missing:
        return None

    script = Path(script_path) if script_path is not None else SCRIPT_PATH
    python = Path(executable) if executable is not None else Path(sys.executable)
    if venv_python is None:
        venv_python = venv_python_path(AI_BRAIN_DIR if script_path is None else script.parent)

    if venv_python is not None and Path(venv_python).resolve() != python.resolve():
        runner = call or (lambda command: subprocess.call(list(command)))
        command = [str(venv_python), str(script), *(list(sys.argv[1:] if argv is None else argv))]
        return int(runner(command))

    if venv_python is not None and Path(venv_python).resolve() == python.resolve():
        print(
            "quest_cli: the workspace virtualenv exists but these packages are missing: "
            + ", ".join(missing)
            + ". Recreate it with `python -m venv .venv` + `pip install -e .`.",
            file=sys.stderr,
        )
        return 1

    print(
        "quest_cli: missing Python packages: "
        + ", ".join(missing)
        + f" (no virtualenv found at {AI_BRAIN_DIR / '.venv'}). "
        + "Install them with `pip install -e ai-brain`.",
        file=sys.stderr,
    )
    return 1


_bootstrap_code = ensure_runtime()
if _bootstrap_code is not None:
    raise SystemExit(_bootstrap_code)


# ---------------------------------------------------------------------------
# Third party / project imports (only reachable once the venv is active)
# ---------------------------------------------------------------------------

import asyncio
from brain.bridge_client import BridgeClient, BridgeError  # noqa: E402
from brain.schemas import ActionName, ItemInfo  # noqa: E402

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Default GTNH 2.9.2 instance root fallback (override via ``GTNH_INSTANCE_DIR`` in ``.env`` or ``--instance``).
DEFAULT_INSTANCE_DIR = Path.home() / ".minecraft" / "versions" / "GTNH 2.9.2"

#: Relative locations (inside an instance dir) of the quest database.
QUEST_DB_RELATIVE = Path("config") / "betterquesting" / "DefaultQuests"
QUEST_DB_FILE_RELATIVE = Path("config") / "betterquesting" / "DefaultQuests.json"

#: Relative location of the Chinese BetterQuesting localization.
LANG_RELATIVE = (
    Path("config")
    / "txloader"
    / "forceload"
    / "betterquesting"
    / "lang"
    / "zh_CN.lang"
)

DEFAULT_BRIDGE_HTTP_URL = "http://127.0.0.1:17710"
BRIDGE_ENV_KEYS: tuple[str, ...] = ("GTNH_BRIDGE_HTTP_URL", "BRIDGE_HTTP_URL")

#: Exit codes used by the CLI.
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_INSTANCE = 2
EXIT_NOT_FOUND = 3
EXIT_NO_PROGRESS = 4

#: BQ ``Damage`` sentinel meaning "any metadata value".
ANY_META = 32767

#: BetterQuesting task ids -> short kind used everywhere in this module.
TASK_KINDS: dict[str, str] = {
    "bq_standard:retrieval": "retrieval",
    "bq_standard:optional_retrieval": "optional_retrieval",
    "bq_standard:crafting": "crafting",
    "bq_standard:checkbox": "checkbox",
    "bq_standard:hunt": "hunt",
    "bq_standard:fluid": "fluid",
    "bq_standard:location": "location",
    "bq_standard:meeting": "meeting",
}

#: Task kinds whose ``requiredItems`` must be present in the inventory.
ITEM_TASK_KINDS: frozenset[str] = frozenset({"retrieval", "crafting", "optional_retrieval"})

#: Quest logic values understood by BetterQuesting.
QUEST_LOGICS: frozenset[str] = frozenset({"AND", "OR", "XOR", "NAND", "NOR", "XNOR"})

#: ``§x`` Minecraft formatting codes.
_MC_CODE_RE = re.compile(r"\u00a7[0-9A-FK-ORa-fk-or]")
#: ``"questIDHigh:4"`` -> ``"questIDHigh"``.
_BQ_KEY_SUFFIX_RE = re.compile(r":\d+$")
#: Base64-URL UUID inside a ``QuestLines/<name>-<uuid>`` folder name.
_CHAPTER_DIR_RE = re.compile(r"([A-Za-z0-9_-]{22}=*)$")
_PAIR_RE = re.compile(r"(-?\d+)\s*:\s*(-?\d+)")
_INT_RE = re.compile(r"-?\d+")
#: Hyphen-less ``UUID.toString().replace("-", "")`` form (Java test stubs).
_HEX32_RE = re.compile(r"[0-9a-fA-F]{32}")


# ---------------------------------------------------------------------------
# UUID codec (BetterQuesting ``UuidConverter`` compatible)
# ---------------------------------------------------------------------------


class QuestDataError(RuntimeError):
    """Raised when the quest database / progress files cannot be understood."""


def wrap_int64(value: Any) -> int:
    """Coerce *value* to a signed 64 bit integer (two's complement wrap)."""

    number = int(value)
    return ((number + (1 << 63)) & ((1 << 64) - 1)) - (1 << 63)


def encode_uuid_padded(high: int, low: int) -> str:
    """``(high, low)`` -> 16 byte big-endian -> padded Base64-URL string."""

    raw = struct.pack(">qq", wrap_int64(high), wrap_int64(low))
    return base64.urlsafe_b64encode(raw).decode("ascii")


def encode_uuid(high: int, low: int) -> str:
    """Quest id in ``.lang`` key form: padded Base64-URL **without** ``=``."""

    return encode_uuid_padded(high, low).rstrip("=")


def decode_quest_uuid(value: Any) -> tuple[int, int] | None:
    """Decode any supported quest id form into ``(high, low)``.

    Accepts ``"high:low"``, a bare numeric id (``high = 0``), the padded and
    unpadded Base64-URL UUID forms, and standard Base64.
    """

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int,)):
        return 0, wrap_int64(value)

    text = str(value).strip()
    if not text:
        return None
    pair = _PAIR_RE.fullmatch(text)
    if pair:
        return wrap_int64(pair.group(1)), wrap_int64(pair.group(2))
    if _INT_RE.fullmatch(text):
        return 0, wrap_int64(text)
    if _HEX32_RE.fullmatch(text):
        # ``UUID.toString().replace("-", "")``: 128 bit big-endian hex.
        return wrap_int64(int(text[:16], 16)), wrap_int64(int(text[16:], 16))

    candidate = text.replace("-", "+").replace("_", "/").rstrip("=")
    candidate += "=" * (-len(candidate) % 4)
    try:
        raw = base64.b64decode(candidate, validate=False)
    except (binascii.Error, ValueError):
        return None
    if len(raw) != 16:
        return None
    high, low = struct.unpack(">qq", raw)
    return high, low


def quest_key(high: int, low: int) -> str:
    """Canonical internal quest key (Base64-URL, no padding)."""

    return encode_uuid(high, low)


def normalize_quest_key(value: Any) -> str | None:
    """Normalise any quest id representation to the canonical 22 char key."""

    decoded = decode_quest_uuid(value)
    if decoded is None:
        return None
    return quest_key(*decoded)


def numeric_quest_id(high: int, low: int) -> str:
    """Human readable numeric quest id (``42`` or ``high:low``)."""

    return str(low) if high == 0 else f"{high}:{low}"


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def strip_minecraft_colors(text: str) -> str:
    """Remove ``§x`` Minecraft formatting codes."""

    return _MC_CODE_RE.sub("", text)


def clean_text(text: Any) -> str:
    """Normalise quest text: ``%n`` -> newline, strip colour codes, trim."""

    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    text = text.replace("%n", "\n")
    text = text.replace("\\n", "\n")
    text = strip_minecraft_colors(text)
    return text.strip()


def description_points(text: str, *, limit: int = 3, width: int = 110) -> list[str]:
    """Extract the first *limit* non-empty lines of a quest description."""

    points: list[str] = []
    for raw in clean_text(text).splitlines():
        line = " ".join(raw.split())
        if not line:
            continue
        if len(line) > width:
            line = line[: width - 1] + "…"
        points.append(line)
        if len(points) >= limit:
            break
    return points


def as_bool(value: Any) -> bool:
    """Interpret BQ's ``0``/``1``/``true``/``"AND"`` flags as a boolean."""

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "y"}
    return bool(value)


def strip_bq_suffix(key: Any) -> str:
    """``"questIDHigh:4"`` -> ``"questIDHigh"`` (BetterQuesting NBT tags)."""

    return _BQ_KEY_SUFFIX_RE.sub("", str(key))


def normalize_bq_mapping(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of *mapping* with the ``:<type>`` NBT suffix removed."""

    return {strip_bq_suffix(key): value for key, value in mapping.items()}


def bq_value(mapping: Any, *names: str, default: Any = None) -> Any:
    """Look up *names* in a BetterQuesting mapping, ignoring ``:type`` suffixes."""

    if not isinstance(mapping, Mapping):
        return default
    normalised = normalize_bq_mapping(mapping)
    for name in names:
        if name in normalised:
            return normalised[name]
    return default


def _mapping_values(mapping: Any) -> list[Any]:
    """Return the values of a ``{"0:10": {...}}`` BQ collection (or a list)."""

    if isinstance(mapping, Mapping):
        return [value for value in mapping.values() if isinstance(value, Mapping)]
    if isinstance(mapping, (list, tuple)):
        return [value for value in mapping if isinstance(value, Mapping)]
    return []


# ---------------------------------------------------------------------------
# Chinese localization (``zh_CN.lang``)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LangEntry:
    """One localized quest / quest line name + description."""

    name: str = ""
    desc: str = ""

    def __bool__(self) -> bool:
        return bool(self.name or self.desc)


@dataclass(slots=True)
class LangDatabase:
    """Parsed ``betterquesting`` ``.lang`` file."""

    quest_names: dict[str, str] = field(default_factory=dict)
    quest_descs: dict[str, str] = field(default_factory=dict)
    line_names: dict[str, str] = field(default_factory=dict)
    line_descs: dict[str, str] = field(default_factory=dict)
    path: Path | None = None

    # -- loading ---------------------------------------------------------

    @classmethod
    def load(cls, path: str | Path) -> "LangDatabase":
        """Parse *path*; unknown lines are ignored instead of aborting."""

        database = cls(path=Path(path))
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:  # pragma: no cover - unreadable file
            raise QuestDataError(f"cannot read language file {path}: {exc}") from exc

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("betterquesting.questline."):
                rest = line[len("betterquesting.questline."):]
                database._store(rest, database.line_names, database.line_descs)
            elif line.startswith("betterquesting.quest."):
                rest = line[len("betterquesting.quest."):]
                database._store(rest, database.quest_names, database.quest_descs)
        return database

    @staticmethod
    def _store(rest: str, names: dict[str, str], descs: dict[str, str]) -> None:
        """Store ``<base64 uuid>.name=value`` / ``.desc=value`` entries.

        The identifier may contain ``=`` padding, so the field marker is located
        instead of splitting on the first ``=``.
        """

        markers = [
            (rest.find(marker), marker)
            for marker in (".name=", ".desc=")
            if rest.find(marker) > 0
        ]
        if not markers:
            return
        index, marker = min(markers)
        identifier = rest[:index].strip()
        value = rest[index + len(marker):]
        if not identifier:
            return
        # The id is stored without trailing '=' but tolerate padded ids too.
        key = normalize_quest_key(identifier)
        if key is None:  # not a 16 byte UUID -> ignore junk lines
            return
        target = names if marker == ".name=" else descs
        target.setdefault(key, clean_text(value))

    @classmethod
    def empty(cls) -> "LangDatabase":
        return cls()

    # -- lookups ---------------------------------------------------------

    def __len__(self) -> int:
        return len(self.quest_names) + len(self.line_names)

    def quest(self, key: Any) -> LangEntry:
        """Localized quest entry for a canonical / raw key."""

        canonical = normalize_quest_key(key) or str(key)
        return LangEntry(
            name=self.quest_names.get(canonical, ""),
            desc=self.quest_descs.get(canonical, ""),
        )

    def questline(self, key: Any) -> LangEntry:
        """Localized quest line entry for a canonical / raw key."""

        canonical = normalize_quest_key(key) or str(key)
        return LangEntry(
            name=self.line_names.get(canonical, ""),
            desc=self.line_descs.get(canonical, ""),
        )


# ---------------------------------------------------------------------------
# Quest model
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RequiredItem:
    """One item stack required by a task (or granted by a reward)."""

    item_id: str = ""
    meta: int = 0
    count: int = 1
    ore_dict: str = ""

    @property
    def any_meta(self) -> bool:
        return self.meta == ANY_META

    @property
    def registry(self) -> str:
        """``modid:name:meta`` form used in the CLI output."""

        if self.item_id:
            return f"{self.item_id}:*" if self.any_meta else f"{self.item_id}:{self.meta}"
        if self.ore_dict:
            return f"ore:{self.ore_dict}"
        return "?"

    @property
    def identity(self) -> tuple[str, ...]:
        """Key used to aggregate duplicate requirements."""

        if self.item_id:
            return ("item", self.item_id.lower(), "*" if self.any_meta else str(self.meta))
        return ("ore", self.ore_dict.lower())

    def label(self) -> str:
        parts = [self.registry]
        if self.ore_dict:
            parts.append(f"OreDict={self.ore_dict}")
        return f"{' '.join(parts)} x{self.count}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "item": self.item_id,
            "meta": self.meta,
            "count": self.count,
            "ore_dict": self.ore_dict,
            "registry": self.registry,
            "any_meta": self.any_meta,
        }


@dataclass(frozen=True, slots=True)
class RequiredFluid:
    """One fluid required by a ``bq_standard:fluid`` task."""

    fluid: str
    amount: int = 0

    def label(self) -> str:
        return f"{self.fluid} x{self.amount}mB"

    def to_dict(self) -> dict[str, Any]:
        return {"fluid": self.fluid, "amount": self.amount}


@dataclass(frozen=True, slots=True)
class QuestTask:
    """One BetterQuesting task attached to a quest."""

    task_id: str
    kind: str
    items: tuple[RequiredItem, ...] = ()
    fluids: tuple[RequiredFluid, ...] = ()
    target: str = ""
    required: int = 0
    optional: bool = False

    def label(self) -> str:
        if self.kind in ITEM_TASK_KINDS and self.items:
            return ", ".join(item.label() for item in self.items)
        if self.kind == "fluid" and self.fluids:
            return ", ".join(fluid.label() for fluid in self.fluids)
        if self.kind == "hunt":
            return f"击杀 {self.target or '?'} x{self.required}"
        if self.kind == "checkbox":
            return "手动勾选确认"
        if self.kind == "location":
            return "前往指定坐标 / 维度"
        return self.task_id or self.kind

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "kind": self.kind,
            "optional": self.optional,
            "items": [item.to_dict() for item in self.items],
            "fluids": [fluid.to_dict() for fluid in self.fluids],
            "target": self.target,
            "required": self.required,
        }


@dataclass(slots=True)
class Quest:
    """One quest parsed from the BetterQuesting database."""

    high: int
    low: int
    name_en: str = ""
    desc_en: str = ""
    is_main: bool = False
    logic: str = "AND"
    prereq_keys: tuple[str, ...] = ()
    implicit_keys: tuple[str, ...] = ()
    tasks: tuple[QuestTask, ...] = ()
    rewards: tuple[RequiredItem, ...] = ()
    chapters: tuple[str, ...] = ()
    positions: dict[str, tuple[int, int]] = field(default_factory=dict)

    # -- identity --------------------------------------------------------

    @property
    def key(self) -> str:
        return quest_key(self.high, self.low)

    @property
    def key_padded(self) -> str:
        return encode_uuid_padded(self.high, self.low)

    @property
    def numeric_id(self) -> str:
        return numeric_quest_id(self.high, self.low)

    @property
    def all_prereq_keys(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.prereq_keys, *self.implicit_keys)))

    # -- derived data ----------------------------------------------------

    @property
    def item_requirements(self) -> tuple[RequiredItem, ...]:
        items: list[RequiredItem] = []
        for task in self.tasks:
            if task.kind in ITEM_TASK_KINDS:
                items.extend(task.items)
        return tuple(items)

    @property
    def primary_chapter(self) -> str | None:
        return self.chapters[0] if self.chapters else None

    def position_in(self, chapter_key: str) -> tuple[int, int]:
        return self.positions.get(chapter_key, (0, 0))

    def to_row(self) -> dict[str, Any]:
        """Compact representation used by the search command."""

        return {
            "id": self.key,
            "numeric_id": self.numeric_id,
            "name_en": self.name_en,
            "is_main": self.is_main,
            "chapters": list(self.chapters),
            "logic": self.logic,
        }


@dataclass(frozen=True, slots=True)
class Chapter:
    """One BetterQuesting quest line / chapter."""

    key: str
    name_en: str = ""
    order: int = 0

    @property
    def numeric_id(self) -> str:
        decoded = decode_quest_uuid(self.key)
        if decoded is None:  # pragma: no cover - defensive
            return "?"
        return numeric_quest_id(*decoded)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.key,
            "numeric_id": self.numeric_id,
            "name_en": self.name_en,
            "order": self.order,
        }


@dataclass(slots=True)
class QuestBook:
    """Fully loaded quest database plus localization."""

    quests: dict[str, Quest] = field(default_factory=dict)
    chapters: list[Chapter] = field(default_factory=list)
    lang: LangDatabase = field(default_factory=LangDatabase.empty)
    source: str = "none"
    database_path: Path | None = None
    instance_dir: Path | None = None
    _chapter_index: dict[str, Chapter] = field(default_factory=dict)
    _ordered: list[Quest] | None = None

    def __post_init__(self) -> None:
        self._chapter_index = {chapter.key: chapter for chapter in self.chapters}
        self._ordered = None

    # -- lookups ---------------------------------------------------------

    def quest(self, identifier: Any) -> Quest | None:
        """Resolve a quest by any id form (Base64, numeric, ``high:low``)."""

        canonical = normalize_quest_key(identifier)
        if canonical is not None and canonical in self.quests:
            return self.quests[canonical]
        return None

    def find_quests(self, keyword: str) -> list[Quest]:
        """Search quests by (partial) title, id or description."""

        needle = keyword.strip().casefold()
        if not needle:
            return []
        matches: list[Quest] = []
        for quest in self.ordered_quests():
            haystacks = (
                quest.name_en.casefold(),
                self.lang.quest(quest.key).name.casefold(),
                quest.desc_en.casefold(),
                self.lang.quest(quest.key).desc.casefold(),
                quest.key.casefold(),
                quest.key_padded.casefold(),
                quest.numeric_id,
            )
            if any(needle in haystack for haystack in haystacks):
                matches.append(quest)
        return matches

    def chapter_title(self, chapter: Chapter | None) -> tuple[str, str]:
        """Return ``(chinese, english)`` for *chapter*."""

        if chapter is None:
            return "", ""
        localized = self.lang.questline(chapter.key).name
        english = chapter.name_en or chapter.key
        return localized or english, english

    def quest_title(self, quest: Quest) -> tuple[str, str]:
        """Return ``(chinese, english)`` for *quest*."""

        localized = self.lang.quest(quest.key).name
        return localized or quest.name_en, quest.name_en

    def quest_desc(self, quest: Quest) -> str:
        """Localized description when available, English otherwise."""

        localized = self.lang.quest(quest.key).desc
        return localized or quest.desc_en

    def chapter_of(self, quest: Quest) -> Chapter | None:
        """Primary chapter of *quest* (positions decide membership)."""

        for key in quest.chapters:
            chapter = self._chapter_index.get(key)
            if chapter is not None:
                return chapter
        return None

    def chapter_matches(self, spec: str) -> set[str]:
        """Return the chapter keys selected by a ``--chapter`` filter."""

        needle = spec.strip().casefold()
        if not needle:
            return set()
        selected: set[str] = set()
        canonical = normalize_quest_key(needle)
        for chapter in self.chapters:
            names = (
                chapter.key.casefold(),
                chapter.numeric_id,
                chapter.name_en.casefold(),
                self.lang.questline(chapter.key).name.casefold(),
            )
            if canonical is not None and chapter.key == canonical:
                selected.add(chapter.key)
                continue
            if any(needle in name for name in names if name):
                selected.add(chapter.key)
        return selected

    # -- ordering --------------------------------------------------------

    def ordered_quests(self) -> list[Quest]:
        """All quests sorted by chapter order then on-board position."""

        if self._ordered is None:
            order = {chapter.key: chapter.order for chapter in self.chapters}
            fallback = len(self.chapters) + 1

            def sort_key(quest: Quest) -> tuple[int, int, int, int, int]:
                chapter_key = quest.primary_chapter
                chapter_order = order.get(chapter_key, fallback) if chapter_key else fallback
                x, y = quest.position_in(chapter_key) if chapter_key else (0, 0)
                return (chapter_order, int(y), int(x), quest.high, quest.low)

            self._ordered = sorted(self.quests.values(), key=sort_key)
        return list(self._ordered)


# ---------------------------------------------------------------------------
# Quest database parsing
# ---------------------------------------------------------------------------


def parse_item_stack(document: Any) -> RequiredItem | None:
    """Parse one ``{"id:8": ..., "Damage:2": ..., "Count:3": ...}`` stack."""

    if not isinstance(document, Mapping):
        return None
    item_id = bq_value(document, "id", "item", "Item", default="")
    ore_dict = bq_value(document, "OreDict", "oreDict", "ore", default="")
    damage = bq_value(document, "Damage", "damage", "meta", default=0)
    count = bq_value(document, "Count", "count", "amount", default=1)
    item_id = str(item_id or "").strip()
    ore_dict = str(ore_dict or "").strip()
    if not item_id and not ore_dict:
        return None
    try:
        meta = int(damage if damage is not None else 0)
    except (TypeError, ValueError):
        meta = 0
    try:
        amount = int(count if count is not None else 1)
    except (TypeError, ValueError):
        amount = 1
    return RequiredItem(
        item_id=item_id,
        meta=meta,
        count=max(1, amount),
        ore_dict=ore_dict,
    )


def parse_item_collection(collection: Any) -> tuple[RequiredItem, ...]:
    """Parse a mapping/list of item stacks (``requiredItems:9`` style)."""

    items: list[RequiredItem] = []
    if isinstance(collection, Mapping):
        for value in collection.values():
            stack = parse_item_stack(value)
            if stack is not None:
                items.append(stack)
    elif isinstance(collection, (list, tuple)):
        for value in collection:
            stack = parse_item_stack(value)
            if stack is not None:
                items.append(stack)
    return tuple(items)


def parse_fluid_collection(collection: Any) -> tuple[RequiredFluid, ...]:
    """Parse ``requiredFluids:9`` (``FluidName:8`` + ``Amount:3``)."""

    fluids: list[RequiredFluid] = []
    for entry in _mapping_values(collection):
        name = bq_value(entry, "FluidName", "fluid", "fluidName", default="")
        amount = bq_value(entry, "Amount", "amount", default=0)
        if not name:
            continue
        try:
            amount_value = int(amount or 0)
        except (TypeError, ValueError):
            amount_value = 0
        fluids.append(RequiredFluid(fluid=str(name), amount=amount_value))
    return tuple(fluids)


def parse_task(document: Any) -> QuestTask | None:
    """Parse one entry of ``tasks:9``."""

    if not isinstance(document, Mapping):
        return None
    task_id = str(bq_value(document, "taskID", "taskId", default="") or "")
    kind = TASK_KINDS.get(task_id.lower(), "unknown")
    required = bq_value(document, "required", "Required", default=0)
    try:
        required_count = int(required or 0)
    except (TypeError, ValueError):
        required_count = 0
    return QuestTask(
        task_id=task_id,
        kind=kind,
        items=parse_item_collection(bq_value(document, "requiredItems", "items", default={})),
        fluids=parse_fluid_collection(bq_value(document, "requiredFluids", default={})),
        target=str(bq_value(document, "target", default="") or ""),
        required=required_count,
        optional=kind == "optional_retrieval" or as_bool(bq_value(document, "optional", default=0)),
    )


def parse_tasks(document: Any) -> tuple[QuestTask, ...]:
    tasks = [task for task in (parse_task(value) for value in _mapping_values(document)) if task]
    return tuple(tasks)


def parse_rewards(document: Any) -> tuple[RequiredItem, ...]:
    """Parse the item stacks handed out by ``rewards:9``."""

    rewards: list[RequiredItem] = []
    for reward in _mapping_values(document):
        stacks = bq_value(reward, "rewards", default={})
        rewards.extend(parse_item_collection(stacks))
        rewards.extend(parse_item_collection(bq_value(reward, "choices", default={})))
    return tuple(rewards)


def _prerequisite_entries(document: Any) -> list[tuple[str, bool]]:
    """Return ``(quest_key, implicit)`` for every prerequisite entry."""

    entries: list[tuple[str, bool]] = []
    for entry in _mapping_values(bq_value(document, "preRequisites", "prerequisites", default={})):
        high = bq_value(entry, "questIDHigh", "questIDHigh:4", default=None)
        low = bq_value(entry, "questIDLow", "questIDLow:4", default=None)
        key: str | None = None
        if high is not None and low is not None:
            key = quest_key(int(high), int(low))
        else:
            key = normalize_quest_key(bq_value(entry, "questID", "id", default=None))
        if key is None:
            continue
        implicit = as_bool(bq_value(entry, "type", "Type", default=0))
        entries.append((key, implicit))
    return entries


def _quest_properties(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the ``properties:10.betterquesting:10`` payload of a quest."""

    properties = bq_value(document, "properties", default={})
    if not isinstance(properties, Mapping):
        return {}
    betterquesting = bq_value(properties, "betterquesting", default=None)
    if isinstance(betterquesting, Mapping):
        return betterquesting
    return properties


def parse_quest(document: Any) -> Quest | None:
    """Parse one BetterQuesting quest document (split file or array entry)."""

    if not isinstance(document, Mapping):
        return None
    high = bq_value(document, "questIDHigh", default=None)
    low = bq_value(document, "questIDLow", default=None)
    if high is not None and low is not None:
        high_value, low_value = wrap_int64(high), wrap_int64(low)
    else:
        decoded = decode_quest_uuid(bq_value(document, "questID", "id", default=None))
        if decoded is None:
            return None
        high_value, low_value = decoded

    properties = _quest_properties(document)
    prerequisites = _prerequisite_entries(document)
    prereq_keys = tuple(key for key, implicit in prerequisites if not implicit)
    implicit_keys = tuple(key for key, implicit in prerequisites if implicit)
    logic = str(bq_value(properties, "questLogic", default="AND") or "AND").strip().upper()
    if logic not in QUEST_LOGICS:  # pragma: no cover - defensive
        logic = "AND"

    return Quest(
        high=high_value,
        low=low_value,
        name_en=clean_text(bq_value(properties, "name", default="")),
        desc_en=clean_text(bq_value(properties, "desc", default="")),
        is_main=as_bool(bq_value(properties, "isMain", default=0)),
        logic=logic,
        prereq_keys=prereq_keys,
        implicit_keys=implicit_keys,
        tasks=parse_tasks(bq_value(document, "tasks", default={})),
        rewards=parse_rewards(bq_value(document, "rewards", default={})),
    )


def chapter_key_from_dirname(folder: str) -> str | None:
    """Extract the quest line UUID from ``<sanitised name>-<base64 uuid>``."""

    match = _CHAPTER_DIR_RE.search(str(folder).strip())
    if match is None:
        return None
    return normalize_quest_key(match.group(1))


def parse_quest_line(document: Any) -> tuple[str, str, dict[str, tuple[int, int]]] | None:
    """Parse a ``QuestLine.json`` / monolithic quest line document."""

    if not isinstance(document, Mapping):
        return None
    high = bq_value(document, "questLineIDHigh", default=None)
    low = bq_value(document, "questLineIDLow", default=None)
    if high is not None and low is not None:
        key = quest_key(int(high), int(low))
    else:
        key = normalize_quest_key(bq_value(document, "questLineID", "id", default=None))
    if key is None:
        return None

    properties = bq_value(document, "properties", default={})
    if isinstance(properties, Mapping):
        betterquesting = bq_value(properties, "betterquesting", default=None)
        if isinstance(betterquesting, Mapping):
            properties = betterquesting
    name = clean_text(bq_value(properties, "name", "name:8", default=""))

    positions: dict[str, tuple[int, int]] = {}
    for entry in _mapping_values(bq_value(document, "quests", default={})):
        qhigh = bq_value(entry, "questIDHigh", default=None)
        qlow = bq_value(entry, "questIDLow", default=None)
        if qhigh is None or qlow is None:
            continue
        pos_x = bq_value(entry, "x", default=0)
        pos_y = bq_value(entry, "y", default=0)
        try:
            positions[quest_key(int(qhigh), int(qlow))] = (int(pos_x or 0), int(pos_y or 0))
        except (TypeError, ValueError):  # pragma: no cover - defensive
            positions[quest_key(int(qhigh), int(qlow))] = (0, 0)
    return key, name, positions


def parse_quest_lines_order(path: str | Path) -> list[tuple[str, str]]:
    """Parse ``QuestLinesOrder.txt`` (``<base64 uuid>: <name>`` per line)."""

    entries: list[tuple[str, str]] = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return entries
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        identifier, _, name = line.partition(":")
        key = normalize_quest_key(identifier.strip())
        if key is None:
            continue
        entries.append((key, clean_text(name)))
    return entries


def _sort_quests_document(document: Any) -> list[Mapping[str, Any]]:
    """Return the quest documents of a monolithic ``DefaultQuests.json``."""

    if isinstance(document, Mapping):
        collection = bq_value(document, "quests", "questDatabase", default={})
    else:
        collection = document
    return _mapping_values(collection)


def load_monolithic_quests(path: str | Path) -> tuple[dict[str, Quest], list[Chapter], str]:
    """Load a monolithic ``DefaultQuests.json`` (pre 3.8 fallback)."""

    try:
        document = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        raise QuestDataError(f"cannot read {path}: {exc}") from exc

    quests: dict[str, Quest] = {}
    for entry in _sort_quests_document(document):
        quest = parse_quest(entry)
        if quest is not None:
            quests.setdefault(quest.key, quest)

    chapters: list[Chapter] = []
    line_documents = _mapping_values(bq_value(document, "questLines", default={}) if isinstance(document, Mapping) else [])
    for line_document in line_documents:
        parsed = parse_quest_line(line_document)
        if parsed is None:
            continue
        key, name, positions = parsed
        chapters.append(Chapter(key=key, name_en=name, order=len(chapters)))
        for quest_key_value, position in positions.items():
            quest = quests.get(quest_key_value)
            if quest is not None:
                quest.positions.setdefault(key, position)

    if not chapters and isinstance(document, Mapping):
        # Fall back to the order file when it is shipped next to the database.
        order_path = Path(path).with_name("QuestLinesOrder.txt")
        for key, name in parse_quest_lines_order(order_path):
            chapters.append(Chapter(key=key, name_en=name, order=len(chapters)))

    _assign_chapters(quests, chapters)
    return quests, chapters, "monolithic"


def load_split_quests(database_dir: str | Path) -> tuple[dict[str, Quest], list[Chapter], str]:
    """Load the BetterQuesting 3.8.x split directory format."""

    db_dir = Path(database_dir)
    quests_dir = db_dir / "Quests"
    lines_dir = db_dir / "QuestLines"
    order_file = db_dir / "QuestLinesOrder.txt"

    quests: dict[str, Quest] = {}
    if quests_dir.is_dir():
        for path in sorted(quests_dir.rglob("*.json")):
            try:
                document = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            quest = parse_quest(document)
            if quest is not None:
                quests.setdefault(quest.key, quest)

    line_names: dict[str, str] = {}
    chapter_positions: dict[str, dict[str, tuple[int, int]]] = {}
    if lines_dir.is_dir():
        for path in sorted(lines_dir.rglob("*.json")):
            try:
                document = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, json.JSONDecodeError):
                continue
            parsed_line = parse_quest_line(document)
            if parsed_line is not None:
                key, name, positions = parsed_line
                if name:
                    line_names[key] = name
                chapter_positions.setdefault(key, {}).update(positions)
                continue
            # Plain positioning file: the chapter is encoded in the folder name.
            chapter_key = chapter_key_from_dirname(path.parent.name)
            if chapter_key is None:
                continue
            high = bq_value(document, "questIDHigh", default=None)
            low = bq_value(document, "questIDLow", default=None)
            if high is None or low is None:
                continue
            try:
                position = (int(bq_value(document, "x", default=0) or 0), int(bq_value(document, "y", default=0) or 0))
            except (TypeError, ValueError):
                position = (0, 0)
            chapter_positions.setdefault(chapter_key, {})[quest_key(int(high), int(low))] = position
            line_names.setdefault(chapter_key, "")

    ordered: list[tuple[str, str]] = parse_quest_lines_order(order_file)
    seen: set[str] = set()
    chapters: list[Chapter] = []
    for key, name in ordered:
        if key in seen:
            continue
        seen.add(key)
        chapters.append(
            Chapter(key=key, name_en=name or line_names.get(key, ""), order=len(chapters))
        )
    for key in sorted(chapter_positions):
        if key in seen:
            continue
        seen.add(key)
        chapters.append(Chapter(key=key, name_en=line_names.get(key, ""), order=len(chapters)))

    for chapter in chapters:
        for quest_key_value, position in chapter_positions.get(chapter.key, {}).items():
            quest = quests.get(quest_key_value)
            if quest is not None:
                quest.positions.setdefault(chapter.key, position)

    _assign_chapters(quests, chapters)
    return quests, chapters, "split"


def _assign_chapters(quests: Mapping[str, Quest], chapters: Sequence[Chapter]) -> None:
    """Fill ``Quest.chapters`` in quest line order."""

    ordering = {chapter.key: chapter.order for chapter in chapters}
    for quest in quests.values():
        keys = tuple(sorted(quest.positions, key=lambda key: ordering.get(key, 1 << 30)))
        quest.chapters = keys


def locate_quest_database(instance_dir: str | Path) -> Path | None:
    """Return the quest database file/directory of *instance_dir* (or ``None``)."""

    root = Path(instance_dir)
    if not root.exists():
        return None
    if root.is_file():
        return root if root.suffix.lower() == ".json" else None

    direct_candidates = (
        root / QUEST_DB_RELATIVE,
        root / QUEST_DB_FILE_RELATIVE,
        root / "betterquesting" / "DefaultQuests",
        root / "DefaultQuests",
        root / "DefaultQuests.json",
    )
    for candidate in direct_candidates:
        if candidate.exists():
            return candidate

    versions = root / "versions"
    if versions.is_dir():
        for version in sorted((path for path in versions.iterdir() if path.is_dir()), key=lambda path: path.name):
            for candidate in (
                version / QUEST_DB_RELATIVE,
                version / QUEST_DB_FILE_RELATIVE,
                version / "betterquesting" / "DefaultQuests",
            ):
                if candidate.exists():
                    return candidate
    return None


def find_language_file(
    instance_dir: str | Path | None,
    database_path: Path | None = None,
    explicit: str | Path | None = None,
) -> Path | None:
    """Locate ``zh_CN.lang`` for *instance_dir* / *database_path*."""

    if explicit is not None:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None

    roots: list[Path] = []
    if instance_dir is not None:
        roots.append(Path(instance_dir))
    if database_path is not None:
        database = Path(database_path)
        base = database if database.is_dir() else database.parent
        for parent in (base, *base.parents):
            if parent.name == "betterquesting":  # pragma: no branch - lookup helper
                roots.append(parent.parent.parent)
                break

    for root in roots:
        candidate = root / LANG_RELATIVE
        if candidate.is_file():
            return candidate
    return None


def load_quest_book(
    instance_dir: str | Path,
    *,
    database_path: str | Path | None = None,
    lang_path: str | Path | None = None,
) -> QuestBook:
    """Load the quest database + localization of *instance_dir*."""

    instance = Path(instance_dir).expanduser()
    if database_path is not None:
        database: Path | None = Path(database_path).expanduser()
    else:
        database = locate_quest_database(instance)
    if database is None or not database.exists():
        raise QuestDataError(
            f"未找到 BetterQuesting 任务数据库: {instance} "
            f"(期望 {QUEST_DB_RELATIVE} 或 {QUEST_DB_FILE_RELATIVE})"
        )

    if database.is_dir():
        if (database / "Quests").is_dir() or (database / "QuestLines").is_dir():
            quests, chapters, source = load_split_quests(database)
        elif (database / "DefaultQuests.json").is_file():
            quests, chapters, source = load_monolithic_quests(database / "DefaultQuests.json")
        else:
            quests, chapters, source = {}, [], "empty"
    else:
        quests, chapters, source = load_monolithic_quests(database)

    if not quests:
        raise QuestDataError(f"任务数据库为空或无法解析: {database}")

    actual_lang = find_language_file(instance, database, lang_path)
    lang = LangDatabase.load(actual_lang) if actual_lang is not None else LangDatabase.empty()

    return QuestBook(
        quests=quests,
        chapters=chapters,
        lang=lang,
        source=source,
        database_path=database,
        instance_dir=instance,
    )


# ---------------------------------------------------------------------------
# Instance discovery
# ---------------------------------------------------------------------------


class InstanceNotFoundError(QuestDataError):
    """Raised when no usable GTNH instance directory can be discovered."""


def parse_env_file(path: str | Path) -> dict[str, str]:
    """Parse a ``.env`` style file into a dict (no interpolation)."""

    values: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return values
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_env_values(workspace_root: str | Path | None = None) -> dict[str, str]:
    """Read ``.env.example`` then ``.env`` from the workspace root."""

    root = Path(workspace_root) if workspace_root is not None else WORKSPACE_ROOT
    values: dict[str, str] = {}
    for name in (".env.example", ".env"):
        path = root / name
        if path.is_file():
            values.update(parse_env_file(path))
    return values


def env_lookup(env: Mapping[str, str], file_values: Mapping[str, str], *names: str) -> str | None:
    """Process environment wins over ``.env`` file values."""

    for name in names:
        value = env.get(name)
        if value:
            return str(value)
    for name in names:
        value = file_values.get(name)
        if value:
            return str(value)
    return None


def common_instance_candidates(workspace_root: str | Path | None = None) -> list[Path]:
    """Common ``.minecraft`` / launcher locations that may hold GTNH instances."""

    roots: list[Path] = []
    home = Path.home()
    roots.extend([home / ".minecraft", home / "Documents" / ".minecraft"])
    appdata = os.environ.get("APPDATA")
    if appdata:
        appdata_path = Path(appdata)
        roots.extend(
            [
                appdata_path / ".minecraft",
                appdata_path / "PrismLauncher" / "instances",
                appdata_path / "MultiMC" / "instances",
                appdata_path / "com.modrinth.theseus" / "meta" / "instances",
            ]
        )
    if workspace_root is not None:
        roots.append(Path(workspace_root) / ".minecraft")

    patterns = (
        "versions/GTNH*",
        "instances/*/.minecraft/versions/GTNH*",
        "instances/*/minecraft/versions/GTNH*",
        "*/.minecraft/versions/GTNH*",
        "versions/GT New Horizons*",
    )
    found: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for pattern in patterns:
            try:
                matches = sorted(root.glob(pattern))
            except OSError:  # pragma: no cover - unreadable directory
                continue
            for match in matches:
                if match.is_dir() and match not in found:
                    found.append(match)
    return found


def discover_instance_dir(
    explicit: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    workspace_root: str | Path | None = None,
) -> Path:
    """Resolve the GTNH instance directory (``--instance`` > ``.env`` > auto).

    Raises :class:`InstanceNotFoundError` with a helpful message when nothing
    usable is found.
    """

    environment = dict(os.environ) if env is None else dict(env)
    file_values = load_env_values(workspace_root)
    workspace = Path(workspace_root) if workspace_root is not None else WORKSPACE_ROOT

    configured = explicit or env_lookup(environment, file_values, "GTNH_INSTANCE_DIR")
    if configured:
        candidate = Path(str(configured)).expanduser()
        if not candidate.exists():
            raise InstanceNotFoundError(f"GTNH 实例目录不存在: {candidate}")
        if locate_quest_database(candidate) is None:
            raise InstanceNotFoundError(
                f"GTNH 实例目录中没有任务数据库: {candidate} "
                f"(期望 {QUEST_DB_RELATIVE} 或 {QUEST_DB_FILE_RELATIVE})"
            )
        return candidate

    if DEFAULT_INSTANCE_DIR.exists() and locate_quest_database(DEFAULT_INSTANCE_DIR) is not None:
        return DEFAULT_INSTANCE_DIR

    for candidate in common_instance_candidates(workspace):
        if locate_quest_database(candidate) is not None:
            return candidate

    raise InstanceNotFoundError(
        "未能自动发现 GTNH 2.9.2 实例目录。请使用 --instance <路径> "
        "或在 .env 中设置 GTNH_INSTANCE_DIR。"
    )


# ---------------------------------------------------------------------------
# Progress: live bridge + local save file
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ProgressSnapshot:
    """Unified progress view merged from the bridge and/or the save file."""

    completed: set[str] = field(default_factory=set)
    unlocked: set[str] = field(default_factory=set)
    claimable: set[str] = field(default_factory=set)
    claimed: set[str] = field(default_factory=set)
    inventory: list[ItemInfo] = field(default_factory=list)
    source: str = "none"
    world: str = ""
    save_path: Path | None = None
    bridge_available: bool = False

    def __bool__(self) -> bool:
        return bool(self.completed or self.unlocked or self.claimable)

    @property
    def available(self) -> bool:
        return self.source != "none"

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "world": self.world,
            "save_path": str(self.save_path) if self.save_path else None,
            "bridge_available": self.bridge_available,
            "completed_count": len(self.completed),
            "unlocked_count": len(self.unlocked),
            "claimable_count": len(self.claimable),
            "inventory_slots": len(self.inventory),
        }


def parse_quest_id_set(values: Any) -> set[str]:
    """Normalise a bridge/save id collection into canonical quest keys."""

    found: set[str] = set()
    if values is None:
        return found
    if isinstance(values, Mapping):
        for key, value in values.items():
            # ``{"<id>": true}`` maps and id -> flag maps are both accepted.
            normalized = normalize_quest_key(key)
            if normalized is not None:
                if isinstance(value, (bool, int, float)) and not as_bool(value):
                    continue
                found.add(normalized)
                continue
            if isinstance(value, (list, tuple, set)):
                found |= parse_quest_id_set(value)
        return found
    if isinstance(values, (str, int)):
        normalized = normalize_quest_key(values)
        if normalized is not None:
            found.add(normalized)
        return found
    if isinstance(values, Iterable):
        for value in values:
            found |= parse_quest_id_set(value)
    return found


_COMPLETED_KEYS = ("completed", "isComplete", "complete", "done", "finished")
_CLAIMED_KEYS = ("claimed", "isClaimed", "rewardClaimed")


def parse_progress_document(
    payload: Any,
    *,
    default_completed: bool = True,
) -> tuple[set[str], set[str]]:
    """Parse one ``QuestProgress`` document into ``(completed, claimed)`` sets.

    Handles the flat ``completedIds`` / ``unlockedIds`` / ``claimableIds``
    collections, BQ's list of progress records (with or without explicit
    ``completed`` flags) and the ``{"quests:9": {...}}`` container shape.
    """

    completed: set[str] = set()
    claimed: set[str] = set()

    def apply_flags(identifier: str, flags: Mapping[str, Any], default: bool) -> None:
        marked = {key: as_bool(flags[key]) for key in _COMPLETED_KEYS if key in flags}
        is_completed = any(marked.values()) if marked else default
        if is_completed:
            completed.add(identifier)
        if any(as_bool(flags[key]) for key in _CLAIMED_KEYS if key in flags):
            claimed.add(identifier)

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            normalised = normalize_bq_mapping(node)
            identifier: str | None = None
            high = normalised.get("questIDHigh")
            low = normalised.get("questIDLow")
            if high is not None and low is not None:
                identifier = quest_key(int(high), int(low))
            if identifier is None:
                raw_identifier = normalised.get("questID")
                if raw_identifier is None:
                    raw_identifier = normalised.get("id")
                identifier = normalize_quest_key(raw_identifier)
            if identifier is not None:
                apply_flags(identifier, normalised, default_completed)
                return

            collected = False
            for name in ("completedIds", "unlockedIds", "claimableIds"):
                if name in normalised:
                    values = parse_quest_id_set(normalised[name])
                    if name == "completedIds":
                        completed.update(values)
                        collected = True
            if collected:
                return

            # ``{"<base64 uuid>": {"completed": true}}`` player-data maps: the
            # keys are quest ids (unlike BQ's ``"0:10"`` index wrappers, which
            # are filtered out by the 22/24 char UUID length check).
            keyed = [
                (normalize_quest_key(raw_key), value)
                for raw_key, value in node.items()
                if isinstance(raw_key, str) and len(raw_key) in {22, 24}
            ]
            if keyed and all(identifier is not None for identifier, _ in keyed):
                for identifier, value in keyed:
                    if isinstance(value, Mapping):
                        apply_flags(
                            identifier, normalize_bq_mapping(value), default_completed
                        )
                    elif isinstance(value, (bool, int)):
                        if as_bool(value):
                            completed.add(identifier)
                return

            for value in node.values():
                walk(value)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value)

    walk(payload)
    return completed, claimed


def parse_bridge_quests_document(document: Mapping[str, Any]) -> ProgressSnapshot:
    """Parse the ``GET /quests`` document into a :class:`ProgressSnapshot`."""

    snapshot = ProgressSnapshot(source="bridge", bridge_available=True)
    completed = parse_quest_id_set(
        bq_value(document, "completedIds", "completed_ids", default=None)
    )
    unlocked = parse_quest_id_set(
        bq_value(document, "unlockedIds", "unlocked_ids", default=None)
    )
    claimable = parse_quest_id_set(
        bq_value(document, "claimableIds", "claimable_ids", default=None)
    )
    for entry in _mapping_values(bq_value(document, "quests", default={})):
        normalised = normalize_bq_mapping(entry)
        key = normalize_quest_key(normalised.get("id"))
        if key is None:
            continue
        if as_bool(normalised.get("isComplete")):
            completed.add(key)
        if as_bool(normalised.get("isUnlocked")):
            unlocked.add(key)
        if as_bool(normalised.get("canClaim")):
            claimable.add(key)

    snapshot.completed = completed
    snapshot.unlocked = unlocked
    snapshot.claimable = claimable
    if not as_bool(bq_value(document, "available", default=True)):
        snapshot.bridge_available = False
        snapshot.source = "none"
    return snapshot


def inventory_from_state(document: Mapping[str, Any]) -> list[ItemInfo]:
    """Extract ``inventory.slots`` from a ``/state`` document as ItemInfo list."""

    inventory = document.get("inventory") if isinstance(document, Mapping) else None
    if not isinstance(inventory, Mapping):
        return []
    raw_slots = inventory.get("slots")
    if not isinstance(raw_slots, (list, tuple)):
        return []
    items: list[ItemInfo] = []
    for raw in raw_slots:
        if not isinstance(raw, Mapping):
            continue
        normalised = normalize_bq_mapping(raw)
        item_id = normalised.get("item") or normalised.get("id") or ""
        if not item_id:
            continue
        try:
            count = int(normalised.get("count", 1) or 0)
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue
        try:
            meta = int(normalised.get("meta", normalised.get("damage", 0)) or 0)
        except (TypeError, ValueError):
            meta = 0
        display = str(normalised.get("displayName") or normalised.get("display_name") or item_id)
        slot = normalised.get("slot")
        try:
            items.append(
                ItemInfo(
                    slot=int(slot) if slot is not None else None,
                    item=str(item_id),
                    meta=meta,
                    count=count,
                    display_name=display,
                )
            )
        except Exception:  # noqa: BLE001 - malformed slot, skip it
            continue
    return items


def default_fetch_json(url: str, timeout: float = 3.0) -> dict[str, Any]:
    """``GET`` *url* and parse a JSON object (loopback only)."""

    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - loopback
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise QuestDataError(f"HTTP {exc.code} from {url}") from exc
    except Exception as exc:  # noqa: BLE001 - connection refused / timeout
        raise QuestDataError(f"cannot reach {url}: {exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise QuestDataError(f"{url} did not return JSON") from exc
    if not isinstance(payload, Mapping):
        raise QuestDataError(f"{url} returned {type(payload).__name__}, expected an object")
    return dict(payload)


Fetcher = Callable[[str, float], dict[str, Any]]


def bridge_endpoint(base_url: str) -> str:
    """Normalise a bridge base URL to the ``/quests`` endpoint."""

    endpoint = str(base_url).rstrip("/")
    if not endpoint.endswith("/quests"):
        endpoint = f"{endpoint}/quests"
    return endpoint


def fetch_bridge_progress(
    base_url: str = DEFAULT_BRIDGE_HTTP_URL,
    *,
    timeout: float = 2.0,
    fetch: Fetcher | None = None,
) -> ProgressSnapshot | None:
    """Read progress + inventory from the live bridge; ``None`` when offline."""

    fetcher = fetch or default_fetch_json
    try:
        document = fetcher(bridge_endpoint(base_url), timeout)
    except QuestDataError:
        return None
    if not isinstance(document, Mapping):
        return None
    snapshot = parse_bridge_quests_document(document)
    if not as_bool(bq_value(document, "available", default=True)):
        return None

    state_url = str(base_url).rstrip("/")
    if state_url.endswith("/quests"):
        state_url = state_url[: -len("/quests")]
    state_url = f"{state_url}/state"
    try:
        state_document = fetcher(state_url, timeout)
    except QuestDataError:
        state_document = {}
    snapshot.inventory = inventory_from_state(state_document)
    return snapshot


def find_latest_save(saves_dir: str | Path) -> Path | None:
    """Return the most recently touched world directory under *saves_dir*."""

    root = Path(saves_dir)
    if not root.is_dir():
        return None
    worlds = [path for path in root.iterdir() if path.is_dir()]
    if not worlds:
        return None

    def mtime(path: Path) -> float:
        marker = path / "level.dat"
        try:
            return marker.stat().st_mtime if marker.is_file() else path.stat().st_mtime
        except OSError:  # pragma: no cover - vanished directory
            return 0.0

    return max(worlds, key=lambda path: (mtime(path), path.name))


def quest_progress_files(save_dir: str | Path) -> list[Path]:
    """List every ``betterquesting/QuestProgress*`` document of one world."""

    root = Path(save_dir) / "betterquesting"
    if not root.is_dir():
        return []
    files: list[Path] = []
    single = root / "QuestProgress.json"
    if single.is_file():
        files.append(single)
    progress_dir = root / "QuestProgress"
    if progress_dir.is_dir():
        files.extend(sorted(progress_dir.rglob("*.json")))
    return files


def resolve_saves_dir(instance_dir: str | Path) -> Path:
    """Return the ``saves`` directory of *instance_dir*.

    A version directory keeps its own ``saves``; when a ``.minecraft`` root is
    passed instead, the newest version directory that has saves is used.
    """

    root = Path(instance_dir)
    direct = root / "saves"
    if direct.is_dir():
        return direct
    versions = root / "versions"
    if versions.is_dir():
        candidates = sorted(
            (
                version / "saves"
                for version in versions.iterdir()
                if version.is_dir() and (version / "saves").is_dir()
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return direct


def load_local_progress(
    instance_dir: str | Path,
    *,
    save: str | Path | None = None,
) -> ProgressSnapshot:
    """Load single-player progress from the save file (resolves the world)."""

    instance = Path(instance_dir).expanduser()
    saves_dir = resolve_saves_dir(instance)

    if save is not None:
        save_path = Path(str(save)).expanduser()
        if not save_path.is_absolute():
            candidate = saves_dir / save_path
            save_path = candidate if candidate.exists() else save_path
    else:
        save_path = find_latest_save(saves_dir)

    snapshot = ProgressSnapshot()
    if save_path is None or not Path(save_path).exists():
        return snapshot

    snapshot.save_path = Path(save_path)
    snapshot.world = Path(save_path).name
    files = quest_progress_files(save_path)
    if not files:
        return snapshot

    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        completed, claimed = parse_progress_document(payload)
        snapshot.completed |= completed
        snapshot.claimed |= claimed

    snapshot.source = f"save:{snapshot.world}"
    return snapshot


# ---------------------------------------------------------------------------
# Unlock evaluation & progress merging
# ---------------------------------------------------------------------------


def evaluate_unlock(logic: str, prereq_keys: Sequence[str], completed: Iterable[str]) -> bool:
    """Evaluate BetterQuesting ``questLogic`` for one quest's prerequisites.

    The implicit (``type:1 == 1``) visual-only prerequisites must already be
    filtered out by the caller — they never gate unlocking.
    """

    required = [key for key in prereq_keys]
    if not required:
        return True
    done = set(completed)
    logic = (logic or "AND").strip().upper()
    satisfied = [key in done for key in required]
    if logic == "OR":
        return any(satisfied)
    if logic == "NOR":
        return not any(satisfied)
    if logic == "XOR":
        return sum(satisfied) == 1
    if logic == "XNOR":
        return sum(satisfied) != 1
    if logic == "NAND":
        return not all(satisfied)
    return all(satisfied)


def compute_unlocked(book: QuestBook, completed: Iterable[str]) -> set[str]:
    """Every quest unlocked by *completed* (plus the completed ones themselves).

    Per ``BetterQuesting-3.8.94-GTNH`` ``QuestInstance.isUnlocked(UUID)``, ALL
    entries in ``preRequisites`` (``NORMAL=0``, ``IMPLICIT=1``, ``HIDDEN=2``)
    gate quest unlocking; ``IMPLICIT``/``HIDDEN`` only hide the GUI connector
    line across chapters.
    """

    done = set(completed)
    unlocked: set[str] = set()
    for quest in book.quests.values():
        if quest.key in done or evaluate_unlock(quest.logic, quest.all_prereq_keys, done):
            unlocked.add(quest.key)
    return unlocked


def merge_progress(
    book: QuestBook,
    bridge: ProgressSnapshot | None,
    local: ProgressSnapshot | None,
) -> ProgressSnapshot:
    """Merge the bridge snapshot with the local save fallback.

    The completed / unlocked sets are unioned (cross-checking the bridge's
    ``unlockedIds`` against the locally evaluated prerequisite graph) and only
    ids present in the loaded quest database are kept.
    """

    merged = ProgressSnapshot()
    sources: list[str] = []

    if local is not None and local.available:
        merged.completed |= local.completed
        merged.unlocked |= local.unlocked
        merged.claimable |= local.claimable
        merged.claimed |= local.claimed
        merged.world = local.world
        merged.save_path = local.save_path
        sources.append(local.source)

    if bridge is not None and bridge.bridge_available:
        merged.completed |= bridge.completed
        merged.unlocked |= bridge.unlocked
        merged.claimable |= bridge.claimable
        merged.inventory = list(bridge.inventory)
        merged.bridge_available = True
        sources.append("bridge")

    known = set(book.quests)
    merged.completed &= known
    merged.unlocked &= known
    merged.claimable &= known
    merged.claimed &= known
    merged.unlocked |= merged.completed
    merged.unlocked |= compute_unlocked(book, merged.completed)
    merged.unlocked &= known

    if bridge is not None and bridge.bridge_available and local is not None and local.available:
        merged.source = "bridge+save"
    elif sources:
        merged.source = sources[-1]
    else:
        merged.source = "none"
    return merged


def collect_progress(
    book: QuestBook,
    instance_dir: str | Path,
    *,
    save: str | Path | None = None,
    bridge_url: str | None = None,
    offline: bool = False,
    timeout: float = 2.0,
    fetch: Fetcher | None = None,
) -> ProgressSnapshot:
    """Load both progress sources and merge them (bridge first, save fallback)."""

    bridge = None
    if not offline and bridge_url:
        bridge = fetch_bridge_progress(bridge_url, timeout=timeout, fetch=fetch)
    local = load_local_progress(instance_dir, save=save)
    return merge_progress(book, bridge, local)


# ---------------------------------------------------------------------------
# Inventory diff (OreDict + Damage wildcard aware)
# ---------------------------------------------------------------------------

#: Splits ``plateIron`` / ``logWood2`` style ore dictionary names into words.
_CAMEL_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")

#: Material aliases used by GTNH ore dictionaries (wood families are handled
#: separately by :data:`_OREDICT_FAMILIES` so planks never satisfy raw logs).
_OREDICT_ALIASES: dict[str, tuple[str, ...]] = {
    "stone": ("stone", "cobble", "cobblestone", "rock"),
    "cobble": ("cobble", "cobblestone", "stone"),
    "iron": ("iron", "fe"),
    "steel": ("steel",),
    "copper": ("copper", "cu"),
    "tin": ("tin", "sn"),
    "gold": ("gold", "au"),
    "redstone": ("redstone",),
    "dust": ("dust", "powder"),
    "plate": ("plate", "sheet"),
    "ingot": ("ingot",),
    "gem": ("gem", "jewel"),
    "circuit": ("circuit", "board", "chip"),
    "ore": ("ore",),
}


def split_camel_words(name: str) -> list[str]:
    """``"plateIron"`` -> ``["plate", "Iron"]`` (lower-cased)."""

    words = [word.lower() for word in _CAMEL_RE.findall(str(name)) if word]
    return words or [str(name).lower()]


def _item_haystack(item_id: str, meta: int, display_name: str = "") -> tuple[str, str]:
    registry = str(item_id or "").lower()
    display = str(display_name or "").lower()
    return registry, display


#: Wood derivatives that must never satisfy a raw-log requirement.
_NON_LOG_WOOD_WORDS: tuple[str, ...] = (
    "plank",
    "board",
    "slab",
    "stair",
    "door",
    "fence",
    "button",
    "pressure",
    "planks",
    "logistic",
    "logic",
    "logo",
    "catalog",
    "dialog",
)

#: Localised (zh_CN) display name hints for the wood / wool families.
_LOG_WORDS_ZH: tuple[str, ...] = ("原木", "圆木", "木头")
_PLANK_WORDS_ZH: tuple[str, ...] = ("木板", "板材")
_STICK_WORDS_ZH: tuple[str, ...] = ("木棍", "棍", "棒")
_WOOL_WORDS_ZH: tuple[str, ...] = ("羊毛",)


def _family_log(item_id: str, meta: int, display: str) -> bool:
    registry, display_text = _item_haystack(item_id, meta, display)
    if any(word in registry or word in display_text for word in _NON_LOG_WOOD_WORDS):
        return False
    return (
        "log" in registry
        or "log" in display_text
        or "wood" in display_text
        or "trunk" in display_text
        or any(word in display_text for word in _LOG_WORDS_ZH)
    )


def _family_plank(item_id: str, meta: int, display: str) -> bool:
    registry, display_text = _item_haystack(item_id, meta, display)
    return (
        "plank" in registry
        or "plank" in display_text
        or "board" in display_text
        or "wooden_slab" in registry
        or any(word in display_text for word in _PLANK_WORDS_ZH)
    )


def _family_stick(item_id: str, meta: int, display: str) -> bool:
    registry, display_text = _item_haystack(item_id, meta, display)
    return (
        "stick" in registry
        or "stick" in display_text
        or "rod" in registry
        or any(word in display_text for word in _STICK_WORDS_ZH)
    )


def _family_wool(item_id: str, meta: int, display: str) -> bool:
    registry, display_text = _item_haystack(item_id, meta, display)
    return (
        "wool" in registry
        or "wool" in display_text
        or any(word in display_text for word in _WOOL_WORDS_ZH)
    )


#: Special-case ore dict families checked before the generic token matcher.
_OREDICT_FAMILIES: dict[str, Callable[[str, int, str], bool]] = {
    "logwood": _family_log,
    "logwood2": _family_log,
    "logwoodrubber": _family_log,
    "plankwood": _family_plank,
    "woodplank": _family_plank,
    "stickwood": _family_stick,
    "woodstick": _family_stick,
    "blockwool": _family_wool,
    "wool": _family_wool,
}


def item_matches_oredict(item_id: str, meta: int, display_name: str, ore_dict: str) -> bool:
    """Best-effort ``OreDict`` membership test for inventory aggregation.

    Common GTNH families (logs / planks / sticks / wool) are matched by item
    family, everything else by camel-case token matching against the registry
    id + display name (``plateIron`` -> ``plate`` + ``iron``).
    """

    if not ore_dict:
        return False
    ore = str(ore_dict).strip()
    if not ore:
        return False
    family = _OREDICT_FAMILIES.get(ore.lower())
    if family is not None:
        # Wood / wool families are decided exclusively by their family rule so
        # planks never satisfy a raw-log requirement (and vice versa).
        return family(item_id, meta, display_name)

    registry, display_text = _item_haystack(item_id, meta, display_name)
    haystack = f"{registry} {display_text}"
    tokens = split_camel_words(ore)
    # ``oreIron`` / ``blockSteel`` style prefixes are container words.
    strip_prefixes = {"ore", "block", "dust", "ingot", "plate", "gem", "nugget", "small"}
    core_tokens = [token for token in tokens if token not in strip_prefixes] or tokens
    for token in core_tokens:
        alternatives = (token, *_OREDICT_ALIASES.get(token, ()))
        if not any(alternative and alternative in haystack for alternative in alternatives):
            return False
    return True


def item_matches(item: ItemInfo, required: RequiredItem) -> bool:
    """``True`` when an inventory stack satisfies a required item stack."""

    if required.ore_dict and item_matches_oredict(
        item.item, item.meta, item.display_name, required.ore_dict
    ):
        return True
    if not required.item_id:
        return False
    if str(item.item).lower() != required.item_id.lower():
        return False
    return required.any_meta or int(item.meta) == int(required.meta)


def count_matching_items(slots: Sequence[ItemInfo], required: RequiredItem) -> int:
    """Total stack count in *slots* that satisfies *required*."""

    total = 0
    for item in slots:
        if item_matches(item, required):
            total += int(item.count)
    return total


@dataclass(frozen=True, slots=True)
class MissingMaterial:
    """One aggregated material requirement compared with the inventory."""

    required: RequiredItem
    have: int = 0
    required_count: int = 0

    @property
    def missing(self) -> int:
        return max(0, self.required_count - self.have)

    @property
    def registry(self) -> str:
        return self.required.registry

    def to_dict(self) -> dict[str, Any]:
        return {
            "registry": self.registry,
            "item": self.required.item_id,
            "meta": self.required.meta,
            "ore_dict": self.required.ore_dict,
            "required": self.required_count,
            "have": self.have,
            "missing": self.missing,
        }

    def label(self) -> str:
        ore = f" OreDict={self.required.ore_dict}" if self.required.ore_dict else ""
        return f"{self.registry}{ore} x{self.missing}"


def aggregate_requirements(tasks: Sequence[QuestTask]) -> list[RequiredItem]:
    """Merge duplicate item requirements across all tasks of a quest."""

    aggregated: dict[tuple[str, ...], RequiredItem] = {}
    for task in tasks:
        if task.kind not in ITEM_TASK_KINDS:
            continue
        for item in task.items:
            existing = aggregated.get(item.identity)
            if existing is None:
                aggregated[item.identity] = item
            else:
                aggregated[item.identity] = RequiredItem(
                    item_id=existing.item_id or item.item_id,
                    meta=existing.meta if existing.meta != 0 else item.meta,
                    count=existing.count + item.count,
                    ore_dict=existing.ore_dict or item.ore_dict,
                )
    return list(aggregated.values())


def requirement_status(
    tasks: Sequence[QuestTask], slots: Sequence[ItemInfo]
) -> list[MissingMaterial]:
    """Compare every aggregated requirement with the player inventory."""

    statuses: list[MissingMaterial] = []
    for required in aggregate_requirements(tasks):
        have = count_matching_items(slots, required)
        statuses.append(
            MissingMaterial(required=required, have=have, required_count=required.count)
        )
    return statuses


def missing_materials(
    tasks: Sequence[QuestTask], slots: Sequence[ItemInfo]
) -> list[MissingMaterial]:
    """Only the materials the player is still missing."""

    return [status for status in requirement_status(tasks, slots) if status.missing > 0]


# ---------------------------------------------------------------------------
# Selection (``current``)
# ---------------------------------------------------------------------------


def select_current_quests(
    book: QuestBook,
    progress: ProgressSnapshot,
    *,
    include_side: bool = False,
    chapter: str | None = None,
    limit: int = 10,
) -> list[Quest]:
    """Unlocked, uncompleted mainline quests in chapter/board order."""

    chapter_filter = book.chapter_matches(chapter) if chapter else set()
    if chapter and not chapter_filter:
        return []

    selected: list[Quest] = []
    for quest in book.ordered_quests():
        if quest.key not in progress.unlocked or quest.key in progress.completed:
            continue
        if not include_side and not quest.is_main:
            continue
        if chapter_filter and not chapter_filter.intersection(quest.chapters):
            continue
        selected.append(quest)
        if limit > 0 and len(selected) >= limit:
            break
    return selected


# ---------------------------------------------------------------------------
# Payload builders & formatting
# ---------------------------------------------------------------------------


def quest_payload(
    book: QuestBook,
    quest: Quest,
    slots: Sequence[ItemInfo],
    *,
    statuses: Sequence[MissingMaterial] | None = None,
) -> dict[str, Any]:
    """JSON-ready representation of one quest."""

    title_zh, title_en = book.quest_title(quest)
    chapter = book.chapter_of(quest)
    chapter_zh, chapter_en = book.chapter_title(chapter)
    if statuses is None:
        statuses = requirement_status(quest.tasks, slots)
    have_by_identity = {status.required.identity: status for status in statuses}

    tasks_payload: list[dict[str, Any]] = []
    for task in quest.tasks:
        entry = task.to_dict()
        for item_payload, item in zip(entry["items"], task.items):
            status = have_by_identity.get(item.identity)
            item_payload["have"] = status.have if status else count_matching_items(slots, item)
            item_payload["missing"] = status.missing if status else 0
        tasks_payload.append(entry)

    return {
        "id": quest.key,
        "id_padded": quest.key_padded,
        "numeric_id": quest.numeric_id,
        "high": quest.high,
        "low": quest.low,
        "name": title_zh,
        "name_en": title_en,
        "chapter": chapter_zh,
        "chapter_en": chapter_en,
        "chapter_id": chapter.key if chapter else None,
        "is_main": quest.is_main,
        "logic": quest.logic,
        "unlocked": True,
        "completed": False,
        "description": description_points(book.quest_desc(quest)),
        "tasks": tasks_payload,
        "requirements": [status.to_dict() for status in statuses],
        "missing": [status.to_dict() for status in statuses if status.missing > 0],
    }


def format_progress_header(progress: ProgressSnapshot) -> str:
    """One-line progress-source summary."""

    labels = {
        "none": "无进度（单人存档缺失，按初始状态处理）",
        "bridge": "在线桥接 (GET /quests + /state)",
        "bridge+save": "在线桥接 + 单人存档合并",
    }
    source = labels.get(progress.source, progress.source)
    if progress.source.startswith("save:"):
        source = f"单人存档 {progress.world}"
    return (
        f"进度来源: {source} | 已完成 {len(progress.completed)} 个任务 | "
        f"已解锁 {len(progress.unlocked)} 个任务"
    )


def format_quest_block(
    book: QuestBook,
    quest: Quest,
    slots: Sequence[ItemInfo],
    *,
    index: int | None = None,
    verbose: bool = False,
) -> list[str]:
    """Render one quest as a list of output lines."""

    title_zh, title_en = book.quest_title(quest)
    chapter = book.chapter_of(quest)
    chapter_zh, chapter_en = book.chapter_title(chapter)
    if chapter is None:
        chapter_zh, chapter_en = "无章节", "No Quest Line"
    heading = f"{title_zh} ({title_en})" if title_en and title_en != title_zh else title_zh
    prefix = f"[{index}] " if index is not None else ""
    lines = [f"{prefix}{heading}"]
    lines.append(f"    任务ID: {quest.key} (数字ID {quest.numeric_id})")
    chapter_label = f"{chapter_zh} / {chapter_en}" if chapter_en and chapter_en != chapter_zh else chapter_zh
    lines.append(f"    章节: {chapter_label}")
    if quest.logic != "AND":
        lines.append(f"    前置逻辑: {quest.logic}（{len(quest.all_prereq_keys)} 个有效前置）")
    if quest.implicit_keys:
        lines.append(f"    跨章隐式前置: {len(quest.implicit_keys)} 个")

    description = description_points(book.quest_desc(quest), limit=8 if verbose else 3)
    if description:
        lines.append("    描述要点:")
        lines.extend(f"      {point}" for point in description)

    statuses = requirement_status(quest.tasks, slots)
    by_identity = {status.required.identity: status for status in statuses}
    if quest.tasks:
        lines.append("    任务需求:")
        for task in quest.tasks:
            if task.kind in ITEM_TASK_KINDS and task.items:
                for item in task.items:
                    status = by_identity.get(item.identity)
                    have = status.have if status else count_matching_items(slots, item)
                    needed = item.count
                    missing = max(0, needed - have)
                    ore = f" OreDict={item.ore_dict}" if item.ore_dict else ""
                    meta = "*" if item.any_meta else str(item.meta)
                    lines.append(
                        f"      - [{task.kind}] {item.item_id}:{meta}{ore} x{needed} "
                        f"| 背包 {have} | 还缺 {missing}"
                    )
            else:
                lines.append(f"      - [{task.kind}] {task.label()}")
    else:
        lines.append("    任务需求: 无（剧情/自动完成）")

    missing = [status for status in statuses if status.missing > 0]
    if missing:
        lines.append("    还缺材料: " + ", ".join(status.label() for status in missing))
    elif statuses:
        lines.append("    还缺材料: 无（材料已齐备）")

    if verbose:
        if quest.prereq_keys:
            lines.append("    前置任务:")
            for key in quest.prereq_keys:
                prereq = book.quests.get(key)
                name = book.quest_title(prereq)[0] if prereq else "(未知任务)"
                lines.append(f"      - {key} {name}")
        if quest.implicit_keys:
            lines.append("    跨章隐式前置 (type:1=1，同样参与解锁判定): " + ", ".join(quest.implicit_keys))
        if quest.rewards:
            lines.append("    奖励: " + ", ".join(item.label() for item in quest.rewards))
    return lines


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------


def cmd_current(
    book: QuestBook,
    progress: ProgressSnapshot,
    args: argparse.Namespace,
    out: Any,
) -> int:
    quests = select_current_quests(
        book,
        progress,
        include_side=bool(getattr(args, "include_side", False)),
        chapter=getattr(args, "chapter", None),
        limit=int(getattr(args, "limit", 10)),
    )
    if getattr(args, "json", False):
        payload = {
            "source": progress.source,
            "world": progress.world,
            "completed": len(progress.completed),
            "unlocked": len(progress.unlocked),
            "count": len(quests),
            "quests": [quest_payload(book, quest, progress.inventory) for quest in quests],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return EXIT_OK

    print("GTNH 2.9.2 本地任务书读取器", file=out)
    print(format_progress_header(progress), file=out)
    if getattr(args, "chapter", None):
        print(f"章节过滤: {args.chapter}", file=out)
    print(
        f"当前可做任务 {len(quests)} 个"
        + ("（主线）" if not getattr(args, "include_side", False) else "（含支线）")
        + (f"，显示前 {args.limit} 个" if getattr(args, "limit", 10) > 0 else ""),
        file=out,
    )
    if not quests:
        print("没有符合条件的任务。", file=out)
        return EXIT_OK
    print("", file=out)
    for index, quest in enumerate(quests, start=1):
        for line in format_quest_block(book, quest, progress.inventory, index=index):
            print(line, file=out)
        print("", file=out)
    return EXIT_OK


def cmd_detail(
    book: QuestBook,
    progress: ProgressSnapshot,
    args: argparse.Namespace,
    out: Any,
) -> int:
    identifier = args.quest_id
    quest = book.quest(identifier)
    if quest is None:
        matches = book.find_quests(str(identifier))
        quest = matches[0] if matches else None
    if quest is None:
        message = f"未找到任务: {identifier}"
        if getattr(args, "json", False):
            print(json.dumps({"error": message}, ensure_ascii=False), file=out)
        else:
            print(message, file=out)
        return EXIT_NOT_FOUND

    payload = quest_payload(book, quest, progress.inventory)
    payload["unlocked"] = quest.key in progress.unlocked
    payload["completed"] = quest.key in progress.completed
    payload["prereq_keys"] = list(quest.prereq_keys)
    payload["implicit_keys"] = list(quest.implicit_keys)
    payload["rewards"] = [item.to_dict() for item in quest.rewards]
    payload["full_description"] = book.quest_desc(quest)
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return EXIT_OK

    chapter = book.chapter_of(quest)
    chapter_zh, chapter_en = book.chapter_title(chapter)
    title_zh, title_en = book.quest_title(quest)
    print(f"任务详情: {title_zh} ({title_en})", file=out)
    print(f"  任务ID: {quest.key} / {quest.key_padded} (数字ID {quest.numeric_id})", file=out)
    print(f"  章节: {chapter_zh or '无章节'} / {chapter_en or 'No Quest Line'}", file=out)
    print(
        f"  状态: {'已完成' if quest.key in progress.completed else '未完成'} | "
        f"{'已解锁' if quest.key in progress.unlocked else '未解锁'} | "
        f"{'主线' if quest.is_main else '支线'} | 前置逻辑 {quest.logic}",
        file=out,
    )
    print(f"  进度来源: {progress.source}", file=out)
    block = format_quest_block(book, quest, progress.inventory, verbose=True)
    # Skip heading / quest id / chapter -- already printed above.
    for line in block[3:]:
        print(line, file=out)
    return EXIT_OK


def cmd_search(
    book: QuestBook,
    progress: ProgressSnapshot,
    args: argparse.Namespace,
    out: Any,
) -> int:
    matches = book.find_quests(args.keyword)
    limit = int(getattr(args, "limit", 20))
    if limit > 0:
        matches = matches[:limit]
    if getattr(args, "json", False):
        payload = {
            "keyword": args.keyword,
            "count": len(matches),
            "quests": [
                {
                    **quest.to_row(),
                    "name": book.quest_title(quest)[0],
                    "chapter": book.chapter_title(book.chapter_of(quest))[0],
                    "unlocked": quest.key in progress.unlocked,
                    "completed": quest.key in progress.completed,
                }
                for quest in matches
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
        return EXIT_OK

    print(f"搜索 “{args.keyword}” 命中 {len(matches)} 个任务:", file=out)
    for quest in matches:
        title_zh, title_en = book.quest_title(quest)
        chapter_zh = book.chapter_title(book.chapter_of(quest))[0] or "无章节"
        flags = []
        flags.append("已完成" if quest.key in progress.completed else "未完成")
        if quest.key in progress.unlocked:
            flags.append("已解锁")
        flags.append("主线" if quest.is_main else "支线")
        print(
            f"  - {title_zh} ({title_en}) | {chapter_zh} | {quest.key} "
            f"| {'/'.join(flags)}",
            file=out,
        )
    if not matches:
        print("  (无)", file=out)
    return EXIT_OK


def cmd_chapters(
    book: QuestBook,
    progress: ProgressSnapshot,
    args: argparse.Namespace,
    out: Any,
) -> int:
    rows: list[dict[str, Any]] = []
    for chapter in book.chapters:
        quests = [quest for quest in book.quests.values() if chapter.key in quest.chapters]
        completed = sum(1 for quest in quests if quest.key in progress.completed)
        unlocked = sum(1 for quest in quests if quest.key in progress.unlocked)
        rows.append(
            {
                **chapter.to_dict(),
                "name": book.chapter_title(chapter)[0] or chapter.name_en,
                "total": len(quests),
                "unlocked": unlocked,
                "completed": completed,
            }
        )
    if getattr(args, "json", False):
        print(
            json.dumps(
                {"source": progress.source, "count": len(rows), "chapters": rows},
                ensure_ascii=False,
                indent=2,
            ),
            file=out,
        )
        return EXIT_OK

    print(f"GTNH 2.9.2 任务章节 ({len(rows)} 个) | 进度来源: {progress.source}", file=out)
    for row in rows:
        print(
            f"  {row['order'] + 1:>2}. {row['name']} ({row['name_en']}) "
            f"[{row['id']}] 任务 {row['total']} | 已解锁 {row['unlocked']} | 已完成 {row['completed']}",
            file=out,
        )
    return EXIT_OK


HANDLERS: dict[str, Callable[[QuestBook, ProgressSnapshot, argparse.Namespace, Any], int]] = {
    "current": cmd_current,
    "detail": cmd_detail,
    "search": cmd_search,
    "chapters": cmd_chapters,
}


def _default_quest_action_sender(ws_url: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
    async def _call() -> dict[str, Any]:
        client = BridgeClient(ws_url=ws_url, request_timeout=timeout)
        await client.connect()
        try:
            response = await client.send_action(
                ActionName.QUEST_ACTION, params, preempt=False, timeout=timeout
            )
            response.require_ok()
            return response.data or {}
        finally:
            await client.close()

    return asyncio.run(_call())


def cmd_quest_action(
    book: QuestBook,
    op: str,
    args: argparse.Namespace,
    out: Any,
    *,
    ws_url: str,
    action_sender: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
) -> int:
    quest = book.quest(args.quest_id)
    if quest is None:
        matches = book.find_quests(str(args.quest_id))
        quest = matches[0] if matches else None
    if quest is None:
        print(f"quest_cli: 未找到任务 {args.quest_id!r}", file=sys.stderr)
        return EXIT_NOT_FOUND
    params: dict[str, Any] = {"op": op, "questId": quest.key}
    if op == "checkbox":
        params["taskIndex"] = int(getattr(args, "task_index", 0))
    timeout = float(getattr(args, "timeout", 5.0) or 5.0)
    sender = action_sender or _default_quest_action_sender
    try:
        data = sender(ws_url, params, timeout)
    except Exception as exc:  # noqa: BLE001
        print(f"quest_cli: 执行 quest_action({op}) 失败: {exc}", file=sys.stderr)
        return EXIT_ERROR
    title_zh, title_en = book.quest_title(quest)
    payload = {"ok": True, "op": op, "quest": quest.key, "title": title_zh, "titleEn": title_en, "data": data}
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=out)
    else:
        print(f"[quest:{op}] 已提交 {title_zh} ({quest.key})", file=out)
    return EXIT_OK


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------


def resolve_bridge_url(
    explicit: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    workspace_root: str | Path | None = None,
) -> str:
    """``--bridge-url`` > process env > ``.env`` > loopback default."""

    environment = dict(os.environ) if env is None else dict(env)
    file_values = load_env_values(workspace_root)
    configured = explicit or env_lookup(environment, file_values, *BRIDGE_ENV_KEYS)
    return configured or DEFAULT_BRIDGE_HTTP_URL


def _add_common_options(parser: argparse.ArgumentParser, *, suppress: bool = False) -> None:
    default: Any = argparse.SUPPRESS if suppress else None
    parser.add_argument(
        "--instance",
        default=default,
        help="GTNH 实例目录 (默认读取 GTNH_INSTANCE_DIR / 自动发现)",
    )
    parser.add_argument("--save", default=default, help="指定单人存档目录 (默认最新存档)")
    parser.add_argument("--lang", default=default, help="指定 zh_CN.lang 路径")
    parser.add_argument("--bridge-url", default=default, help="桥接 HTTP 地址")
    parser.add_argument(
        "--timeout",
        type=float,
        default=argparse.SUPPRESS if suppress else 2.0,
        help="桥接请求超时秒数 (默认 2.0)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="跳过在线桥接，只读本地存档",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the ``quest_cli`` argument parser."""

    parser = argparse.ArgumentParser(
        prog="quest_cli.py",
        description="GTNH 2.9.2 本地任务书读取器（离线 / 在线双模，零外部 API）",
    )
    _add_common_options(parser)
    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    current = subparsers.add_parser("current", help="列出当前可做的主线任务")
    _add_common_options(current, suppress=True)
    current.add_argument("--include-side", action="store_true", default=argparse.SUPPRESS,
                         help="同时包含支线任务")
    current.add_argument("--chapter", default=None, help="按章节过滤 (ID / 数字 / 名称)")
    current.add_argument("--limit", type=int, default=10, help="最多显示数量 (0 = 不限)")
    current.add_argument("--json", action="store_true", default=False, help="输出 JSON")

    detail = subparsers.add_parser("detail", help="显示单个任务详情")
    _add_common_options(detail, suppress=True)
    detail.add_argument("quest_id", help="任务 ID (Base64 / 数字 / high:low / 名称)")
    detail.add_argument("--json", action="store_true", default=False, help="输出 JSON")

    search = subparsers.add_parser("search", help="按关键词搜索任务")
    _add_common_options(search, suppress=True)
    search.add_argument("keyword", help="关键词 (中英文标题 / 描述 / ID)")
    search.add_argument("--limit", type=int, default=20, help="最多显示数量 (0 = 不限)")
    search.add_argument("--json", action="store_true", default=False, help="输出 JSON")

    chapters = subparsers.add_parser("chapters", help="列出所有章节")
    _add_common_options(chapters, suppress=True)
    chapters.add_argument("--json", action="store_true", default=False, help="输出 JSON")

    for op_name, op_help in (
        ("check", "勾选 BetterQuesting 的 checkbox 任务并提交服务端"),
        ("claim", "领取指定已完成任务的奖励"),
        ("detect", "触发 BetterQuesting 探测提交判定"),
    ):
        sub_op = subparsers.add_parser(op_name, help=op_help)
        _add_common_options(sub_op, suppress=True)
        sub_op.add_argument("quest_id", help="任务 ID (Base64 / 数字 / high:low / 名称)")
        if op_name == "check":
            sub_op.add_argument("--task-index", type=int, default=0, help="checkbox 任务索引 (默认 0)")
        sub_op.add_argument("--ws-url", default=None, help="桥接 WebSocket 地址")
        sub_op.add_argument("--json", action="store_true", default=False, help="输出 JSON")

    return parser


def run(
    args: argparse.Namespace,
    *,
    fetcher: Fetcher | None = None,
    action_sender: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
    out: Any = None,
    env: Mapping[str, str] | None = None,
    workspace_root: str | Path | None = None,
) -> int:
    """Execute one parsed command and return its exit code."""

    out = out if out is not None else sys.stdout
    environment = dict(os.environ) if env is None else dict(env)
    workspace = Path(workspace_root) if workspace_root is not None else WORKSPACE_ROOT

    try:
        instance = discover_instance_dir(
            getattr(args, "instance", None),
            env=environment,
            workspace_root=workspace,
        )
    except InstanceNotFoundError as exc:
        print(f"quest_cli: {exc}", file=sys.stderr)
        return EXIT_INSTANCE

    try:
        book = load_quest_book(
            instance,
            lang_path=getattr(args, "lang", None),
        )
    except QuestDataError as exc:
        print(f"quest_cli: {exc}", file=sys.stderr)
        return EXIT_INSTANCE

    bridge_url = resolve_bridge_url(
        getattr(args, "bridge_url", None),
        env=environment,
        workspace_root=workspace,
    )
    command = getattr(args, "command", None) or ""
    if command in ("check", "claim", "detect"):
        op_map = {"check": "checkbox", "claim": "claim", "detect": "detect"}
        ws_url = getattr(args, "ws_url", None) or (
            bridge_url.replace("http://", "ws://").replace("https://", "wss://").rstrip("/") + "/ws"
        )
        return cmd_quest_action(
            book,
            op_map[command],
            args,
            out,
            ws_url=ws_url,
            action_sender=action_sender,
        )

    progress = collect_progress(
        book,
        instance,
        save=getattr(args, "save", None),
        bridge_url=bridge_url,
        offline=bool(getattr(args, "offline", False)),
        timeout=float(getattr(args, "timeout", 2.0) or 2.0),
        fetch=fetcher,
    )

    handler = HANDLERS.get(command)
    if handler is None:
        print("quest_cli: 请指定子命令 (current / detail / search / chapters / check / claim / detect)", file=sys.stderr)
        return EXIT_ERROR
    return handler(book, progress, args, out)


def main(argv: Sequence[str] | None = None, **kwargs: Any) -> int:
    """CLI entry point."""

    parser = build_parser()
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_ERROR
    return run(args, **kwargs)


if __name__ == "__main__":
    raise SystemExit(main())
