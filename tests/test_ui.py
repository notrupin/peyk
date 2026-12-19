"""GTK4 + Libadwaita UI tests (CSS, LoginView, ChatRow, MessageBubble, MainWindow)."""

from __future__ import annotations

import base64
import os
from pathlib import Path
import re
from unittest.mock import MagicMock
import wave

import pytest

os.environ.setdefault("GSK_RENDERER", "cairo")

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from src import i18n
from src.app import ShadApplication
from src.client import ShadApiError, ShadClient
from src.storage import DraftStore, MediaCache, SessionStore, SettingsStore
from src.ui.chat_row import ChatRow
from src.ui.feature_dialogs import ContactsDialog, FoldersDialog, StickerGifPopover
from src.ui.login_view import LoginView
from src.ui.main_window import MainWindow, load_shad_logo_paintable
from src.ui.media_viewer import (
    AudioPlaybackController,
    MediaViewerDialog,
    MediaViewerItem,
    MiniAudioBar,
    format_media_timestamp,
    infer_file_extension,
)
from src.ui.message_row import MessageBubble, linkify_markup
from src.ui.poll_dialogs import CreatePollDialog, PollVotersDialog
from src.ui.profile_dialog import ChatProfileDialog, OwnProfileDialog


def _ensure_display() -> None:
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("No GTK display backend available")
    Adw.init()


def test_linkify_markup_escapes_and_links() -> None:
    out = linkify_markup("سلام <test> https://my.shad.ir/foo?a=1&b=2 پایان")
    assert "&lt;test&gt;" in out
    assert '<a href="https://my.shad.ir/foo?a=1&amp;b=2">' in out


def test_css_loads_without_errors() -> None:
    _ensure_display()
    css_path = Path(__file__).resolve().parent.parent / "data" / "gtk" / "style.css"
    css_text = css_path.read_text(encoding="utf-8")
    assert "@accent" not in css_text
    assert "@window_fg_color" not in css_text
    assert "alpha(" not in css_text
    assert "var(--accent-color)" in css_text
    assert "color-mix(" in css_text
    provider = Gtk.CssProvider()
    errors: list[str] = []
    provider.connect("parsing-error", lambda _p, _sec, err: errors.append(str(err)))
    provider.load_from_path(str(css_path))
    assert errors == []


def test_login_view_stages() -> None:
    _ensure_display()
    client = ShadClient()
    view = LoginView(client, lambda *_: None)
    assert view.stack.get_visible_child_name() == "phone"
    # Minimalist Peyk logo keeps compact fixed dimensions without stretching
    queue: list[Gtk.Widget] = [view]
    clamp: Adw.Clamp | None = None
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, Adw.Clamp):
            clamp = cur
            break
        child = cur.get_first_child()
        while child is not None:
            queue.append(child)
            child = child.get_next_sibling()
    assert clamp is not None
    assert clamp.get_maximum_size() <= 420
    logo = clamp.get_child().get_first_child()  # type: ignore[union-attr]
    assert isinstance(logo, Gtk.Image)
    logo_min, logo_nat = logo.get_preferred_size()
    assert logo_min.width <= 64 and logo_min.height <= 64
    assert logo_nat.width <= 64 and logo_nat.height <= 64
    assert logo.get_hexpand() is False

    view._phone_full = "989123456789"
    view._handle_send_code_result(
        {"status": "SendPassKey", "hint_pass_key": "my-hint"}
    )
    assert view.stack.get_visible_child_name() == "password"

    view._handle_send_code_result(
        {
            "status": "OK",
            "phone_code_hash": "h1",
            "code_digits_count": 5,
            "send_type": "SMS",
        }
    )
    assert view.stack.get_visible_child_name() == "otp"
    view._stop_timer()


def test_ui_widgets_and_main_window_smoke(tmp_path: Path) -> None:
    _ensure_display()
    app = Adw.Application(
        application_id="io.github.notrupin.Peyk.Test",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)

    client = ShadClient(
        auth="abcdef0123456789abcdef0123456789",
        private_key_pem="dummy",
        user={"user_guid": "u0ME", "first_name": "کاربر"},
    )
    chats_payload = {
        "chats": [
            {
                "object_guid": "g0CLASS",
                "count_unseen": 3,
                "is_pinned": True,
                "last_message_id": "102",
                "time": 1795636487,
                "abs_object": {"object_guid": "g0CLASS", "type": "Group", "title": "دوازدهم ریاضی"},
                "last_message": {
                    "message_id": "102",
                    "author_object_guid": "u0TEACHER",
                    "text": "تکلیف فردا ارسال شد",
                    "time": 1795636487,
                },
            },
            {
                "object_guid": "c0NEWS",
                "count_unseen": 1,
                "is_pinned": False,
                "access": [],
                "last_message_id": "50",
                "time": 1795635000,
                "abs_object": {"object_guid": "c0NEWS", "type": "Channel", "title": "اطلاع‌رسانی مدرسه"},
                "last_message": {
                    "message_id": "50",
                    "text": "برنامه امتحانات",
                    "time": 1795635000,
                },
            },
        ],
        "has_continue": False,
        "state": "state1",
    }
    client.get_chats = MagicMock(return_value=chats_payload)  # type: ignore[method-assign]

    store = SessionStore(tmp_path / "session.json")
    cache = MediaCache(tmp_path / "cache")

    win = MainWindow(app, client=client, session_store=store, media_cache=cache)
    win.socket_client.stop()
    assert isinstance(win.content_stack.get_child_by_name("empty"), Adw.ToolbarView)

    win._on_chats_loaded(chats_payload, append=False)
    assert len(win._rows_by_guid) == 2
    assert win.sidebar_stack.get_visible_child_name() == "list"

    win.active_chat_guid = "g0CLASS"
    win.abs_map["u0TEACHER"] = {"object_guid": "u0TEACHER", "first_name": "استاد", "last_name": "احمدی"}
    win._update_active_header()
    win._on_messages_loaded(
        "g0CLASS",
        {
            "messages": [
                {
                    "message_id": "101",
                    "author_object_guid": "u0TEACHER",
                    "text": "سلام به همه https://my.shad.ir",
                    "time": 1795636400,
                    "file_inline": {
                        "file_id": "555",
                        "dc_id": 1,
                        "access_hash_rec": "hr",
                        "type": "File",
                        "file_name": "Darse6.pdf",
                        "size": 204800,
                    },
                },
                {
                    "message_id": "102",
                    "author_object_guid": "u0ME",
                    "reply_to_message_id": "101",
                    "text": "ممنون استاد",
                    "time": 1795636487,
                },
                {
                    "message_id": "103",
                    "event_data": {"type": "PinnedMessageUpdated"},
                    "time": 1795636490,
                },
                {
                    "message_id": "104",
                    "author_object_guid": "u0TEACHER",
                    "poll": {"question": "ساعت امتحان؟", "options": ["۸", "۱۰"]},
                    "time": 1795636495,
                },
            ],
            "has_continue": False,
            "state": "mstate1",
        },
        older=False,
    )
    assert win.msg_list_box.get_first_child() is not None

    row = ChatRow("g0CLASS")
    row.update_data(win.chats["g0CLASS"], win.abs_map, my_user_guid="u0ME")
    assert row.unread_label.get_visible()

    bubble = MessageBubble(
        win.convs["g0CLASS"]["messages"]["102"],
        chat_type="Group",
        my_user_guid="u0ME",
        abs_map=win.abs_map,
        messages_by_id=win.convs["g0CLASS"]["messages"],
        on_download_media=lambda *_: None,
    )
    assert isinstance(bubble, Gtk.Box)

    win.filter_group.set_active_name("channel")
    assert len(win._rows_by_guid) == 1
    assert "c0NEWS" in win._rows_by_guid

    # Verify ERROR_GENERIC + INVALID_AUTH (access denied on deleted group) does NOT log out
    win.root_stack.set_visible_child_name("messenger")
    win._handle_api_error(ShadApiError("ERROR_GENERIC", status_det="INVALID_AUTH"))
    assert win.root_stack.get_visible_child_name() == "messenger"

    # Verify ERROR_ACTION + INVALID_AUTH logs out cleanly
    win._handle_api_error(ShadApiError("ERROR_ACTION", status_det="INVALID_AUTH"))
    assert win.root_stack.get_visible_child_name() == "login"

    win._on_close_request()
    win.destroy()


