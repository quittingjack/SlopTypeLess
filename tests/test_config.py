"""Unit tests for configuration loading, validation, and hotkey mapping."""

from pathlib import Path
import pytest

from sloptypeless.config import (
    AppConfig,
    format_hotkey_display,
    load_config,
    parse_hotkey_vk,
    save_config,
)


def test_parse_hotkey_vk_variants():
    assert parse_hotkey_vk("right_alt") == 0xA5
    assert parse_hotkey_vk("Right-Alt") == 0xA5
    assert parse_hotkey_vk("ralt") == 0xA5
    assert parse_hotkey_vk("caps_lock") == 0x14
    assert parse_hotkey_vk("f13") == 0x7C
    assert parse_hotkey_vk("0xA5") == 0xA5
    assert parse_hotkey_vk(165) == 0xA5

    with pytest.raises(ValueError):
        parse_hotkey_vk("not_a_real_key")
    with pytest.raises(ValueError):
        parse_hotkey_vk("")


def test_format_hotkey_display():
    assert format_hotkey_display("right_alt") == "Right Alt"
    assert format_hotkey_display("f13") == "F13"
    assert format_hotkey_display("0xA3") == "Right Ctrl"


def test_config_roundtrip_and_defaults(tmp_path: Path):
    cfg_path = tmp_path / "config.json"
    cfg, returned_path = load_config(cfg_path, create_if_missing=True)
    assert returned_path == cfg_path
    assert cfg_path.exists()
    assert cfg.model == "gemini-transcribe-1"
    assert cfg.hotkey == "right_alt"
    assert cfg.trigger_mode == "toggle"
    assert cfg.overlay_position == "bottom"
    assert cfg.min_hold_seconds == 0.4

    cfg.hotkey = "f9"
    cfg.trigger_mode = "hold"
    cfg.model = "gemini-2.5-flash"
    save_config(cfg, cfg_path)

    reloaded, _ = load_config(cfg_path, create_if_missing=False)
    assert reloaded.hotkey == "f9"
    assert reloaded.hotkey_vk == 0x78
    assert reloaded.trigger_mode == "hold"
    assert reloaded.model == "gemini-2.5-flash"


def test_config_validation_rejects_invalid_values():
    with pytest.raises(ValueError):
        AppConfig.from_dict({"trigger_mode": "invalid"})
    with pytest.raises(ValueError):
        AppConfig.from_dict({"overlay_position": "left"})
    with pytest.raises(ValueError):
        AppConfig.from_dict({"min_hold_seconds": 0.01})
    with pytest.raises(ValueError):
        AppConfig.from_dict({"api_mode": "unknown"})


def test_resolve_api_key_priority(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-key-1")
    monkeypatch.setenv("GOOGLE_API_KEY", "env-key-2")

    cfg = AppConfig(gemini_api_key="cfg-key")
    assert cfg.resolve_api_key() == ("cfg-key", "config.json")

    cfg_empty = AppConfig(gemini_api_key="")
    assert cfg_empty.resolve_api_key() == ("env-key-1", "env:GEMINI_API_KEY")

    monkeypatch.delenv("GEMINI_API_KEY")
    assert cfg_empty.resolve_api_key() == ("env-key-2", "env:GOOGLE_API_KEY")

    monkeypatch.delenv("GOOGLE_API_KEY")
    assert cfg_empty.resolve_api_key() == ("", "")
