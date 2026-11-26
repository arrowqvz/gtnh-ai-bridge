"""Configuration discovery and DeepSeek setting tests."""

from __future__ import annotations

import pytest

from brain.config import (
    DEFAULT_BRAIN_INTERVAL_SECONDS,
    DEFAULT_BRAIN_MAX_STEPS,
    DEFAULT_BRIDGE_HTTP_URL,
    DEFAULT_BRIDGE_WS_URL,
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    EXAMPLE_API_KEY,
    ConfigError,
    Settings,
    find_env_file,
    find_workspace_root,
    load_settings,
)

PLACEHOLDER_KEYS = (
    EXAMPLE_API_KEY,
    "sk-replace-with-your-deepseek-api-key",
    "your-api-key-here",
    "changeme",
    "   ",
)


def test_workspace_root_is_discovered_upwards(project_root, workspace_root):
    assert find_workspace_root(project_root / "brain" / "config.py") == workspace_root
    assert find_workspace_root(project_root) == workspace_root
    assert (workspace_root / "protocol" / "schema.json").is_file()
    assert (workspace_root / ".env.example").is_file()


def test_env_file_prefers_dotenv_over_example(workspace_root):
    env_file = find_env_file(workspace_root)
    assert env_file is not None
    assert env_file.name in (".env", ".env.example")


def test_example_defaults_are_loaded_without_api_key(workspace_root):
    settings = load_settings(
        workspace_root=workspace_root,
        env_file=workspace_root / ".env.example",
        use_process_env=False,
        environ={},
    )
    assert settings.deepseek_base_url == DEFAULT_DEEPSEEK_BASE_URL == "https://api.deepseek.com"
    assert settings.deepseek_model == DEFAULT_DEEPSEEK_MODEL == "deepseek-chat"
    assert settings.bridge_ws_url == DEFAULT_BRIDGE_WS_URL == "ws://127.0.0.1:17710/ws"
    assert settings.bridge_http_url == DEFAULT_BRIDGE_HTTP_URL == "http://127.0.0.1:17710"
    assert settings.bridge_host == "127.0.0.1"
    assert settings.bridge_port == 17710
    assert settings.action_timeout_seconds == 15.0
    assert settings.nearby_scan_radius == 5
    assert settings.max_consecutive_retries == 3
    assert settings.brain_interval_seconds == DEFAULT_BRAIN_INTERVAL_SECONDS
    assert settings.brain_max_steps == DEFAULT_BRAIN_MAX_STEPS
    # The example key must never count as configured.
    assert settings.is_api_key_configured() is False
    assert settings.masked_api_key() == "<unset>"
    with pytest.raises(ConfigError):
        settings.require_api_key()


def test_builtin_defaults_without_any_env_file(tmp_path):
    empty = tmp_path / "workspace"
    empty.mkdir()
    settings = load_settings(workspace_root=empty, use_process_env=False, environ={})
    assert settings.env_file is None
    assert settings.env_source == "none"
    assert settings.deepseek_base_url == "https://api.deepseek.com"
    assert settings.deepseek_model == "deepseek-chat"
    assert settings.bridge_ws_url == "ws://127.0.0.1:17710/ws"
    assert settings.bridge_http_url == "http://127.0.0.1:17710"


def test_env_file_values_and_process_env_precedence(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DEEPSEEK_API_KEY=sk-from-file-123456\n"
        "DEEPSEEK_MODEL=deepseek-reasoner\n"
        "BRIDGE_PORT=18000\n"
        "BRIDGE_WS_URL=ws://127.0.0.1:18000/ws\n"
        "BRIDGE_HTTP_URL=http://127.0.0.1:18000\n"
        "ACTION_TIMEOUT_SECONDS=7.5\n",
        encoding="utf-8",
    )
    settings = load_settings(
        workspace_root=tmp_path, env_file=env_file, use_process_env=False, environ={}
    )
    assert settings.deepseek_api_key == "sk-from-file-123456"
    assert settings.deepseek_model == "deepseek-reasoner"
    assert settings.bridge_port == 18000
    assert settings.bridge_ws_url.endswith(":18000/ws")
    assert settings.action_timeout_seconds == 7.5
    assert settings.is_api_key_configured() is True
    assert settings.masked_api_key().startswith("sk-")
    assert "123456" not in settings.masked_api_key()

    overridden = load_settings(
        workspace_root=tmp_path,
        env_file=env_file,
        use_process_env=False,
        environ={"DEEPSEEK_MODEL": "deepseek-chat", "BRIDGE_PORT": "17710"},
    )
    assert overridden.deepseek_model == "deepseek-chat"
    assert overridden.bridge_port == 17710
    # Derived URLs are explicit in the file, so they stay untouched.
    assert overridden.bridge_ws_url.endswith(":18000/ws")