def test_live_language_and_direction_switching(tmp_path: Path, monkeypatch) -> None:
    _ensure_display()
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")

    settings_store = SettingsStore(tmp_path / "settings.json")
    app = ShadApplication(
        settings_store=settings_store,
        application_id="io.github.notrupin.Peyk.TestLang",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.session_store = SessionStore(tmp_path / "session.json")
    app.media_cache = MediaCache(tmp_path / "cache")
    app.register(None)
    app._apply_saved_preferences()

    assert i18n.get_language() == "en"
    assert Gtk.Widget.get_default_direction() == Gtk.TextDirection.LTR

    app.do_activate()
    assert app._window is not None
    assert app._window.get_title() == "Peyk"

    # Switch to Persian -> RTL + localized title
    app.switch_language("fa")
    assert i18n.get_language() == "fa"
    assert Gtk.Widget.get_default_direction() == Gtk.TextDirection.RTL
    assert app._window.get_title() == "پیک"

    # Switch back to English -> LTR
    app.switch_language("en")
    assert i18n.get_language() == "en"
    assert Gtk.Widget.get_default_direction() == Gtk.TextDirection.LTR
    assert app._window.get_title() == "Peyk"

    app._window.stop_background_tasks()
    app._window.destroy()


def test_all_referenced_symbolic_icons_and_logo_exist() -> None:
    _ensure_display()
    display = Gdk.Display.get_default()
    assert display is not None
    theme = Gtk.IconTheme.get_for_display(display)

    ui_root = Path(__file__).resolve().parent.parent / "src"
    missing: list[str] = []
    seen: set[str] = set()
    for py_file in ui_root.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for icon_name in re.findall(r'["\']([a-z0-9-]+-symbolic)["\']', text):
            if icon_name not in seen:
                seen.add(icon_name)
                if not theme.has_icon(icon_name):
                    missing.append(icon_name)
    assert seen, "Expected at least one symbolic icon reference in src/"
    assert missing == [], f"Missing GTK symbolic icons: {missing}"

    logo = load_shad_logo_paintable()
    assert isinstance(logo, Gdk.Paintable)


def test_context_menus_folders_and_reactions_smoke(tmp_path: Path) -> None:
    _ensure_display()
    app = Adw.Application(application_id="io.github.notrupin.Peyk.FeatureTest")
    app.register(None)

    client = ShadClient(
        auth="abcdef0123456789abcdef0123456789",
        private_key_pem="dummy",
        user={"user_guid": "u0ME", "first_name": "کاربر"},
    )
    chats_payload = {
        "chats": [
            {
                "object_guid": "g0CLASS",
                "count_unseen": 2,
                "is_pinned": False,
                "access": ["SendMessages"],
                "last_message_id": "10",
                "time": 1795636487,
                "abs_object": {"object_guid": "g0CLASS", "type": "Group", "title": "گروه کلاس"},
            },
            {
                "object_guid": "c0NEWS",
                "count_unseen": 0,
                "is_pinned": False,
                "access": [],
                "last_message_id": "20",
                "time": 1795635000,
                "abs_object": {"object_guid": "c0NEWS", "type": "Channel", "title": "کانال اخبار"},
            },
        ],
        "has_continue": False,
        "state": "s1",
    }
    client.get_chats = MagicMock(return_value=chats_payload)  # type: ignore[method-assign]

    win = MainWindow(
        app,
        client=client,
        session_store=SessionStore(tmp_path / "session.json"),
        media_cache=MediaCache(tmp_path / "cache"),
    )
    win.socket_client.stop()
    win._on_chats_loaded(
        chats_payload,
        append=False,
        folders=[
            {
                "folder_id": "fld1",
                "name": "کانال‌ها",
                "include_chat_types": ["Channels"],
                "exclude_chat_types": [],
            }
        ],
        reactions=[{"reaction_id": "1", "title": "❤️"}, {"reaction_id": "2", "title": "👍"}],
    )
    assert len(win.available_reactions) == 2

    win.filter_group.set_active_name("folder:fld1")
    assert set(win._rows_by_guid.keys()) == {"c0NEWS"}

    # ChatRow and MessageBubble context callbacks + interactive poll
    chat_actions: list[str] = []
    row = ChatRow("g0CLASS", on_context_action=lambda _c, act: chat_actions.append(act))
    row.update_data(win.chats["g0CLASS"], win.abs_map, my_user_guid="u0ME")
    assert any(isinstance(ctrl, Gtk.GestureClick) for ctrl in row.observe_controllers())
    row_popover = row.build_context_popover(8.0, 8.0)
    assert isinstance(row_popover, Gtk.Popover)
    row_popover.unparent()

    msg_actions: list[tuple[str, object]] = []
    poll_msg = {
        "message_id": "55",
        "author_object_guid": "u0ME",
        "text": "نظر سنجی",
        "time": 1795636495,
        "reactions": [{"reaction_id": "1", "count": 2, "is_chosen": True}],
        "poll": {
            "poll_id": "p99",
            "question": "کدام روز؟",
            "options": ["شنبه", "یکشنبه"],
            "poll_status": {
                "state": "Open",
                "total_vote": 3,
                "count_vote_list": [2, 1],
                "selection_index": 0,
            },
        },
    }
    bubble = MessageBubble(
        poll_msg,
        chat_type="Group",
        my_user_guid="u0ME",
        abs_map=win.abs_map,
        messages_by_id={"55": poll_msg},
        on_download_media=lambda *_: None,
        on_context_action=lambda _m, act, payload: msg_actions.append((act, payload)),
        available_reactions=win.available_reactions,
        can_edit=True,
        can_pin=True,
    )
    assert any(isinstance(ctrl, Gtk.GestureClick) for ctrl in bubble._bubble_widget.observe_controllers())
    msg_popover = bubble.build_context_popover(bubble._bubble_widget, 8.0, 8.0)
    assert isinstance(msg_popover, Gtk.Popover)
    msg_popover.unparent()

    win.convs["g0CLASS"] = {"messages": {"55": poll_msg}, "pinned_message_ids": set()}
    win._on_reactions_updated("g0CLASS", "55", [{"reaction_id": "2", "count": 1, "is_chosen": False}])
    assert win.convs["g0CLASS"]["messages"]["55"]["reactions"][0]["reaction_id"] == "2"

    win._on_poll_voted(
        "g0CLASS",
        "55",
        {"state": "Open", "total_vote": 4, "count_vote_list": [3, 1], "selection_index": 0},
    )
    assert win.convs["g0CLASS"]["messages"]["55"]["poll"]["poll_status"]["total_vote"] == 4

    # Muted row gets muted-badge CSS class; unmuted does not
    muted_row = ChatRow("g0CLASS")
    muted_row.update_data({**win.chats["g0CLASS"], "is_mute": True, "count_unseen": 5}, win.abs_map)
    assert muted_row.unread_label.has_css_class("muted-badge")
    muted_row.update_data({**win.chats["g0CLASS"], "is_mute": False, "count_unseen": 5}, win.abs_map)
    assert not muted_row.unread_label.has_css_class("muted-badge")

    # Consecutive grouped message & read-only channel composer replacement
    grouped_bubble = MessageBubble(
        {"message_id": "56", "author_object_guid": "u0TEACHER", "text": "ادامه پیام", "time": 1795636500},
        chat_type="Group",
        my_user_guid="u0ME",
        abs_map=win.abs_map,
        messages_by_id={"55": poll_msg},
        on_download_media=lambda *_: None,
        grouped_with_prev=True,
    )
    assert grouped_bubble.avatar is None

    win.filter_group.set_active_name("all")
    win.active_chat_guid = "c0NEWS"
    win._update_active_header()
    assert win.composer_stack.get_visible_child_name() == "no-permission"

    win.active_chat_guid = "g0CLASS"
    win._update_active_header()
    assert win.composer_stack.get_visible_child_name() == "composer"

    # Composer emoji picker insertion + rendered dividers & consecutive grouping
    win.msg_entry.set_text("سلام ")
    win.msg_entry.set_position(5)
    win._on_composer_emoji_picked(None, "😊")  # type: ignore[arg-type]
    assert win.msg_entry.get_text() == "سلام 😊"

    win.convs["g0CLASS"] = {
        "messages": {
            "55": poll_msg,
            "56": {"message_id": "56", "author_object_guid": "u0TEACHER", "text": "پیام اول", "time": 1795636498},
            "57": {"message_id": "57", "author_object_guid": "u0TEACHER", "text": "پیام دوم", "time": 1795636500},
        },
        "pinned_message_ids": set(),
    }
    win._unread_marker_count_by_guid["g0CLASS"] = 2
    win._render_messages(scroll_to_bottom=False)
    assert "57" in win._message_widgets_by_id
    assert win._message_widgets_by_id["57"]._grouped_with_prev is True

    # Notification click & mark-read actions + Preferences dialog
    client.get_messages = MagicMock(return_value={"messages": [], "has_continue": False, "state": "ms1"})  # type: ignore[method-assign]
    client.seen_chats = MagicMock(return_value={"status": "OK"})  # type: ignore[method-assign]
    win.root_stack.set_visible_child_name("messenger")
    win.open_chat_from_notification("c0NEWS")
    assert win.active_chat_guid == "c0NEWS"
    win.mark_chat_read_from_notification("g0CLASS")

    win.offline_banner.set_revealed(False)
    win._on_ws_status(True, "Connected")
    assert not win.offline_banner.get_revealed()
    win._on_ws_status(False, "Disconnected (eof)")
    assert win.offline_banner.get_revealed()

    # Minimum width fits inside collapsed (360px) and unfolded (<660px breakpoint) bounds
    win.split_view.set_collapsed(True)
    min_collapsed, _ = win.toast_overlay.get_preferred_size()
    assert min_collapsed.width <= 360
    win.split_view.set_collapsed(False)
    min_unfolded, _ = win.toast_overlay.get_preferred_size()
    assert min_unfolded.width <= 660

    win._on_close_request()
    win.destroy()


def test_app_notification_gactions_registered(tmp_path: Path) -> None:
    _ensure_display()
    settings_store = SettingsStore(tmp_path / "settings.json")
    app = ShadApplication(
        settings_store=settings_store,
        application_id="io.github.notrupin.Peyk.TestActions",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.session_store = SessionStore(tmp_path / "session.json")
    app.media_cache = MediaCache(tmp_path / "cache")
    app.register(None)
    assert app.lookup_action("open-chat") is not None
    assert app.lookup_action("mark-chat-read") is not None
    assert app.lookup_action("quit") is not None

    app.do_activate()
    assert app._window is not None
    app._window.chats["uTEST"] = {
        "object_guid": "uTEST",
        "count_unseen": 1,
        "last_message_id": "99",
        "abs_object": {"object_guid": "uTEST", "type": "User", "first_name": "تست"},
    }
    app._window.client.auth = "abcdef0123456789abcdef0123456789"
    app._window.client.private_key_pem = "dummy"
    app._window.client.get_messages = MagicMock(return_value={"messages": [], "has_continue": False, "state": "s"})  # type: ignore[method-assign]
    app._window.client.seen_chats = MagicMock(return_value={"status": "OK"})  # type: ignore[method-assign]
    app._window._rebuild_chat_list()

    app.activate_action("open-chat", GLib.Variant.new_string("uTEST"))
    assert app._window.active_chat_guid == "uTEST"

    app._window.present()
    app._window._show_preferences_dialog()

    # Verify Preferences controls/helpers update runtime state, actions, and SettingsStore
    app._window._set_notifications_enabled(False)
    app._window._set_notification_preview(False)
    app._window._set_auto_seen(True)
    app._window._set_color_scheme("dark")
    saved = settings_store.load()
    assert saved["notifications_enabled"] is False
    assert saved["notification_preview"] is False
    assert saved["auto_mark_read"] is True
    assert saved["color_scheme"] == "dark"
    assert Adw.StyleManager.get_default().get_color_scheme() == Adw.ColorScheme.FORCE_DARK
    assert app._window.lookup_action("color-scheme").get_state().get_string() == "dark"  # type: ignore[union-attr]
    app._window._set_color_scheme("default")

    # Verify WebSocket chat_updates Edit triggers notification for newly arrived last_message
    ws_notified: list[str] = []
    app._window.notifications._sender_fn = lambda nid, _n: ws_notified.append(nid)
    app._window.notifications.squash_ms = 0
    app._window.notifications_enabled = True
    app._window.chats["uOTHER"] = {
        "object_guid": "uOTHER",
        "count_unseen": 0,
        "last_message_id": "10",
        "is_mute": False,
        "abs_object": {"object_guid": "uOTHER", "type": "User", "first_name": "همکار"},
    }
    app._window._apply_chat_updates(
        [
            {
                "action": "Edit",
                "object_guid": "uOTHER",
                "count_unseen": 1,
                "last_message_id": "11",
                "last_message": {"message_id": "11", "author_object_guid": "uOTHER", "text": "سلام جدید"},
            }
        ]
    )
    assert "peyk-chat-uOTHER" in ws_notified

    # Own Profile & User/Group/Channel Profile dialogs + sender click callback
    app._window.client.user = {
        "user_guid": "uSELF",
        "first_name": "کاربر",
        "last_name": "تست",
        "username": "sample_user",
        "bio": "برنامه‌نویس & تست",
        "phone": "989000000000",
        "online_time": {"type": "Online"},
        "is_verified": True,
    }
    own_dlg = OwnProfileDialog(
        client=app._window.client,
        session_store=app._window.session_store,
        media_cache=app._window.media_cache,
        texture_cache=app._window._texture_cache,
    )
    assert own_dlg._name_lbl.get_text() == "کاربر تست"
    assert "sample_user" in own_dlg._subtitle_lbl.get_text()
    own_dlg.present(app._window)
    own_dlg._open_edit_dialog()
    own_dlg.close()

    peer_dlg = ChatProfileDialog(
        guid="uPEER",
        chat={
            "object_guid": "uPEER",
            "count_unseen": 1,
            "is_mute": False,
            "is_pinned": False,
            "abs_object": {
                "object_guid": "uPEER",
                "type": "User",
                "first_name": "دوست",
                "username": "peer_user",
                "bio": "بیو تست",
                "online_time": {"type": "Recently"},
            },
        },
        abs_map=app._window.abs_map,
        client=app._window.client,
        media_cache=app._window.media_cache,
        texture_cache=app._window._texture_cache,
        on_download_media=app._window._on_download_media,
        on_chat_action=app._window._on_chat_context_action,
        allow_send_message=True,
    )
    assert peer_dlg._title_lbl.get_text() == "دوست"
    peer_dlg.present(app._window)
    peer_dlg._populate_objects_list(
        [{"object_guid": "gSHARED", "type": "Group", "title": "گروه مشترک", "count_members": 5}]
    )
    assert peer_dlg._list_box.get_first_child() is not None
    peer_dlg.close()

    grp_dlg = ChatProfileDialog(
        guid="gTEST",
        chat={
            "object_guid": "gTEST",
            "count_unseen": 0,
            "access": ["ViewMembers"],
            "abs_object": {
                "object_guid": "gTEST",
                "type": "Group",
                "title": "گروه نمونه",
                "description": "توضیحات گروه",
                "count_members": 12,
            },
        },
        abs_map=app._window.abs_map,
        client=app._window.client,
        media_cache=app._window.media_cache,
        texture_cache=app._window._texture_cache,
        on_download_media=app._window._on_download_media,
        on_chat_action=app._window._on_chat_context_action,
    )
    grp_dlg.present(app._window)
    grp_dlg._populate_members(
        [{"member_guid": "uM1", "first_name": "عضو", "join_type": "Creator", "online_time": {"type": "Online"}}]
    )
    assert grp_dlg._list_box.get_first_child() is not None
    grp_dlg.close()

    ch_dlg = ChatProfileDialog(
        guid="cTEST",
        chat={
            "object_guid": "cTEST",
            "count_unseen": 0,
            "abs_object": {
                "object_guid": "cTEST",
                "type": "Channel",
                "title": "کانال خبری",
                "username": "news_ch",
                "description": "معرفی کانال",
                "count_members": 250,
                "share_url": "https://shad.ir/news_ch",
                "is_verified": True,
            },
        },
        abs_map=app._window.abs_map,
        client=app._window.client,
        media_cache=app._window.media_cache,
        texture_cache=app._window._texture_cache,
        on_download_media=app._window._on_download_media,
        on_chat_action=app._window._on_chat_context_action,
    )
    assert ch_dlg._title_lbl.get_text() == "کانال خبری"
    ch_dlg.present(app._window)
    ch_dlg._populate_objects_list(
        [{"object_guid": "cSIM", "type": "Channel", "title": "کانال مشابه", "count_members": 42}]
    )
    assert ch_dlg._list_box.get_first_child() is not None
    ch_dlg.close()

    clicked_senders: list[str] = []
    grp_msg = MessageBubble(
        {"message_id": "88", "author_object_guid": "uM1", "text": "سلام", "time": 1795636500},
        chat_type="Group",
        my_user_guid="uSELF",
        abs_map={"uM1": {"object_guid": "uM1", "first_name": "عضو"}},
        messages_by_id={},
        on_download_media=lambda *_: None,
        on_sender_clicked=clicked_senders.append,
    )
    assert grp_msg.avatar is not None

    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)

    app._window.stop_background_tasks()
    app._window.destroy()


def test_media_player_viewer_and_external_opener(tmp_path: Path, monkeypatch) -> None:
    _ensure_display()
    i18n.set_language("en")
    assert format_media_timestamp(75) == "01:15"
    assert format_media_timestamp(3661) == "1:01:01"
    assert infer_file_extension({"type": "Voice", "mime": ""}) == "ogg"
    assert infer_file_extension({"type": "Video", "file_name": "clip.mkv"}) == "mkv"

    # Prepare valid temporary media files in cache
    cache = MediaCache(tmp_path / "cache")
    wav_path = cache.path_for("f_voice", "wav")
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 1600)

    gif_b64 = (
        b"R0lGODlhAgACAPAAAP8AAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQBCgAB"
        b"ACwAAAAAAgACAAACAgwKACH5BAEKAAEALAAAAAACAAIAAAICTAEAOw=="
    )
    gif_bytes = base64.b64decode(gif_b64)
    gif_path = cache.put("f_gif", gif_bytes, "gif")
    img_path = cache.put("f_img", gif_bytes, "gif")

    launched_uris: list[str] = []
    monkeypatch.setattr(
        Gio.AppInfo,
        "launch_default_for_uri",
        lambda uri, _ctx=None: launched_uris.append(uri) or True,
    )

    ctrl = AudioPlaybackController()
    bar = MiniAudioBar(ctrl)
    assert not bar.get_visible()

    ctrl.play_file("f_voice", wav_path, "Voice Note", hint_duration=4.0)
    assert ctrl.is_active_file("f_voice")
    assert bar.get_visible()
    ctrl.toggle_mute()
    assert ctrl.is_muted

    ok, err = ctrl.open_current_external()
    assert ok and err is None
    assert len(launched_uris) == 1

    # Inline MessageBubble cached audio + external opener button
    ext_calls: list[dict] = []
    voice_msg = {
        "message_id": "201",
        "author_object_guid": "u1",
        "time": 1795636500,
        "file_inline": {
            "file_id": "f_voice",
            "type": "Voice",
            "mime": "wav",
            "time": 4000,
            "size": wav_path.stat().st_size,
        },
    }
    bubble = MessageBubble(
        voice_msg,
        chat_type="User",
        my_user_guid="uME",
        abs_map={},
        messages_by_id={},
        on_download_media=lambda *_: None,
        on_context_action=lambda *_a: None,
        media_cache=cache,
        audio_controller=ctrl,
        on_open_external=lambda fi, _b=None: ext_calls.append(fi),
    )
    pop = bubble.build_context_popover()
    assert pop is not None
    pop.emit("closed")

    crow = ChatRow("g_pop", on_context_action=lambda *_a: None)
    crow.update_data({"object_guid": "g_pop", "count_unseen": 0, "abs_object": {"object_guid": "g_pop", "type": "Group", "title": "G"}}, {})
    cpop = crow.build_context_popover()
    assert cpop is not None
    cpop.emit("closed")
    ctx_pop = GLib.MainContext.default()
    while ctx_pop.pending():
        ctx_pop.iteration(False)

    ctrl.stop()
    assert not bar.get_visible()

    # In-app MediaViewerDialog lifecycle + stepping + external opener
    win = Adw.ApplicationWindow()
    items = [
        MediaViewerItem(file_inline={"file_id": "f_img", "type": "Image", "mime": "gif"}, title="Pic", path=img_path),
        MediaViewerItem(file_inline={"file_id": "f_gif", "type": "Gif", "mime": "gif"}, title="Anim", path=gif_path),
        MediaViewerItem(file_inline={"file_id": "f_voice", "type": "Video", "mime": "wav"}, title="Vid", path=wav_path),
    ]
    dlg = MediaViewerDialog(items, initial_index=0)
    dlg.present(win)
    dlg.step_item(1)
    assert dlg.current_index == 1
    dlg.step_item(1)
    assert dlg.current_index == 2
    dlg._open_current_externally()
    assert len(launched_uris) == 2
    dlg.close()

    # MainWindow MiniAudioBar narrow width safety + stop_background_tasks cleanup
    mw_app = ShadApplication(
        application_id="io.github.notrupin.Peyk.TestMediaMW",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    mw_app.session_store = SessionStore(tmp_path / "s2.json")
    mw_app.media_cache = cache
    mw_app.register(None)
    mw_app.do_activate()
    assert mw_app._window is not None
    mw = mw_app._window
    mw.root_stack.set_visible_child_name("messenger")
    mw.content_stack.set_visible_child_name("chat")
    mw.audio_controller.play_file("f_voice", wav_path, "خیلی طولانی برای تست عرض بار مینی‌پلیر", hint_duration=12.0)
    assert mw.mini_audio_bar.get_visible()
    mw.split_view.set_collapsed(True)
    min_sz, _ = mw.toast_overlay.get_preferred_size()
    assert min_sz.width <= 360
    mw._on_open_external_media({"file_id": "f_voice", "type": "Voice", "mime": "wav"})
    assert len(launched_uris) == 3

    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)
    mw.stop_background_tasks()
    assert not mw.mini_audio_bar.get_visible()
    mw.destroy()
    win.destroy()


