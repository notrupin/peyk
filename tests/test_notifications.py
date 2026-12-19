"""Unit tests for desktop notifications (NotificationManager, suppression, truncation, bursts)."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio

from src import i18n
from src.notifications import (
    MAX_BODY_CHARS,
    NotificationManager,
    format_notification_body,
    render_circular_notification_icon,
)


def test_format_notification_body_variants_and_truncation() -> None:
    prev = i18n.get_language()
    try:
        i18n.set_language("en")
        assert (
            format_notification_body(
                {"text": "  Hello\n  world  "},
                chat_type="User",
                sender_name="Sara",
            )
            == "Hello world"
        )
        assert (
            format_notification_body(
                {"text": "Homework uploaded"},
                chat_type="Group",
                sender_name="Teacher",
            )
            == "Teacher: Homework uploaded"
        )
        assert (
            format_notification_body(
                {"file_inline": {"type": "Image"}, "text": "Look"},
                chat_type="User",
                sender_name="Sara",
            )
            == "Sent a photo: Look"
        )
        assert (
            format_notification_body(
                {"text": "Secret text"},
                chat_type="User",
                sender_name="Sara",
                show_preview=False,
            )
            == "New message received."
        )

        very_long = "x" * (MAX_BODY_CHARS + 50)
        trunc = format_notification_body(
            {"text": very_long},
            chat_type="User",
            sender_name="Sara",
        )
        assert len(trunc) == MAX_BODY_CHARS + 1
        assert trunc.endswith("…")

        i18n.set_language("fa")
        assert (
            format_notification_body(
                {"file_inline": {"type": "Voice"}},
                chat_type="Group",
                sender_name="استاد",
            )
            == "استاد: یک پیام صوتی ارسال کرد"
        )
    finally:
        i18n.set_language(prev)


def test_notification_suppression_watermarks_and_withdraw() -> None:
    sent: list[tuple[str, Gio.Notification]] = []
    withdrawn: list[str] = []

    mgr = NotificationManager(
        app=None,
        squash_ms=0,
        sender_fn=lambda nid, n: sent.append((nid, n)),
        withdraw_fn=lambda nid: withdrawn.append(nid),
    )

    mgr.record_initial_watermarks({"g1": {"object_guid": "g1", "last_message_id": "100"}})

    # Historical message <= watermark -> suppressed
    assert (
        mgr.should_notify(
            "g1",
            {"message_id": "100", "author_object_guid": "u2", "text": "old"},
            chat={"object_guid": "g1", "is_mute": False},
            my_user_guid="uME",
            active_chat_guid=None,
            window_active=False,
            enabled=True,
        )
        is False
    )

    # Own outgoing message -> suppressed
    assert (
        mgr.should_notify(
            "g1",
            {"message_id": "101", "author_object_guid": "uME", "text": "mine"},
            chat={"object_guid": "g1", "is_mute": False},
            my_user_guid="uME",
            active_chat_guid=None,
            window_active=False,
            enabled=True,
        )
        is False
    )

    # Muted chat -> suppressed
    assert (
        mgr.should_notify(
            "g1",
            {"message_id": "102", "author_object_guid": "u2", "text": "hi"},
            chat={"object_guid": "g1", "is_mute": True},
            my_user_guid="uME",
            active_chat_guid=None,
            window_active=False,
            enabled=True,
        )
        is False
    )

    # Focused window showing the same chat -> suppressed
    assert (
        mgr.should_notify(
            "g1",
            {"message_id": "103", "author_object_guid": "u2", "text": "hi"},
            chat={"object_guid": "g1", "is_mute": False},
            my_user_guid="uME",
            active_chat_guid="g1",
            window_active=True,
            enabled=True,
        )
        is False
    )

    # Active window showing a DIFFERENT chat (or unfocused window) -> ALLOWED
    incoming = {"message_id": "104", "author_object_guid": "u2", "text": "New assignment"}
    assert (
        mgr.should_notify(
            "g1",
            incoming,
            chat={"object_guid": "g1", "is_mute": False},
            my_user_guid="uME",
            active_chat_guid="uOTHER",
            window_active=True,
            enabled=True,
        )
        is True
    )

    mgr.notify_message(
        "g1",
        incoming,
        chat_title="Math Class",
        chat_type="Group",
        sender_name="Ali",
        unread_count=1,
    )
    assert len(sent) == 1
    nid, notif = sent[0]
    assert nid == "peyk-chat-g1"
    assert isinstance(notif, Gio.Notification)

    # Duplicate mid 104 now blocked by watermark
    assert (
        mgr.should_notify(
            "g1",
            incoming,
            chat={"object_guid": "g1", "is_mute": False},
            my_user_guid="uME",
            active_chat_guid=None,
            window_active=False,
            enabled=True,
        )
        is False
    )

    mgr.withdraw_for_chat("g1")
    assert "peyk-chat-g1" in withdrawn


def test_notification_icon_safe_none() -> None:
    assert render_circular_notification_icon(None) is None


def test_fdn_fallback_when_no_desktop_entry(monkeypatch) -> None:
    from unittest.mock import MagicMock
    from gi.repository import GLib

    fake_app = MagicMock()
    fake_app.get_application_id.return_value = "io.github.notrupin.Peyk"

    fake_bus = MagicMock()
    fake_bus.call_sync.return_value = GLib.Variant("(u)", (42,))

    mgr = NotificationManager(app=fake_app, squash_ms=0)
    monkeypatch.setattr(mgr, "_has_desktop_entry", lambda _aid: False)
    monkeypatch.setattr(mgr, "_ensure_fdn_bus", lambda: fake_bus)
    mgr._fdn_bus = fake_bus

    mgr.notify_message(
        "g9",
        {"message_id": "10", "author_object_guid": "u2", "text": "Hello GNOME"},
        chat_title="Test Chat",
        chat_type="User",
        sender_name="Sara",
        unread_count=1,
    )
    assert fake_bus.call_sync.called
    assert mgr._fdn_ids_by_guid["g9"] == 42

    # Simulated DBus ActionInvoked signal routes "mark-read" and "default" back to app GActions
    mgr._on_fdn_action_invoked(fake_bus, None, "/org/freedesktop/Notifications", "", "ActionInvoked", GLib.Variant("(us)", (42, "mark-read")))
    fake_app.activate_action.assert_called_with("mark-chat-read", GLib.Variant.new_string("g9"))
    mgr._on_fdn_action_invoked(fake_bus, None, "/org/freedesktop/Notifications", "", "ActionInvoked", GLib.Variant("(us)", (42, "default")))
    fake_app.activate_action.assert_called_with("open-chat", GLib.Variant.new_string("g9"))

    mgr.withdraw_for_chat("g9")
    assert "g9" not in mgr._fdn_ids_by_guid
    assert fake_bus.call.called
