"""Tests for i18n locale detection, key parity, and SettingsStore."""

from pathlib import Path

from src import i18n
from src.storage import SettingsStore


def test_strings_key_parity() -> None:
    en_keys = set(i18n.STRINGS["en"].keys())
    fa_keys = set(i18n.STRINGS["fa"].keys())
    assert en_keys == fa_keys


def test_detect_system_language(monkeypatch) -> None:
    for var in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    assert i18n.detect_system_language() == "en"
    assert i18n.resolve_language("auto") == "en"

    monkeypatch.setenv("LC_ALL", "fa_IR.UTF-8")
    assert i18n.detect_system_language() == "fa"
    assert i18n.resolve_language("auto") == "fa"
    assert i18n.resolve_language("en") == "en"

    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    assert i18n.resolve_language("fa") == "fa"


def test_settings_store_roundtrip(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    defaults = store.load()
    assert defaults["language"] == "auto"
    assert defaults["color_scheme"] == "default"
    assert defaults["auto_mark_read"] is False
    assert defaults["notifications_enabled"] is True
    assert defaults["notification_preview"] is True

    store.save(
        {
            "language": "fa",
            "color_scheme": "dark",
            "auto_mark_read": True,
            "notifications_enabled": False,
            "notification_preview": False,
        }
    )
    loaded = store.load()
    assert loaded == {
        "language": "fa",
        "color_scheme": "dark",
        "auto_mark_read": True,
        "notifications_enabled": False,
        "notification_preview": False,
    }