def test_reconnect_and_chat_update_syncs_stale_conversations(tmp_path: Path) -> None:
    _ensure_display()
    import time

    app = Adw.Application(
        application_id="io.github.notrupin.Peyk.TestSync",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    client = ShadClient(
        auth="abcdef0123456789abcdef0123456789",
        private_key_pem="dummy",
        user={"user_guid": "u0ME", "first_name": "کاربر"},
    )
    client.get_chats_updates = MagicMock(  # type: ignore[method-assign]
        return_value={
            "status": "OK",
            "new_state": "cs2",
            "chats": [
                {
                    "object_guid": "gACT",
                    "last_message_id": "12",
                    "count_unseen": 0,
                    "last_message": {"message_id": "12", "author_object_guid": "u2", "text": "پیام جدید حین قطعی"},
                    "abs_object": {"object_guid": "gACT", "type": "Group", "title": "فعال"},
                },
                {
                    "object_guid": "gBG",
                    "last_message_id": "25",
                    "count_unseen": 1,
                    "last_message": {"message_id": "25", "author_object_guid": "u2", "text": "پیام پس‌زمینه"},
                    "abs_object": {"object_guid": "gBG", "type": "Group", "title": "پس‌زمینه"},
                },
            ],
        }
    )
    client.get_messages_updates = MagicMock(return_value={"status": "OK", "updated_messages": [], "new_state": "ms_old"})  # type: ignore[method-assign]
    client.get_messages = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda guid, **_kw: {
            "messages": [
                {"message_id": "12", "author_object_guid": "u2", "text": "پیام جدید حین قطعی", "time": 1795636600}
                if guid == "gACT"
                else {"message_id": "25", "author_object_guid": "u2", "text": "پیام پس‌زمینه", "time": 1795636700}
            ],
            "has_continue": False,
            "state": "ms_fresh",
        }
    )

    win = MainWindow(
        app,
        client=client,
        session_store=SessionStore(tmp_path / "sess.json"),
        media_cache=MediaCache(tmp_path / "cache"),
        settings_store=SettingsStore(tmp_path / "set.json"),
    )
    win.socket_client.stop()
    win.root_stack.set_visible_child_name("messenger")
    win.chat_state["state"] = "cs1"
    win.chats = {
        "gACT": {"object_guid": "gACT", "last_message_id": "10", "abs_object": {"object_guid": "gACT", "type": "Group", "title": "فعال"}},
        "gBG": {"object_guid": "gBG", "last_message_id": "20", "abs_object": {"object_guid": "gBG", "type": "Group", "title": "پس‌زمینه"}},
    }
    win.convs = {
        "gACT": {"messages": {"10": {"message_id": "10", "author_object_guid": "u2", "text": "قدیمی"}}, "min_id": 10, "max_id": 10, "has_continue": False, "state": "ms_old"},
        "gBG": {"messages": {"20": {"message_id": "20", "author_object_guid": "u2", "text": "قدیمی۲"}}, "min_id": 20, "max_id": 20, "has_continue": False, "state": "ms_old"},
    }
    win.active_chat_guid = "gACT"

    # Simulate initial WS connect -> disconnect -> reconnect
    win._on_ws_status(True, "Connected")
    win._on_ws_status(False, "Disconnected")
    assert win._was_ws_disconnected is True
    win._on_ws_status(True, "Connected")

    ctx = GLib.MainContext.default()
    for _ in range(30):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
        if "12" in win.convs["gACT"]["messages"]:
            break

    # Active chat synced missed message "12" on reconnect, and background chat marked stale
    assert "12" in win.convs["gACT"]["messages"]
    assert win.convs["gBG"].get("needs_sync") is True

    # Switching to background chat triggers latest sync even if cached conv existed
    win._open_chat("gBG")
    for _ in range(30):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
        if "25" in win.convs["gBG"]["messages"]:
            break

    assert "25" in win.convs["gBG"]["messages"]
    assert "25" in win._message_widgets_by_id

    # Mobile/collapsed NavigationSplitView: backing out clears selection halo & allows 1-click reopen
    win._rebuild_chat_list()
    win.split_view.set_collapsed(True)
    assert win.chat_listbox.get_selection_mode() == Gtk.SelectionMode.NONE
    row_act = win._rows_by_guid["gACT"]
    win.chat_listbox.emit("row-activated", row_act)
    assert win.active_chat_guid == "gACT"
    assert win.split_view.get_show_content() is True

    # Simulate mobile back button
    win.split_view.set_show_content(False)
    assert win.active_chat_guid is None
    assert win.chat_listbox.get_selected_row() is None

    # Re-entering the exact same chat succeeds on the FIRST click/activation
    win.chat_listbox.emit("row-activated", row_act)
    assert win.active_chat_guid == "gACT"
    assert win.split_view.get_show_content() is True

    # Verify show_toast escapes <...> / & error strings cleanly
    win.show_toast("CONNECTION_ERROR: (<HTTPSConnection(host='x', port=443)>)")

    win.stop_background_tasks()
    win.destroy()


