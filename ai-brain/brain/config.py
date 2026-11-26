"""Typed configuration for the off-board GTNH AI brain.

The decision layer is configuration-compatible with the shared workspace
contract (``protocol/ARCHITECTURE_CONTRACT.md`` §4):

* the workspace root ``.env`` is discovered by walking upwards from this file,
* ``.env.example`` provides fallback defaults for everything *except* the API
  key, which is never taken from the example file,
* explicit process environment variables always win over file values.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from dotenv import dotenv_values

# ---------------------------------------------------------------------------
# Contract defaults (protocol/ARCHITECTURE_CONTRACT.md + .env.example)
# ---------------------------------------------------------------------------

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_BRIDGE_HOST = "127.0.0.1"
DEFAULT_BRIDGE_PORT = 17710
DEFAULT_ACTION_TIMEOUT_SECONDS = 15.0
DEFAULT_NEARBY_SCAN_RADIUS = 5
DEFAULT_MAX_CONSECUTIVE_RETRIES = 3
DEFAULT_DEEPSEEK_TIMEOUT_SECONDS = 60.0
DEFAULT_BRAIN_INTERVAL_SECONDS = 0.35
DEFAULT_BRAIN_MAX_STEPS = 25

DEFAULT_BRIDGE_WS_URL = f"ws://{DEFAULT_BRIDGE_HOST}:{DEFAULT_BRIDGE_PORT}/ws"
DEFAULT_BRIDGE_HTTP_URL = f"http://{DEFAULT_BRIDGE_HOST}:{DEFAULT_BRIDGE_PORT}"

#: Placeholder shipped in ``.env.example``; it must never count as configured.
EXAMPLE_API_KEY = "sk-replace-with-your-deepseek-api-key"

#: Directories that identify the shared workspace root.
WORKSPACE_MARKERS = ("protocol/schema.json", ".env.example", "client-mod")

_PLACEHOLDER_TOKENS = ("replace", "your-", "your_", "changeme", "example", "xxx", "todo", "placeholder")


class ConfigError(ValueError):
    """Raised when the configuration cannot satisfy the contract."""


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def find_workspace_root(start: str | Path | None = None) -> Path:
    """Walk upwards from *start* until a workspace marker directory is found.

    ``start`` defaults to the directory containing this module
    (``<workspace>/ai-brain/brain``), so the lookup is independent of the
    current working directory.
    """

    origin = Path(start) if start is not None else Path(__file__)
    candidate = origin.resolve()
    if candidate.is_file():
        candidate = candidate.parent
    for directory in (candidate, *candidate.parents):
        for marker in WORKSPACE_MARKERS:
            if (directory / marker).exists():
                return directory
    return candidate


def find_env_file(workspace_root: str | Path) -> Path | None:
    """Return the preferred environment file: ``.env`` then ``.env.example``."""

    root = Path(workspace_root)
    for name in (".env", ".env.example"):
        path = root / name
        if path.is_file():
            return path
    return None


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable, fully resolved runtime configuration."""

    workspace_root: Path
    env_file: Path | None = None
    env_source: str = "none"

    deepseek_api_key: str = ""
    deepseek_base_url: str = DEFAULT_DEEPSEEK_BASE_URL
    deepseek_model: str = DEFAULT_DEEPSEEK_MODEL
    deepseek_timeout_seconds: float = DEFAULT_DEEPSEEK_TIMEOUT_SECONDS

    bridge_host: str = DEFAULT_BRIDGE_HOST
    bridge_port: int = DEFAULT_BRIDGE_PORT
    bridge_ws_url: str = DEFAULT_BRIDGE_WS_URL
    bridge_http_url: str = DEFAULT_BRIDGE_HTTP_URL

    action_timeout_seconds: float = DEFAULT_ACTION_TIMEOUT_SECONDS
    nearby_scan_radius: int = DEFAULT_NEARBY_SCAN_RADIUS
    max_consecutive_retries: int = DEFAULT_MAX_CONSECUTIVE_RETRIES
    brain_interval_seconds: float = DEFAULT_BRAIN_INTERVAL_SECONDS
    brain_max_steps: int = DEFAULT_BRAIN_MAX_STEPS

    # ------------------------------------------------------------------
    # API key helpers
    # ------------------------------------------------------------------

    def is_api_key_configured(self) -> bool:
        """``True`` when a usable (non-placeholder) DeepSeek key is present."""

        key = (self.deepseek_api_key or "").strip()
        if not key or key == EXAMPLE_API_KEY:
            return False
        lowered = key.lower()
        return not any(token in lowered for token in _PLACEHOLDER_TOKENS)

    def masked_api_key(self) -> str:
        """Return a log-safe representation of the API key."""

        key = (self.deepseek_api_key or "").strip()
        if not key:
            return "<unset>"
        if len(key) <= 8:
            return "*" * len(key)
        return f"{key[:3]}***{key[-4:]}"

    def require_api_key(self) -> str:
        """Return the API key or raise :class:`ConfigError` with guidance."""

        if not self.is_api_key_configured():
            location = self.env_file if self.env_file else (self.workspace_root / ".env")
            raise ConfigError(
                "DEEPSEEK_API_KEY is not configured (or still holds the .env.example placeholder). "
                f"Create {location} from .env.example and set a real DeepSeek API key."
            )
        return self.deepseek_api_key.strip()

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def as_dict(self, *, redact: bool = True) -> dict[str, Any]:
        """Return a JSON friendly view of the resolved settings."""

        return {
            "workspace_root": str(self.workspace_root),
            "env_file": str(self.env_file) if self.env_file else None,
            "env_source": self.env_source,
            "deepseek_api_key": self.masked_api_key() if redact else self.deepseek_api_key,
            "deepseek_api_key_configured": self.is_api_key_configured(),
            "deepseek_base_url": self.deepseek_base_url,
            "deepseek_model": self.deepseek_model,
            "deepseek_timeout_seconds": self.deepseek_timeout_seconds,
            "bridge_host": self.bridge_host,
            "bridge_port": self.bridge_port,
            "bridge_ws_url": self.bridge_ws_url,
            "bridge_http_url": self.bridge_http_url,
            "action_timeout_seconds": self.action_timeout_seconds,
            "nearby_scan_radius": self.nearby_scan_radius,
            "max_consecutive_retries": self.max_consecutive_retries,
            "brain_interval_seconds": self.brain_interval_seconds,
            "brain_max_steps": self.brain_max_steps,
        }


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _read_env_file(path: Path) -> dict[str, str]:
    try:
        raw = dotenv_values(path)
    except OSError as exc:  # pragma: no cover - unreadable file
        raise ConfigError(f"cannot read environment file {path}: {exc}") from exc
    return {key: value for key, value in raw.items() if value is not None and value != ""}


