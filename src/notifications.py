"""Desktop notification manager using Gio.Notification (modeled on Fractal & Chatty)."""

from __future__ import annotations

from dataclasses import dataclass
import re
import sys
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, Gio, GLib, Graphene, Gsk, Gtk

try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
except Exception:
    GioUnix = None  # type: ignore[assignment]

from . import i18n
from .jalali import format_digits
from .models import format_event_text
from .resources import get_logo_file_path
from .storage import get_cache_dir

# Aligned with GNOME Shell / Fractal message notification truncation & batching
MAX_BODY_CHARS = 600
SQUASH_DELAY_MS = 300
NOTIFICATION_ICON_SIZE = 48


def _truncate_body(text: str, limit: int = MAX_BODY_CHARS) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + "…"


def format_notification_body(
    msg: dict[str, Any],
    *,
    chat_type: str,
    sender_name: str,
    abs_map: dict[str, dict[str, Any]] | None = None,
    show_preview: bool = True,
) -> str:
    """Build a concise, localized notification body matching Fractal & Chatty conventions."""
    if not show_preview:
        return i18n.tr("notif_hidden_preview")

    if msg.get("event_data"):
        return _truncate_body(format_event_text(msg.get("event_data"), abs_map or {}))

    text = (msg.get("text") or "").strip()
    fi = msg.get("file_inline")
    if isinstance(fi, dict):
        ftype = str(fi.get("type") or "File")
        media_text = {
            "Image": i18n.tr("notif_sent_image"),
            "Gif": i18n.tr("notif_sent_gif"),
            "Video": i18n.tr("notif_sent_video"),
            "Voice": i18n.tr("notif_sent_voice"),
            "Music": i18n.tr("notif_sent_music"),
            "File": i18n.tr(
                "notif_sent_file",
                name=fi.get("file_name") or i18n.tr("preview_file_default"),
            ),
        }.get(
            ftype,
            i18n.tr(
                "notif_sent_file",
                name=fi.get("file_name") or i18n.tr("preview_file_default"),
            ),
        )
        raw_body = f"{media_text}: {text}" if text else media_text
    elif isinstance(msg.get("sticker"), dict):
        emoji = msg["sticker"].get("emoji_character") or ""
        raw_body = i18n.tr("notif_sent_sticker", emoji=emoji).strip()
    elif isinstance(msg.get("poll"), dict):
        raw_body = i18n.tr("notif_sent_poll", q=msg["poll"].get("question") or "").strip()
    elif isinstance(msg.get("live_data"), dict):
        raw_body = i18n.tr("notif_sent_live")
    elif isinstance(msg.get("location"), dict):
        raw_body = i18n.tr("notif_sent_location")
    elif isinstance(msg.get("contact_message"), dict):
        raw_body = i18n.tr("notif_sent_contact")
    else:
        raw_body = text or i18n.tr("preview_message")

    if chat_type == "Group" and sender_name:
        return _truncate_body(f"{sender_name}: {raw_body}")
    return _truncate_body(raw_body)


def render_circular_notification_icon(
    paintable: Gdk.Paintable | None,
    renderer: Gsk.Renderer | None = None,
    size: int = NOTIFICATION_ICON_SIZE,
) -> Gio.Icon | None:
    """Clip a chat avatar texture into a circular icon for desktop notifications."""
    if paintable is None:
        return None
    if renderer is not None:
        try:
            img_w = float(paintable.get_intrinsic_width() or size)
            img_h = float(paintable.get_intrinsic_height() or size)
            if img_w <= 0 or img_h <= 0:
                img_w = img_h = float(size)
            target = float(size)
            if img_w >= img_h:
                snap_h = target
                snap_w = target * (img_w / img_h)
                off_x = max(0.0, (snap_w - target) / 2.0)
                off_y = 0.0
            else:
                snap_w = target
                snap_h = target * (img_h / img_w)
                off_x = 0.0
                off_y = max(0.0, (snap_h - target) / 2.0)

            snapshot = Gtk.Snapshot.new()
            bounds = Gsk.RoundedRect()
            rect = Graphene.Rect()
            rect.init(off_x, off_y, target, target)
            bounds.init_from_rect(rect, target / 2.0)
            snapshot.push_rounded_clip(bounds)
            paintable.snapshot(snapshot, snap_w, snap_h)
            snapshot.pop()
            node = snapshot.to_node()
            if node is not None:
                return renderer.render_texture(node, rect)
        except Exception:
            pass
    if isinstance(paintable, Gio.Icon):
        return paintable
    return None


