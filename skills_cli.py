#!/usr/bin/env python3
"""Thin workspace-root launcher for ``ai-brain/skills_cli.py``.

Usage (from the workspace root, with *any* Python interpreter)::

    python skills_cli.py status
    python skills_cli.py screenshot
    python skills_cli.py goto 120 64 -35
    python skills_cli.py gather_wood --target 64
    python skills_cli.py deposit log
    python skills_cli.py craft planks --count 2
    python skills_cli.py chop_tree
    python skills_cli.py eat

If ``websockets`` / ``pydantic`` / ``python-dotenv`` are not importable with the
current interpreter, the launcher re-executes the real ``ai-brain/skills_cli.py``
through ``ai-brain/.venv/Scripts/python.exe`` (Windows) or
``ai-brain/.venv/bin/python`` (POSIX).  Only the standard library is imported
before that decision, so the launcher itself always runs.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parent
AI_BRAIN_DIR = WORKSPACE_ROOT / "ai-brain"
TARGET_SCRIPT = AI_BRAIN_DIR / "skills_cli.py"

#: Packages required by the real CLI before any bridge code can run.
REQUIRED_MODULES: tuple[str, ...] = ("pydantic", "websockets", "dotenv", "rich")


def venv_python_path(base_dir: Path | None = None) -> Path | None:
    """Return the workspace virtualenv interpreter when it exists."""

    root = Path(base_dir) if base_dir is not None else AI_BRAIN_DIR
    candidates = (
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def missing_modules(modules: tuple[str, ...] = REQUIRED_MODULES) -> list[str]:
    """Return the subset of *modules* that the current interpreter cannot import."""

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
    target: Path | None = None,
    *,
    venv_python: Path | None = None,
    call=None,
) -> int | None:
    """Re-execute *target* through the venv; returns an exit code or ``None``."""

    module_missing = missing_modules()
    if not module_missing:
        return None

    script = Path(target) if target is not None else TARGET_SCRIPT
    python = venv_python if venv_python is not None else venv_python_path(script.parent)
    if python is None:
        print(
            "skills_cli: missing Python packages: "
            + ", ".join(module_missing)
            + f" (no virtualenv found at {script.parent / '.venv'}).",
            file=sys.stderr,
        )
        return 1
    if Path(python).resolve() == Path(sys.executable).resolve():
        print(
            "skills_cli: the virtualenv exists but these packages are missing: "
            + ", ".join(module_missing)
            + ". Reinstall them with `pip install -e ai-brain`.",
            file=sys.stderr,
        )
        return 1

    runner = call or (lambda command: subprocess.call(list(command)))
    command = [str(python), str(script), *sys.argv[1:]]
    return int(runner(command))


def main(argv: list[str] | None = None) -> int:
    """Run the real CLI (in this interpreter or via the virtualenv)."""

    if argv is not None:
        sys.argv = [str(TARGET_SCRIPT), *argv]
    code = ensure_runtime()
    if code is not None:
        return code

    if not TARGET_SCRIPT.is_file():
        print(f"skills_cli: missing {TARGET_SCRIPT}", file=sys.stderr)
        return 1
    if str(AI_BRAIN_DIR) not in sys.path:
        sys.path.insert(0, str(AI_BRAIN_DIR))

    import runpy

    runpy.run_path(str(TARGET_SCRIPT), run_name="__main__")
    return 0  # pragma: no cover - runpy raises SystemExit


if __name__ == "__main__":
    raise SystemExit(main())