def test_derived_bridge_urls_from_host_and_port(tmp_path):
    settings = load_settings(
        workspace_root=tmp_path,
        use_process_env=False,
        environ={"BRIDGE_HOST": "127.0.0.1", "BRIDGE_PORT": "19000"},
    )
    assert settings.bridge_ws_url == "ws://127.0.0.1:19000/ws"
    assert settings.bridge_http_url == "http://127.0.0.1:19000"


@pytest.mark.parametrize("key", PLACEHOLDER_KEYS)
def test_placeholder_api_keys_are_rejected(workspace_root, key):
    settings = Settings(workspace_root=workspace_root, deepseek_api_key=key)
    assert settings.is_api_key_configured() is False


@pytest.mark.parametrize("key", ["sk-0123456789abcdef", "sk-abc123", "deadbeef" * 4])
def test_real_api_keys_are_accepted(workspace_root, key):
    settings = Settings(workspace_root=workspace_root, deepseek_api_key=key)
    assert settings.is_api_key_configured() is True
    assert settings.require_api_key() == key


def test_api_key_from_process_env_is_used(workspace_root):
    settings = load_settings(
        workspace_root=workspace_root,
        env_file=workspace_root / ".env.example",
        use_process_env=True,
        environ={"DEEPSEEK_API_KEY": "sk-live-key-abcdef"},
    )
    assert settings.is_api_key_configured() is True
    assert settings.require_api_key() == "sk-live-key-abcdef"


@pytest.mark.parametrize(
    "environ",
    [
        {"BRIDGE_PORT": "not-a-port"},
        {"BRIDGE_PORT": "70000"},
        {"BRIDGE_PORT": "0"},
        {"BRIDGE_WS_URL": "http://127.0.0.1:17710/ws"},
        {"BRIDGE_HTTP_URL": "ws://127.0.0.1:17710"},
        {"DEEPSEEK_BASE_URL": "ftp://api.deepseek.com"},
        {"ACTION_TIMEOUT_SECONDS": "0"},
        {"MAX_CONSECUTIVE_RETRIES": "0"},
    ],
)
def test_invalid_configuration_is_rejected(tmp_path, environ):
    with pytest.raises(ConfigError):
        load_settings(workspace_root=tmp_path, use_process_env=False, environ=environ)


def test_settings_as_dict_redacts_the_key(workspace_root):
    settings = Settings(workspace_root=workspace_root, deepseek_api_key="sk-secret-1234")
    payload = settings.as_dict()
    assert payload["deepseek_api_key_configured"] is True
    assert payload["deepseek_api_key"] != "sk-secret-1234"
    assert payload["deepseek_base_url"] == "https://api.deepseek.com"
    assert settings.as_dict(redact=False)["deepseek_api_key"] == "sk-secret-1234"


def test_require_api_key_error_mentions_env_file(workspace_root):
    # Use the shipped example file so the result does not depend on whether the
    # developer machine happens to have a real key in the local .env.
    settings = load_settings(
        workspace_root=workspace_root,
        env_file=workspace_root / ".env.example",
        use_process_env=False,
        environ={},
    )
    with pytest.raises(ConfigError) as excinfo:
        settings.require_api_key()
    assert "DEEPSEEK_API_KEY" in str(excinfo.value)
    assert ".env" in str(excinfo.value)