@dataclass
class _PendingAlert:
    guid: str
    title: str
    body: str
    icon: Gio.Icon | None
    burst_count: int = 1


class NotificationManager:
    """Manages per-chat debounced Gio.Notifications, suppression, and withdrawal."""

    def __init__(
        self,
        app: Gio.Application | None,
        *,
        squash_ms: int = SQUASH_DELAY_MS,
        sender_fn: Callable[[str, Gio.Notification], None] | None = None,
        withdraw_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.app = app
        self.squash_ms = max(0, int(squash_ms))
        self._sender_fn = sender_fn
        self._withdraw_fn = withdraw_fn
        self._pending_timers: dict[str, int] = {}
        self._pending_alerts: dict[str, _PendingAlert] = {}
        self._active_ids: dict[str, set[str]] = {}
        self._notified_mid_watermark: dict[str, int] = {}
        self._fdn_ids_by_guid: dict[str, int] = {}
        self._fdn_guids_by_id: dict[int, str] = {}
        self._fdn_sub_id: int | None = None
        self._fdn_bus: Gio.DBusConnection | None = None

    @staticmethod
    def _parse_mid(mid: Any) -> int | None:
        if mid is None:
            return None
        s = str(mid).strip()
        if s.lstrip("-").isdigit():
            try:
                return int(s)
            except ValueError:
                return None
        return None

    def record_initial_watermarks(self, chats: dict[str, dict[str, Any]]) -> None:
        """Seed high-water marks from initial chat list so startup never spams old alerts."""
        for guid, chat in chats.items():
            mid = self._parse_mid(
                chat.get("last_message_id")
                or (chat.get("last_message") or {}).get("message_id")
            )
            if mid is not None:
                prev = self._notified_mid_watermark.get(guid)
                if prev is None or mid > prev:
                    self._notified_mid_watermark[guid] = mid

    def should_notify(
        self,
        guid: str,
        msg: dict[str, Any],
        *,
        chat: dict[str, Any] | None,
        my_user_guid: str | None,
        active_chat_guid: str | None,
        window_active: bool,
        enabled: bool,
    ) -> bool:
        """Return True iff this incoming message should trigger a desktop notification."""
        if not enabled or not guid or not isinstance(msg, dict):
            return False
        author_guid = str(msg.get("author_object_guid") or "")
        if my_user_guid and author_guid == my_user_guid:
            return False
        if chat and chat.get("is_mute"):
            return False
        # Fractal & Chatty suppression: do not notify for the active, focused chat
        if window_active and active_chat_guid == guid:
            return False

        mid = self._parse_mid(msg.get("message_id"))
        if mid is not None:
            prev = self._notified_mid_watermark.get(guid)
            if prev is not None and mid <= prev:
                return False
        return True

    def notify_message(
        self,
        guid: str,
        msg: dict[str, Any],
        *,
        chat_title: str,
        chat_type: str,
        sender_name: str,
        abs_map: dict[str, dict[str, Any]] | None = None,
        unread_count: int = 1,
        show_preview: bool = True,
        icon: Gio.Icon | None = None,
    ) -> None:
        """Queue/squash a desktop notification for a newly arrived message in `guid`."""
        mid = self._parse_mid(msg.get("message_id"))
        if mid is not None:
            prev = self._notified_mid_watermark.get(guid)
            if prev is None or mid > prev:
                self._notified_mid_watermark[guid] = mid

        body = format_notification_body(
            msg,
            chat_type=chat_type,
            sender_name=sender_name,
            abs_map=abs_map,
            show_preview=show_preview,
        )

        existing = self._pending_alerts.get(guid)
        burst = (existing.burst_count + 1) if existing else 1
        effective_count = max(burst, int(unread_count or 1))
        if effective_count >= 2 and show_preview:
            final_body = i18n.tr(
                "notif_unread_summary",
                n=format_digits(effective_count),
                latest=body,
            )
        elif effective_count >= 2 and not show_preview:
            final_body = i18n.tr("notif_hidden_preview")
        else:
            final_body = body

        self._pending_alerts[guid] = _PendingAlert(
            guid=guid,
            title=chat_title or i18n.tr("app_title"),
            body=final_body,
            icon=icon,
            burst_count=burst,
        )

        old_timer = self._pending_timers.pop(guid, None)
        if old_timer is not None:
            GLib.source_remove(old_timer)

        if self.squash_ms == 0:
            self._dispatch_chat(guid)
        else:
            self._pending_timers[guid] = GLib.timeout_add(
                self.squash_ms,
                self._on_squash_timeout,
                guid,
            )

    def _on_squash_timeout(self, guid: str) -> bool:
        self._pending_timers.pop(guid, None)
        self._dispatch_chat(guid)
        return False

    @staticmethod
    def notification_id_for_chat(guid: str) -> str:
        return f"peyk-chat-{guid}"

    @staticmethod
    def _has_desktop_entry(app_id: str | None) -> bool:
        if not app_id:
            return False
        try:
            cls = getattr(GioUnix, "DesktopAppInfo", None) if GioUnix is not None else None
            if cls is None:
                cls = getattr(Gio, "DesktopAppInfo", None)
            if cls is None:
                return False
            return cls.new(f"{app_id}.desktop") is not None
        except Exception:
            return False

    def _ensure_fdn_bus(self) -> Gio.DBusConnection | None:
        if self._fdn_bus is not None:
            return self._fdn_bus
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            self._fdn_bus = bus
            self._fdn_sub_id = bus.signal_subscribe(
                "org.freedesktop.Notifications",
                "org.freedesktop.Notifications",
                "ActionInvoked",
                "/org/freedesktop/Notifications",
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_fdn_action_invoked,
            )
            return bus
        except Exception:
            return None

    def _on_fdn_action_invoked(
        self,
        _conn: Gio.DBusConnection,
        _sender: str | None,
        _path: str,
        _iface: str,
        _signal: str,
        params: GLib.Variant,
    ) -> None:
        nid, action_key = params.unpack()
        guid = self._fdn_guids_by_id.get(int(nid))
        if not guid or self.app is None:
            return
        if action_key == "mark-read":
            self.app.activate_action("mark-chat-read", GLib.Variant.new_string(guid))
        else:
            self.app.activate_action("open-chat", GLib.Variant.new_string(guid))

    @staticmethod
    def _save_fdn_icon(icon: Gio.Icon | None, guid: str = "") -> str:
        if isinstance(icon, Gdk.Texture):
            try:
                icon_dir = get_cache_dir() / "notif-icons"
                icon_dir.mkdir(parents=True, exist_ok=True)
                key = re.sub(r"[^a-zA-Z0-9._-]", "_", guid) if guid else f"{id(icon) & 0xFFFFFFFF:x}"
                target = icon_dir / f"notif-{key}.png"
                tmp = icon_dir / f".notif-{key}.png.tmp"
                icon.save_to_png(str(tmp))
                tmp.replace(target)
                return str(target)
            except Exception:
                pass
        return get_logo_file_path()

    def _send_fdn(self, guid: str, alert: _PendingAlert) -> bool:
        """Fallback to org.freedesktop.Notifications when running unpacked without a .desktop file."""
        bus = self._ensure_fdn_bus()
        if bus is None:
            return False
        replaces_id = self._fdn_ids_by_guid.get(guid, 0)
        icon_path = self._save_fdn_icon(alert.icon, guid=guid)
        hints: dict[str, GLib.Variant] = {
            "category": GLib.Variant("s", "im.received"),
            "urgency": GLib.Variant("y", 1),
        }
        if self.app is not None and self.app.get_application_id():
            hints["desktop-entry"] = GLib.Variant("s", str(self.app.get_application_id()))
        if icon_path and icon_path.endswith(".png"):
            hints["image-path"] = GLib.Variant("s", icon_path)
        actions = [
            "default",
            i18n.tr("app_title"),
            "mark-read",
            i18n.tr("notif_mark_read"),
        ]
        try:
            res = bus.call_sync(
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications",
                "Notify",
                GLib.Variant(
                    "(susssasa{sv}i)",
                    (
                        i18n.tr("app_title"),
                        int(replaces_id),
                        icon_path,
                        alert.title,
                        alert.body,
                        actions,
                        hints,
                        -1,
                    ),
                ),
                GLib.VariantType("(u)"),
                Gio.DBusCallFlags.NONE,
                1500,
                None,
            )
            fdn_id = int(res.unpack()[0])
            if fdn_id > 0:
                self._fdn_ids_by_guid[guid] = fdn_id
                self._fdn_guids_by_id[fdn_id] = guid
            return True
        except Exception:
            return False

    def _close_fdn(self, guid: str) -> None:
        fdn_id = self._fdn_ids_by_guid.pop(guid, None)
        if not fdn_id:
            return
        self._fdn_guids_by_id.pop(fdn_id, None)
        bus = self._fdn_bus
        if bus is None:
            return
        try:
            bus.call(
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications",
                "CloseNotification",
                GLib.Variant("(u)", (int(fdn_id),)),
                None,
                Gio.DBusCallFlags.NONE,
                -1,
                None,
                None,
            )
        except Exception:
            pass

    def _dispatch_chat(self, guid: str) -> None:
        alert = self._pending_alerts.pop(guid, None)
        if alert is None:
            return

        nid = self.notification_id_for_chat(guid)
        self._active_ids.setdefault(guid, set()).add(nid)

        if self._sender_fn is not None:
            notif = self._build_gio_notification(guid, alert)
            self._sender_fn(nid, notif)
            return

        if self.app is not None:
            app_id = self.app.get_application_id()
            # On Linux (GNOME Shell), Gio.Notification is silently dropped unless a .desktop entry exists.
            if sys.platform.startswith("linux") and not self._has_desktop_entry(app_id):
                if self._send_fdn(guid, alert):
                    return
            notif = self._build_gio_notification(guid, alert)
            self.app.send_notification(nid, notif)

    @staticmethod
    def _build_gio_notification(guid: str, alert: _PendingAlert) -> Gio.Notification:
        notif = Gio.Notification.new(alert.title)
        notif.set_body(alert.body)
        if hasattr(notif, "set_category"):
            notif.set_category("im.received")
        notif.set_priority(Gio.NotificationPriority.HIGH)
        notif.set_default_action_and_target(
            "app.open-chat",
            GLib.Variant.new_string(guid),
        )
        notif.add_button_with_target(
            i18n.tr("notif_mark_read"),
            "app.mark-chat-read",
            GLib.Variant.new_string(guid),
        )
        if alert.icon is not None:
            notif.set_icon(alert.icon)
        return notif

    def withdraw_for_chat(self, guid: str) -> None:
        """Cancel any pending notification burst and withdraw active alerts for `guid`."""
        timer_id = self._pending_timers.pop(guid, None)
        if timer_id is not None:
            GLib.source_remove(timer_id)
        self._pending_alerts.pop(guid, None)

        self._close_fdn(guid)

        ids = self._active_ids.pop(guid, set())
        default_nid = self.notification_id_for_chat(guid)
        ids.add(default_nid)
        for nid in ids:
            if self._withdraw_fn is not None:
                self._withdraw_fn(nid)
            elif self.app is not None:
                self.app.withdraw_notification(nid)

    def withdraw_all(self, *, clear_watermarks: bool = False) -> None:
        """Cancel all pending timers and withdraw every shown notification."""
        for timer_id in list(self._pending_timers.values()):
            GLib.source_remove(timer_id)
        self._pending_timers.clear()
        self._pending_alerts.clear()
        for guid in list(self._active_ids.keys()):
            self.withdraw_for_chat(guid)
        if clear_watermarks:
            self._notified_mid_watermark.clear()