def _first_non_empty(*values: str | None) -> str | None:
    for value in values:
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return None


def _as_float(name: str, value: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a number, got {value!r}") from exc
    if parsed <= 0:
        raise ConfigError(f"{name} must be > 0, got {parsed}")
    return parsed


def _as_int(name: str, value: str, *, minimum: int | None = None) -> int:
    try:
        parsed = int(str(value).strip(), 10)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from exc
    if minimum is not None and parsed < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {parsed}")
    return parsed


def load_settings(
    *,
    workspace_root: str | Path | None = None,
    env_file: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
    use_process_env: bool = True,
    require_api_key: bool = False,
) -> Settings:
    """Resolve :class:`Settings` from the workspace ``.env`` + process env.

    Parameters
    ----------
    workspace_root:
        Override the auto-discovered workspace root (used by tests).
    env_file:
        Explicit environment file; when omitted ``.env`` then ``.env.example``
        are searched inside ``workspace_root``.
    environ:
        Mapping used instead of :data:`os.environ` (handy for tests). When a
        mapping is supplied it is still merged *on top of* the real process
        environment, so a caller can pass ``{"DEEPSEEK_API_KEY": "..."}``
        without losing the ambient variables.
    require_api_key:
        Raise :class:`ConfigError` right away when no usable key is present.
    use_process_env:
        Include :data:`os.environ` in the lookup (default). Tests set this to
        ``False`` to stay independent from the developer machine.
    """

    root = Path(workspace_root).resolve() if workspace_root is not None else find_workspace_root()
    if env_file is not None:
        env_path: Path | None = Path(env_file)
        if not env_path.is_absolute():
            env_path = (root / env_path).resolve()
        if not env_path.is_file():
            raise ConfigError(f"environment file does not exist: {env_path}")
    else:
        env_path = find_env_file(root)

    file_values: dict[str, str] = {}
    source = "none"
    if env_path is not None:
        source = env_path.name
        file_values = _read_env_file(env_path)
        if env_path.name == ".env.example":
            # The example file never supplies a usable secret.
            file_values.pop("DEEPSEEK_API_KEY", None)

    base_env: dict[str, str] = dict(os.environ) if use_process_env else {}
    if environ is not None:
        base_env.update({key: str(value) for key, value in environ.items()})

    def pick(name: str, default: str | None = None) -> str | None:
        return _first_non_empty(base_env.get(name), file_values.get(name), default)

    host = pick("BRIDGE_HOST", DEFAULT_BRIDGE_HOST) or DEFAULT_BRIDGE_HOST
    port_raw = pick("BRIDGE_PORT", str(DEFAULT_BRIDGE_PORT))
    assert port_raw is not None  # default guarantees a value
    port = _as_int("BRIDGE_PORT", port_raw, minimum=1)
    if port > 65535:
        raise ConfigError(f"BRIDGE_PORT must be <= 65535, got {port}")

    ws_url = pick("BRIDGE_WS_URL", f"ws://{host}:{port}/ws")
    http_url = pick("BRIDGE_HTTP_URL", f"http://{host}:{port}")
    assert ws_url is not None and http_url is not None
    if not ws_url.startswith(("ws://", "wss://")):
        raise ConfigError(f"BRIDGE_WS_URL must start with ws:// or wss://, got {ws_url!r}")
    if not http_url.startswith(("http://", "https://")):
        raise ConfigError(f"BRIDGE_HTTP_URL must start with http:// or https://, got {http_url!r}")

    base_url = pick("DEEPSEEK_BASE_URL", DEFAULT_DEEPSEEK_BASE_URL) or DEFAULT_DEEPSEEK_BASE_URL
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError(f"DEEPSEEK_BASE_URL must start with http:// or https://, got {base_url!r}")

    deepseek_timeout_raw = pick("DEEPSEEK_TIMEOUT_SECONDS", str(DEFAULT_DEEPSEEK_TIMEOUT_SECONDS))
    action_timeout_raw = pick("ACTION_TIMEOUT_SECONDS", str(DEFAULT_ACTION_TIMEOUT_SECONDS))
    interval_raw = pick("BRAIN_INTERVAL_SECONDS", str(DEFAULT_BRAIN_INTERVAL_SECONDS))
    scan_radius_raw = pick("NEARBY_SCAN_RADIUS", str(DEFAULT_NEARBY_SCAN_RADIUS))
    retries_raw = pick("MAX_CONSECUTIVE_RETRIES", str(DEFAULT_MAX_CONSECUTIVE_RETRIES))
    max_steps_raw = pick("BRAIN_MAX_STEPS", str(DEFAULT_BRAIN_MAX_STEPS))
    for name, value in (
        ("DEEPSEEK_TIMEOUT_SECONDS", deepseek_timeout_raw),
        ("ACTION_TIMEOUT_SECONDS", action_timeout_raw),
        ("BRAIN_INTERVAL_SECONDS", interval_raw),
        ("NEARBY_SCAN_RADIUS", scan_radius_raw),
        ("MAX_CONSECUTIVE_RETRIES", retries_raw),
        ("BRAIN_MAX_STEPS", max_steps_raw),
    ):
        if value is None:  # pragma: no cover - defaults are never None
            raise ConfigError(f"{name} resolved to no value")

    settings = Settings(
        workspace_root=root,
        env_file=env_path,
        env_source=source,
        deepseek_api_key=pick("DEEPSEEK_API_KEY", "") or "",
        deepseek_base_url=base_url.rstrip("/"),
        deepseek_model=pick("DEEPSEEK_MODEL", DEFAULT_DEEPSEEK_MODEL) or DEFAULT_DEEPSEEK_MODEL,
        deepseek_timeout_seconds=_as_float("DEEPSEEK_TIMEOUT_SECONDS", deepseek_timeout_raw),
        bridge_host=host,
        bridge_port=port,
        bridge_ws_url=ws_url,
        bridge_http_url=http_url.rstrip("/"),
        action_timeout_seconds=_as_float("ACTION_TIMEOUT_SECONDS", action_timeout_raw),
        nearby_scan_radius=_as_int("NEARBY_SCAN_RADIUS", scan_radius_raw, minimum=1),
        max_consecutive_retries=_as_int("MAX_CONSECUTIVE_RETRIES", retries_raw, minimum=1),
        brain_interval_seconds=_as_float("BRAIN_INTERVAL_SECONDS", interval_raw),
        brain_max_steps=_as_int("BRAIN_MAX_STEPS", max_steps_raw, minimum=1),
    )
    if require_api_key:
        settings.require_api_key()
    return settings


__all__ = [
    "ConfigError",
    "DEFAULT_ACTION_TIMEOUT_SECONDS",
    "DEFAULT_BRAIN_INTERVAL_SECONDS",
    "DEFAULT_BRAIN_MAX_STEPS",
    "DEFAULT_BRIDGE_HTTP_URL",
    "DEFAULT_BRIDGE_HOST",
    "DEFAULT_BRIDGE_PORT",
    "DEFAULT_BRIDGE_WS_URL",
    "DEFAULT_DEEPSEEK_BASE_URL",
    "DEFAULT_DEEPSEEK_MODEL",
    "DEFAULT_DEEPSEEK_TIMEOUT_SECONDS",
    "DEFAULT_MAX_CONSECUTIVE_RETRIES",
    "DEFAULT_NEARBY_SCAN_RADIUS",
    "EXAMPLE_API_KEY",
    "Settings",
    "WORKSPACE_MARKERS",
    "find_env_file",
    "find_workspace_root",
    "load_settings",
]