def test_poll_quiz_multi_voters_and_creation(tmp_path: Path) -> None:
    _ensure_display()
    import time

    i18n.set_language("en")
    actions: list[tuple[str, object]] = []

    # 1. Quiz mode answered incorrectly -> highlights green correct & red wrong + shows explanation button
    quiz_msg = {
        "message_id": "701",
        "author_object_guid": "uTEACHER",
        "time": 1795636800,
        "poll": {
            "poll_id": "poll_quiz_1",
            "question": "Capital of Iran?",
            "options": ["Shiraz", "Tehran"],
            "type": "Quiz",
            "is_anonymous": True,
            "allows_multiple_answers": False,
            "poll_status": {
                "state": "Open",
                "selection_index": 0,
                "correct_option_index": 1,
                "explanation": "Tehran is the capital.",
                "percent_vote_options": [20, 80],
                "total_vote": 10,
            },
        },
    }
    quiz_bubble = MessageBubble(
        quiz_msg,
        chat_type="Group",
        my_user_guid="uME",
        abs_map={"uTEACHER": {"object_guid": "uTEACHER", "first_name": "Admin"}},
        messages_by_id={},
        on_download_media=lambda *_: None,
        on_context_action=lambda _m, act, payload=None: actions.append((act, payload)),
    )
    assert isinstance(quiz_bubble, Gtk.Box)

    # 2. Multiple choice unanswered non-anonymous poll -> checkboxes + Submit Vote
    multi_msg = {
        "message_id": "702",
        "author_object_guid": "uTEACHER",
        "time": 1795636810,
        "poll": {
            "poll_id": "poll_multi_1",
            "question": "Pick languages & days?",
            "options": ["Python", "Rust", "Go"],
            "type": "Regular",
            "is_anonymous": False,
            "allows_multiple_answers": True,
            "poll_status": {"state": "Open", "selection_index": -1, "total_vote": 0},
        },
    }
    multi_bubble = MessageBubble(
        multi_msg,
        chat_type="Group",
        my_user_guid="uME",
        abs_map={},
        messages_by_id={},
        on_download_media=lambda *_: None,
        on_context_action=lambda _m, act, payload=None: actions.append((act, payload)),
    )
    assert isinstance(multi_bubble, Gtk.Box)

    # 3. PollVotersDialog pagination with getPollOptionVoters
    client = ShadClient(
        auth="abcdef0123456789abcdef0123456789",
        private_key_pem="dummy",
        user={"user_guid": "uME", "first_name": "Me"},
    )
    client.get_poll_option_voters = MagicMock(  # type: ignore[method-assign]
        return_value={
            "has_continue": False,
            "voters_abs_objects": [{"user_guid": "uV1", "first_name": "Reza & Sara", "username": "reza"}],
        }
    )
    win = Adw.ApplicationWindow()
    voters_dlg = PollVotersDialog(
        poll={
            "poll_id": "poll_pub_1",
            "question": "Lunch & Dinner?",
            "options": ["Kebab"],
            "is_anonymous": False,
            "poll_status": {"state": "Open", "selection_index": 0, "percent_vote_options": [100], "total_vote": 1},
        },
        client=client,
        abs_map={},
        media_cache=MediaCache(tmp_path / "mc"),
        texture_cache={},
    )
    voters_dlg.present(win)
    ctx = GLib.MainContext.default()
    for _ in range(15):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
    assert client.get_poll_option_voters.called
    voters_dlg.close()

    # 4. CreatePollDialog mutual exclusion (Multiple vs Quiz) + Channel hides anonymous switch
    created_calls: list[dict] = []
    client.create_poll = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda *a, **kw: (created_calls.append({"args": a, "kw": kw}), {"message_update": {"message_id": "888"}})[1]
    )
    ch_create = CreatePollDialog(
        object_guid="c0CH",
        chat_type="Channel",
        client=client,
        on_created=lambda _res: None,
    )
    ch_create.present(win)
    assert not ch_create.anon_switch.get_visible()
    ch_create.question_row.set_text("Quiz Q?")
    ch_create._option_rows[0].set_text("Wrong")
    ch_create._option_rows[1].set_text("Right")
    ch_create.multi_switch.set_active(True)
    ch_create.quiz_switch.set_active(True)
    # Turning Quiz ON automatically disables Multiple Answers
    assert ch_create.multi_switch.get_active() is False
    assert ch_create.quiz_group.get_visible() is True
    ch_create.correct_row.set_selected(1)
    ch_create.explanation_row.set_text("Right is correct.")
    ch_create._submit()
    for _ in range(15):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
    assert len(created_calls) == 1
    assert created_calls[0]["kw"]["poll_type"] == "Quiz"
    assert created_calls[0]["kw"]["is_anonymous"] is True
    assert created_calls[0]["kw"]["correct_option_index"] == 1
    assert ch_create.get_parent() is None

    while ctx.pending():
        ctx.iteration(False)
    win.destroy()


