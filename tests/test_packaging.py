"""Packaging, entrypoints, modular UI architecture, and Freedesktop desktop metadata tests."""

from __future__ import annotations

import configparser
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from src.app import APP_ID
from src.ui.chat_profile_dialog import ChatProfileDialog as DirectChatProfileDialog
from src.ui.chat_sync import ChatSyncMixin
from src.ui.chat_timeline import ChatTimelineMixin
from src.ui.composer_media import ComposerMediaMixin
from src.ui.main_window import MainWindow
from src.ui.message_actions import MessageActionsMixin
from src.ui.profile_dialog import ChatProfileDialog as ReexportedChatProfileDialog

ROOT = Path(__file__).resolve().parent.parent


def test_python_module_entrypoint_invokes_app_main(monkeypatch) -> None:
    import src.app as app_mod

    called: list[list[str]] = []
    monkeypatch.setattr(sys, "argv", ["peyk", "--dummy"])
    monkeypatch.setattr(app_mod, "main", lambda argv=None: (called.append(list(argv or [])), 0)[1])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("src", run_name="__main__")
    assert exc.value.code == 0
    assert called == [["peyk", "--dummy"]]


def test_check_imports_cli_flag_succeeds() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "src", "--check-imports"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_modular_ui_mixins_and_reexports() -> None:
    for mixin in (ChatSyncMixin, ChatTimelineMixin, MessageActionsMixin, ComposerMediaMixin):
        assert issubclass(MainWindow, mixin)
    assert DirectChatProfileDialog is ReexportedChatProfileDialog


def test_meson_layout_and_freedesktop_metadata(tmp_path: Path) -> None:
    assert (ROOT / "meson.build").is_file()
    assert (ROOT / "src" / "meson.build").is_file()
    assert (ROOT / "src" / "peyk.in").is_file()
    assert (ROOT / "data" / "meson.build").is_file()
    assert (ROOT / "data" / "peyk.gresource.xml").is_file()
    assert (ROOT / "po" / "meson.build").is_file()

    desktop_path = ROOT / "data" / "applications" / f"{APP_ID}.desktop.in"
    meta_path = ROOT / "data" / "metainfo" / f"{APP_ID}.metainfo.xml.in"
    icon_path = ROOT / "data" / "icons" / "scalable" / "apps" / f"{APP_ID}.svg"

    assert desktop_path.is_file()
    assert meta_path.is_file()
    assert icon_path.is_file()

    cp = configparser.ConfigParser(interpolation=None)
    cp.read(desktop_path, encoding="utf-8")
    entry = cp["Desktop Entry"]
    assert entry["Type"] == "Application"
    assert entry["Icon"] == APP_ID
    assert entry["Exec"].startswith("peyk")
    assert entry["StartupWMClass"] == APP_ID

    tree = ET.parse(meta_path)
    root = tree.getroot()
    assert root.attrib.get("type") == "desktop-application"
    assert root.findtext("id") == APP_ID
    launchable = root.find("launchable")
    assert launchable is not None and launchable.text == f"{APP_ID}.desktop"

    dfv = shutil.which("desktop-file-validate")
    if dfv:
        desktop_copy = tmp_path / f"{APP_ID}.desktop"
        shutil.copyfile(desktop_path, desktop_copy)
        r1 = subprocess.run([dfv, str(desktop_copy)], capture_output=True, text=True, check=False)
        assert r1.returncode == 0, r1.stdout + r1.stderr

    ascli = shutil.which("appstreamcli")
    if ascli:
        meta_copy = tmp_path / f"{APP_ID}.metainfo.xml"
        shutil.copyfile(meta_path, meta_copy)
        r2 = subprocess.run(
            [ascli, "validate", "--no-net", str(meta_copy)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r2.returncode == 0, r2.stdout + r2.stderr