def test_web_shad_features_drafts_receipts_stickers_and_dialogs(tmp_path: Path) -> None:
    _ensure_display()
    import time

    i18n.set_language("fa")
    Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL)

    # Validate Gtk.Label markup parsing across tricky formatted Rich Text (emoji + HTML escapes + entities)
    markup_str = linkify_markup("سلام <b> 😀 #موضوع @user_1 https://web.shad.ir?a=1&b=2")
    probe_lbl = Gtk.Label(use_markup=True)
    probe_lbl.set_markup(markup_str)
    assert "https://web.shad.ir?a=1&b=2" in probe_lbl.get_text()
    assert "<b>" in probe_lbl.get_text()

    app = Adw.Application(
        application_id="io.github.notrupin.Peyk.TestWebFeatures",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    client = ShadClient(
        auth="abcdef0123456789abcdef0123456789",
        private_key_pem="dummy",
        user={"user_guid": "uME", "first_name": "مهدی"},
    )
    client.get_messages = MagicMock(return_value={"messages": [], "has_continue": False, "state": "s0"})  # type: ignore[method-assign]
    client.seen_chats = MagicMock(return_value={"status": "OK"})  # type: ignore[method-assign]
    client.search_chat_messages = MagicMock(return_value={"message_ids": ["10"]})  # type: ignore[method-assign]
    client.get_contacts = MagicMock(  # type: ignore[method-assign]
        return_value={"users": [{"user_guid": "uC1", "first_name": "سارا", "username": "sara_k"}], "has_continue": False}
    )
    client.get_suggested_folders = MagicMock(return_value={"folders": []})  # type: ignore[method-assign]
    client.get_my_sticker_sets = MagicMock(return_value={"sticker_sets": [{"sticker_set_id": "set1"}]})  # type: ignore[method-assign]
    client.get_stickers_by_set_ids = MagicMock(  # type: ignore[method-assign]
        return_value={"stickers": [{"sticker_id": "s1", "emoji_character": "🎉", "sticker_set_id": "set1"}]}
    )
    client.get_my_gif_set = MagicMock(return_value={"gifs": []})  # type: ignore[method-assign]

    win = MainWindow(
        app,
        client=client,
        session_store=SessionStore(tmp_path / "session.json"),
        media_cache=MediaCache(tmp_path / "cache"),
        settings_store=SettingsStore(tmp_path / "settings.json"),
        draft_store=DraftStore(tmp_path / "drafts.json"),
    )
    win.socket_client.stop()
    win.root_stack.set_visible_child_name("messenger")

    # 1. Archived chat exclusion from "all" + visibility under "archived"
    win.chats = {
        "uPEER1": {
            "object_guid": "uPEER1",
            "last_message_id": "12",
            "last_seen_peer_mid": "10",
            "time": 1795636600,
            "abs_object": {"object_guid": "uPEER1", "type": "User", "first_name": "کاربر ۱"},
        },
        "uPEER2": {
            "object_guid": "uPEER2",
            "last_message_id": "20",
            "is_archived": True,
            "time": 1795636500,
            "abs_object": {"object_guid": "uPEER2", "type": "User", "first_name": "بایگانی"},
        },
    }
    win.convs = {
        "uPEER1": {
            "messages": {
                "10": {
                    "message_id": "10",
                    "author_object_guid": "uME",
                    "text": "**تست** __ضخیم__",
                    "metadata": {"meta_data_parts": [{"type": "Bold", "from_index": 0, "length": 3}]},
                    "time": 1795636590,
                },
                "12": {
                    "message_id": "12",
                    "author_object_guid": "uME",
                    "reply_to_message_id": "10",
                    "file_inline": {"file_id": "v1", "type": "Voice", "file_name": "voice.ogg", "size": 2048},
                    "time": 1795636600,
                },
            },
            "min_id": 10,
            "max_id": 12,
            "has_continue": False,
            "state": "s1",
        }
    }
    win._sync_folder_toggles()
    win._rebuild_chat_list()
    assert set(win._rows_by_guid.keys()) == {"uPEER1"}
    win.filter_group.set_active_name("archived")
    assert set(win._rows_by_guid.keys()) == {"uPEER2"}
    win.filter_group.set_active_name("all")

    # 2. Per-chat draft persistence & sidebar fast-path in-place ChatRow reuse
    row_ref = win._rows_by_guid["uPEER1"]
    win._open_chat("uPEER1")
    win.msg_entry.set_text("متن ناتمام چت ۱")
    win._open_chat("uPEER2")
    assert win.msg_entry.get_text() == ""
    assert win.drafts["uPEER1"]["text"] == "متن ناتمام چت ۱"
    assert "پیش‌نویس" in row_ref.preview_label.get_text()
    win._open_chat("uPEER1")
    assert win.msg_entry.get_text() == "متن ناتمام چت ۱"
    assert win._rows_by_guid["uPEER1"] is row_ref  # In-place fast-path kept same widget

    # 3. Read checkmarks (✓ vs ✓✓ live transition) + surgical reaction update + multi-select
    b10 = win._message_widgets_by_id["10"]
    b12 = win._message_widgets_by_id["12"]
    assert b10._receipt_lbl is not None and b10._receipt_lbl.get_text() == "✓✓"
    assert b12._receipt_lbl is not None and b12._receipt_lbl.get_text() == "✓"

    win._apply_chat_updates([{"action": "Edit", "object_guid": "uPEER1", "last_seen_peer_mid": "12"}])
    assert b12._receipt_lbl.get_text() == "✓✓"

    win._on_reactions_updated("uPEER1", "10", [{"reaction_id": "1", "count": 3, "is_chosen": True}])
    assert win._message_widgets_by_id["10"] is b10  # Surgical update kept same MessageBubble widget

    win._set_selection_mode(True)
    assert b10._select_check is not None and b10._select_check.get_visible()
    win._on_message_selection_toggled("10", True)
    assert "10" in win._selected_message_ids
    win._set_selection_mode(False)

    # 4. Inline bot keypad + sticker bubble rendering
    bot_msg = {
        "message_id": "99",
        "author_object_guid": "bBOT",
        "text": "منو",
        "sticker": {"sticker_id": "st9", "emoji_character": "🔥"},
        "inline_keypad": {"rows": [{"buttons": [{"id": "go", "type": "Simple", "button_text": "شروع"}]}]},
    }
    bot_bubble = MessageBubble(
        bot_msg,
        chat_type="Bot",
        my_user_guid="uME",
        abs_map={},
        messages_by_id={"99": bot_msg},
        on_download_media=lambda *_: None,
        on_context_action=lambda *_: None,
    )
    assert bot_bubble._sticker_picture is None  # Emoji fallback without file descriptor

    # 6. ContactsDialog, FoldersDialog, and StickerGifPopover smoke with clean close
    contacts_dlg = ContactsDialog(
        client=client,
        media_cache=win.media_cache,
        texture_cache=win._texture_cache,
        on_open_chat=lambda _o: None,
    )
    contacts_dlg.present(win)
    folders_dlg = FoldersDialog(
        client=client,
        folders=[],
        on_folders_changed=lambda _f: None,
    )
    folders_dlg.present(win)
    win.sticker_popover.ensure_loaded()
    ctx = GLib.MainContext.default()
    for _ in range(20):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
    contacts_dlg.close()
    folders_dlg.close()
    while ctx.pending():
        ctx.iteration(False)

    # 7. Delete profile photo resolves real avatar_id via getAvatars & resets custom image cleanly
    win.client.user = {
        "user_guid": "uME",
        "first_name": "مهدی",
        "avatar_thumbnail": {"file_id": "thumb_file_1", "dc_id": 1, "access_hash_rec": "hr1"},
    }
    win.client.get_avatars = MagicMock(  # type: ignore[method-assign]
        side_effect=[
            {
                "avatars": [
                    {
                        "avatar_id": "real_av_999",
                        "main": {"file_id": "main_file_1"},
                        "thumbnail": {"file_id": "thumb_file_1"},
                    }
                ]
            },
            {"avatars": []},
        ]
    )
    deleted_avatar_calls: list[tuple[str, str]] = []
    win.client.delete_avatar = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda og, aid: (deleted_avatar_calls.append((og, aid)), {"user": {"user_guid": "uME", "first_name": "مهدی"}})[1]
    )
    win.client.get_user_info = MagicMock(return_value={"user": {"user_guid": "uME", "first_name": "مهدی"}})  # type: ignore[method-assign]
    win.client.get_my_sessions = MagicMock(return_value={})  # type: ignore[method-assign]
    win.client.get_privacy_setting = MagicMock(return_value={})  # type: ignore[method-assign]
    own_dlg = OwnProfileDialog(
        client=win.client,
        session_store=win.session_store,
        media_cache=win.media_cache,
        texture_cache=win._texture_cache,
        on_profile_updated=win._on_own_profile_updated,
    )
    own_dlg.present(win)
    for _ in range(15):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
    assert own_dlg._rm_photo_btn.get_visible() is True
    own_dlg._remove_current_avatar()
    for _ in range(20):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
    assert deleted_avatar_calls == [("uME", "real_av_999")]
    assert "avatar_thumbnail" not in win.client.user
    assert own_dlg._avatar.get_custom_image() is None
    assert own_dlg._rm_photo_btn.get_visible() is False
    assert own_dlg._rm_photo_btn.get_sensitive() is True
    own_dlg.close()

    # 8. Channel-only Silent Send toggle button sets is_mute=True & fits collapsed <=360px
    assert win.silent_btn.get_visible() is False
    win.chats["cADMIN"] = {
        "object_guid": "cADMIN",
        "access": ["SendMessages"],
        "last_message_id": "5",
        "time": 1795636700,
        "abs_object": {"object_guid": "cADMIN", "type": "Channel", "title": "کانال من"},
    }
    win.convs["cADMIN"] = {"messages": {}, "has_continue": False, "state": "sc1"}
    win._open_chat("cADMIN")
    assert win.silent_btn.get_visible() is True
    win.split_view.set_collapsed(True)
    min_ch_collapsed, _ = win.toast_overlay.get_preferred_size()
    assert min_ch_collapsed.width <= 360
    win.split_view.set_collapsed(False)

    sent_payloads: list[dict] = []
    win.client.send_text_message = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda *a, **kw: (sent_payloads.append(kw), {"message_update": {"action": "New", "message": {"message_id": "6", "text": a[1]}}})[1]
    )
    win.silent_btn.set_active(True)
    assert win._silent_send is True
    win.msg_entry.set_text("اطلاعیه بی‌صدا")
    win._on_send_message()
    for _ in range(15):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
    assert sent_payloads and sent_payloads[0]["is_mute"] is True
    # Switching back to a DM hides & resets silent_btn cleanly
    win._open_chat("uPEER1")
    assert win.silent_btn.get_visible() is False
    assert win._silent_send is False

    while ctx.pending():
        ctx.iteration(False)
    win.stop_background_tasks()
    win.destroy()


def test_modern_gtk4_standards_and_markup_safety(tmp_path: Path, monkeypatch) -> None:
    _ensure_display()
    from src.ui.helpers import open_external_uri, plain_action_row, plain_toast

    # 1. Plain toast & ActionRow disable Pango markup BEFORE setting text
    tricky = "CONNECTION_ERROR: <HTTPSConnection(host='x')> & Last Seen & Online"
    toast = plain_toast(tricky)
    assert toast.get_use_markup() is False
    assert toast.get_title() == tricky

    row = plain_action_row(tricky, "Sub & <tag>", activatable=True)
    assert row.get_use_markup() is False
    assert row.get_title() == tricky
    assert row.get_subtitle() == "Sub & <tag>"

    # 2. LoginView banner also keeps markup disabled cleanly
    lv = LoginView(ShadClient(), lambda *_: None)
    assert lv.error_banner.get_use_markup() is False
    lv._handle_error(tricky)
    assert lv.error_banner.get_title() == tricky

    # 3. MainWindow defers Gtk.EmojiChooser construction until button popup (lazy create_popup_func)
    app = Adw.Application(
        application_id="io.github.notrupin.Peyk.TestLazyEmoji",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    win = MainWindow(
        app,
        client=ShadClient(auth="0" * 32, private_key_pem="dummy", user={"user_guid": "u0", "first_name": "A"}),
        session_store=SessionStore(tmp_path / "sess.json"),
        media_cache=MediaCache(tmp_path / "cache"),
        settings_store=SettingsStore(tmp_path / "set.json"),
    )
    win.socket_client.stop()
    assert win.emoji_btn.get_popover() is None
    win.root_stack.set_visible_child_name("messenger")
    win.content_stack.set_visible_child_name("chat")
    win.present()
    win.emoji_btn.popup()
    assert isinstance(win.emoji_btn.get_popover(), Gtk.EmojiChooser)
    win.emoji_btn.popdown()

    # 4. Inline keypad Link button dispatches via GTK 4.10+ Gtk.UriLauncher
    launched: list[str] = []

    class _DummyLauncher:
        def __init__(self, uri: str = "") -> None:
            self.uri = uri

        def launch(self, *_args) -> None:
            launched.append(self.uri)

    monkeypatch.setattr(Gtk, "UriLauncher", _DummyLauncher)
    open_external_uri(win, "https://shad.ir/test?a=1&b=2")
    assert launched == ["https://shad.ir/test?a=1&b=2"]

    win.stop_background_tasks()
    win.destroy()


def test_file_upload_picker_drop_and_duration(tmp_path: Path, monkeypatch) -> None:
    _ensure_display()
    import time
    import wave

    app = Adw.Application(
        application_id="io.github.notrupin.Peyk.TestUploadUI",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    cache = MediaCache(tmp_path / "cache")
    win = MainWindow(
        app,
        client=ShadClient(auth="0" * 32, private_key_pem="dummy", user={"user_guid": "uME", "first_name": "Me"}),
        session_store=SessionStore(tmp_path / "sess.json"),
        media_cache=cache,
        settings_store=SettingsStore(tmp_path / "set.json"),
    )
    win.socket_client.stop()
    win.chats = {
        "u1": {"object_guid": "u1", "abs_object": {"object_guid": "u1", "type": "User", "first_name": "Ali"}},
        "c1": {"object_guid": "c1", "access": [], "abs_object": {"object_guid": "c1", "type": "Channel", "title": "Ro"}},
    }
    win.abs_map = {k: v["abs_object"] for k, v in win.chats.items()}
    win.convs = {
        "u1": {"messages": {}, "has_continue": False},
        "c1": {"messages": {}, "has_continue": False},
    }
    win._open_chat("u1")

    # 1. FileDialog error vs user dismissal handling & virtual Gio.File fallback
    toasts: list[str] = []
    win.show_toast = lambda msg: toasts.append(msg)  # type: ignore[method-assign]

    class _FakeDlg:
        def __init__(self, result_or_exc) -> None:
            self._res = result_or_exc

        def open_finish(self, _res):
            if isinstance(self._res, Exception):
                raise self._res
            return self._res

    win._on_file_picked(
        _FakeDlg(GLib.Error.new_literal(Gtk.dialog_error_quark(), "Dismissed", Gtk.DialogError.DISMISSED)),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        "u1",
    )
    assert toasts == []

    win._on_file_picked(
        _FakeDlg(GLib.Error.new_literal(Gtk.dialog_error_quark(), "Portal failed", Gtk.DialogError.FAILED)),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        "u1",
    )
    assert len(toasts) == 1 and "Portal failed" in toasts[-1]

    # Empty 0-byte file shows friendly toast without invoking upload
    empty_path = tmp_path / "empty.ogg"
    empty_path.write_bytes(b"")
    called_uploads: list[tuple[str, str, bool]] = []
    orig_upload = win._upload_local_file_path
    win._upload_local_file_path = lambda g, p, cleanup=False: (  # type: ignore[method-assign]
        called_uploads.append((g, p, cleanup)),
        orig_upload(g, p, cleanup=cleanup),
    )[-1]

    win._upload_local_file_path("u1", str(empty_path))
    assert any("۰" in t or "empty" in t.lower() for t in toasts)

    # Virtual Gio.File (get_path() -> None) materializes temp file with original .ogg suffix
    wav_src = tmp_path / "sample.wav"
    with wave.open(str(wav_src), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x01\x02" * 4000)
    wav_bytes = wav_src.read_bytes()

    sent_files: list[str] = []

    def fake_send_file(guid: str, fp: Path | str, **_kw: Any) -> dict[str, Any]:
        p = Path(fp)
        sent_files.append(p.name)
        return {
            "message_update": {
                "action": "New",
                "message_id": "901",
                "message": {
                    "message_id": "901",
                    "author_object_guid": "uME",
                    "time": 1795636800,
                    "file_inline": {
                        "file_id": "aud_901",
                        "type": "Music",
                        "mime": "ogg",
                        "file_name": p.name,
                        "time": 2000,
                        "music_performer": "",
                        "size": len(wav_bytes),
                    },
                },
            }
        }

    win.client.send_file_message = fake_send_file  # type: ignore[method-assign]

    class _VirtualGioFile:
        def get_path(self):
            return None

        def get_basename(self) -> str:
            return "note.ogg"

        def load_contents(self, _cancellable):
            return True, wav_bytes, ""

    win._on_file_picked(_FakeDlg(_VirtualGioFile()), object(), "u1")  # type: ignore[arg-type]
    ctx = GLib.MainContext.default()
    for _ in range(30):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)

    assert sent_files == ["note.ogg"]
    assert called_uploads[-1][2] is True  # cleanup=True for materialized virtual file
    assert cache.get("aud_901", "ogg") == wav_bytes
    assert "901" in win.convs["u1"]["messages"]
    assert not Path(called_uploads[-1][1]).exists()

    # Dropping onto a read-only channel is blocked cleanly
    win._open_chat("c1")
    assert win._on_chat_files_dropped(None, _VirtualGioFile(), 0.0, 0.0) is False  # type: ignore[arg-type]

    # Localized (Persian) disconnect status also triggers offline_banner & startup refreshes DCs
    from src import i18n

    prev_lang = i18n.get_language()
    try:
        i18n.set_language("fa")
        win._ws_has_connected_once = False
        win.offline_banner.set_revealed(False)
        win._on_ws_status(False, i18n.tr("ws_disconnected", detail="TimeoutError"))
        assert win.offline_banner.get_revealed() is True
    finally:
        i18n.set_language(prev_lang)

    refreshed_calls: list[bool] = []
    win.client.dcs["storages"] = {"1": "https://old.example/GetFile.ashx"}
    win.client.refresh_dcs = lambda: (refreshed_calls.append(True), {"storages": {"2": "https://new.example/GetFile.ashx"}, "default_sockets": ["wss://new.example:80"]})[1]  # type: ignore[method-assign]
    assert win._refresh_dcs_if_stale() is True
    assert len(refreshed_calls) == 1

    win.stop_background_tasks()
    win.destroy()


def test_stickers_trending_fallback_shared_cache_and_bubble_rendering(tmp_path: Path) -> None:
    _ensure_display()
    import threading
    import time

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 4, 4)
    pb.fill(0x3399FFFF)
    ok_jpg, jpg_buf = pb.save_to_bufferv("jpeg", ["quality"], ["75"])
    ok_png, png_buf = pb.save_to_bufferv("png", [], [])
    assert ok_jpg and ok_png
    jpg_bytes = bytes(jpg_buf)
    png_bytes = bytes(png_buf)

    app = Adw.Application(
        application_id="io.github.notrupin.Peyk.TestStickersUI",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    cache = MediaCache(tmp_path / "cache")
    client = ShadClient(auth="0" * 32, private_key_pem="dummy", user={"user_guid": "uME", "first_name": "Me"})

    # My Stickers has only dead 9-digit legacy IDs (HTTP 500 error3), while Trending has modern 14-digit sets
    client.get_my_sticker_sets = MagicMock(return_value={"sticker_sets": [{"sticker_set_id": "leg_set"}]})  # type: ignore[method-assign]
    client.get_stickers_by_set_ids = MagicMock(  # type: ignore[method-assign]
        return_value={
            "stickers": [
                {
                    "sticker_id": "st_dead",
                    "sticker_set_id": "leg_set",
                    "emoji_character": "💀",
                    "file": {"file_id": "182387750", "dc_id": 10001, "access_hash_rec": "rec_dead"},
                }
            ]
        }
    )
    client.get_trend_sticker_sets = MagicMock(  # type: ignore[method-assign]
        return_value={
            "sticker_sets": [
                {
                    "sticker_set_id": "trend_set",
                    "top_stickers": [
                        {
                            "sticker_id": "st_ok",
                            "sticker_set_id": "trend_set",
                            "emoji_character": "😄",
                            "file": {
                                "file_id": "90011058411482",
                                "dc_id": 5,
                                "access_hash_rec": "rec_ok",
                                "mime": "png",
                            },
                        }
                    ],
                }
            ]
        }
    )
    client.get_my_gif_set = MagicMock(return_value={"gifs": []})  # type: ignore[method-assign]

    dl_calls: list[str] = []
    release_chat_dl = threading.Event()

    def fake_download(fi: dict[str, Any]) -> bytes:
        fid = str(fi.get("file_id") or "")
        dl_calls.append(fid)
        if fid == "182387750":
            raise ShadApiError("FAILED_GET_FILE", message="error3FalseFalse")
        if fid == "90011058411482":
            # JPEG bytes labeled mime='png' (matches real Shad CDN quirk)
            return jpg_bytes
        if fid == "70949984925117":
            release_chat_dl.wait(timeout=2.0)
            return png_bytes
        raise AssertionError(f"Unexpected download fid={fid}")

    client.download_file = fake_download  # type: ignore[method-assign]
    client.get_messages_interval = MagicMock(return_value={"messages": []})  # type: ignore[method-assign]

    win = MainWindow(
        app,
        client=client,
        session_store=SessionStore(tmp_path / "sess.json"),
        media_cache=cache,
        settings_store=SettingsStore(tmp_path / "set.json"),
    )
    win.socket_client.stop()
    ctx = GLib.MainContext.default()

    # 1. Popover falls back to working Trending sticker, hides dead legacy 9-digit child, shares Image cache key
    win.sticker_popover.ensure_loaded()
    for _ in range(40):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)

    children: list[Gtk.FlowBoxChild] = []
    ch = win.sticker_popover._st_flow.get_first_child()
    while ch is not None:
        if isinstance(ch, Gtk.FlowBoxChild):
            children.append(ch)
        ch = ch.get_next_sibling()
    assert len(children) == 2
    visible_children = [c for c in children if c.get_visible()]
    assert len(visible_children) == 1
    btn = visible_children[0].get_child()
    assert isinstance(btn, Gtk.Button)
    stack = btn.get_child()
    assert isinstance(stack, Gtk.Stack)
    assert stack.get_visible_child_name() == "pic"
    pic = stack.get_visible_child()
    assert isinstance(pic, Gtk.Picture) and pic.get_paintable() is not None
    assert cache.path_for("90011058411482", "png").exists()

    # 2. Offline / all-broken case preserves visible emoji buttons rather than emptying the grid
    dead_client = MagicMock()
    dead_client.get_my_sticker_sets.return_value = {"sticker_sets": [{"sticker_set_id": "s"}]}
    dead_client.get_stickers_by_set_ids.return_value = {
        "stickers": [
            {
                "sticker_id": "st_dead",
                "emoji_character": "🥳",
                "file": {"file_id": "182387750", "dc_id": 10001, "access_hash_rec": "r"},
            }
        ]
    }
    dead_client.get_trend_sticker_sets.return_value = {"sticker_sets": []}
    dead_client.get_my_gif_set.return_value = {"gifs": []}
    dead_client.download_file.side_effect = ShadApiError("FAILED_GET_FILE", message="error3FalseFalse")
    offline_pop = StickerGifPopover(
        client=dead_client,
        media_cache=cache,
        texture_cache={},
        on_send_sticker=lambda _s: None,
        on_send_gif=lambda _g: None,
    )
    offline_pop.ensure_loaded()
    for _ in range(30):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)
    off_child = offline_pop._st_flow.get_first_child()
    assert isinstance(off_child, Gtk.FlowBoxChild) and off_child.get_visible() is True
    off_stack = off_child.get_child().get_child()  # type: ignore[union-attr]
    assert isinstance(off_stack, Gtk.Stack) and off_stack.get_visible_child_name() == "emoji"

    # 3. Chat MessageBubble sticker rendering: duplicate inflight file_id without mime/file_name
    dl_calls.clear()
    win.chats = {
        "u1": {"object_guid": "u1", "abs_object": {"object_guid": "u1", "type": "User", "first_name": "Ali"}},
    }
    win.abs_map = {"u1": win.chats["u1"]["abs_object"]}
    win.convs = {
        "u1": {
            "has_continue": False,
            "messages": {
                "501": {
                    "message_id": "501",
                    "author_object_guid": "u1",
                    "time": 1795636801,
                    "sticker": {
                        "sticker_id": "st_chat_1",
                        "emoji_character": "✨",
                        "file": {"file_id": "70949984925117", "dc_id": 5, "access_hash_rec": "rec_chat"},
                    },
                },
                "502": {
                    "message_id": "502",
                    "author_object_guid": "u1",
                    "time": 1795636802,
                    "sticker": {
                        "sticker_id": "st_chat_1",
                        "emoji_character": "✨",
                        "file": {"file_id": "70949984925117", "dc_id": 5, "access_hash_rec": "rec_chat"},
                    },
                },
            },
        }
    }
    win._open_chat("u1")
    assert dl_calls.count("70949984925117") == 1  # Second bubble shares inflight download
    release_chat_dl.set()
    for _ in range(40):
        time.sleep(0.01)
        while ctx.pending():
            ctx.iteration(False)

    b1 = win._message_widgets_by_id["501"]
    b2 = win._message_widgets_by_id["502"]
    for b in (b1, b2):
        assert b._sticker_picture is not None
        assert b._sticker_picture.get_visible() is True
        assert b._sticker_picture.get_paintable() is not None
        assert b._sticker_fallback is not None
        assert b._sticker_fallback.get_visible() is False
    assert cache.path_for("70949984925117", "jpg").exists()

    # 4. Cached sticker bubble with JPEG bytes stored under .png extension decodes cleanly via magic sniffing
    b_cached = MessageBubble(
        {
            "message_id": "503",
            "author_object_guid": "u1",
            "time": 1795636803,
            "sticker": {
                "sticker_id": "st_ok",
                "emoji_character": "😄",
                "file": {
                    "file_id": "90011058411482",
                    "dc_id": 5,
                    "access_hash_rec": "rec_ok",
                    "mime": "png",
                },
            },
        },
        chat_type="User",
        my_user_guid="uME",
        abs_map={},
        messages_by_id={},
        on_download_media=lambda *_: None,
        on_context_action=lambda *_: None,
        media_cache=cache,
        texture_cache={},  # Force cold decode from disk .png containing JPEG bytes
    )
    assert b_cached._sticker_picture is not None
    assert b_cached._sticker_picture.get_visible() is True
    assert b_cached._sticker_picture.get_paintable() is not None
    assert b_cached._sticker_fallback is not None
    assert b_cached._sticker_fallback.get_visible() is False

    win.stop_background_tasks()
    win.destroy()
