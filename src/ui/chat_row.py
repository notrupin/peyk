"""Sidebar chat list item widget with right-click context menu."""

from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .. import i18n
from ..jalali import format_chat_time, format_digits
from ..models import (
    extract_message_preview,
    get_object_display_name,
    infer_object_type,
)


class ChatRow(Gtk.ListBoxRow):
    """Compact conversation row with avatar, title, last-message preview, and unread badge."""

    def __init__(
        self,
        object_guid: str,
        on_context_action: Callable[[dict[str, Any], str], None] | None = None,
    ) -> None:
        super().__init__()
        self.object_guid = object_guid
        self.chat_data: dict[str, Any] = {}
        self.avatar_file_id: str = ""
        self._on_context_action = on_context_action
        self._obj_type = "User"
        self.add_css_class("chat-row")

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.set_margin_top(5)
        outer.set_margin_bottom(5)
        outer.set_margin_start(6)
        outer.set_margin_end(6)

        self.avatar = Adw.Avatar(size=42, show_initials=True)
        outer.append(self.avatar)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        text_col.set_hexpand(True)
        text_col.set_valign(Gtk.Align.CENTER)

        top_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.type_icon = Gtk.Image()
        self.type_icon.set_pixel_size(14)
        self.type_icon.add_css_class("dim-label")
        top_line.append(self.type_icon)

        self.title_label = Gtk.Label(xalign=0.0)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_single_line_mode(True)
        self.title_label.set_hexpand(True)
        self.title_label.add_css_class("chat-title")
        top_line.append(self.title_label)

        self.verified_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self.verified_icon.set_pixel_size(13)
        self.verified_icon.add_css_class("accent")
        self.verified_icon.set_visible(False)
        top_line.append(self.verified_icon)

        self.mute_icon = Gtk.Image.new_from_icon_name("audio-volume-muted-symbolic")
        self.mute_icon.set_pixel_size(13)
        self.mute_icon.add_css_class("dim-label")
        self.mute_icon.set_visible(False)
        top_line.append(self.mute_icon)

        self.pin_icon = Gtk.Image.new_from_icon_name("view-pin-symbolic")
        self.pin_icon.set_pixel_size(13)
        self.pin_icon.add_css_class("dim-label")
        self.pin_icon.set_visible(False)
        top_line.append(self.pin_icon)

        self.time_label = Gtk.Label()
        self.time_label.add_css_class("chat-time")
        top_line.append(self.time_label)

        text_col.append(top_line)

        bottom_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.preview_label = Gtk.Label(xalign=0.0)
        self.preview_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.preview_label.set_single_line_mode(True)
        self.preview_label.set_hexpand(True)
        self.preview_label.add_css_class("chat-preview")
        bottom_line.append(self.preview_label)

        self.unread_label = Gtk.Label()
        self.unread_label.add_css_class("unread-badge")
        self.unread_label.set_visible(False)
        bottom_line.append(self.unread_label)

        text_col.append(bottom_line)
        outer.append(text_col)
        self.set_child(outer)

        if self._on_context_action is not None:
            gesture = Gtk.GestureClick(button=3)
            gesture.connect("pressed", self._on_right_click)
            self.add_controller(gesture)

    def _on_right_click(self, _gesture: Gtk.GestureClick, _n_press: int, x: float, y: float) -> None:
        popover = self.build_context_popover(x, y)
        if popover is not None and self.get_root() is not None:
            popover.popup()

    def build_context_popover(self, x: float = 0.0, y: float = 0.0) -> Gtk.Popover | None:
        """Build the right-click context menu popover for this chat row."""
        if not self._on_context_action or not self.chat_data:
            return None
        popover = Gtk.Popover()
        popover.set_has_arrow(False)
        popover.set_parent(self)
        popover.connect(
            "closed",
            lambda p: GLib.idle_add(
                lambda pop=p: (pop.unparent(), False)[1] if pop.get_parent() is not None else False
            ),
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        box.set_margin_start(4)
        box.set_margin_end(4)

        def add_item(label: str, icon_name: str, action: str, destructive: bool = False) -> None:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("ctx-menu-btn")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            img = Gtk.Image.new_from_icon_name(icon_name)
            lbl = Gtk.Label(label=label, xalign=0.0)
            if destructive:
                img.add_css_class("destructive-label")
                lbl.add_css_class("destructive-label")
            row.append(img)
            row.append(lbl)
            btn.set_child(row)
            btn.connect("clicked", lambda *_: (popover.popdown(), self._on_context_action(self.chat_data, action)))
            box.append(btn)

        is_pinned = bool(self.chat_data.get("is_pinned"))
        add_item(
            i18n.tr("ctx_unpin") if is_pinned else i18n.tr("ctx_pin"),
            "view-pin-symbolic",
            "unpin" if is_pinned else "pin",
        )

        is_mute = bool(self.chat_data.get("is_mute"))
        add_item(
            i18n.tr("ctx_unmute") if is_mute else i18n.tr("ctx_mute"),
            "audio-volume-high-symbolic" if is_mute else "audio-volume-muted-symbolic",
            "unmute" if is_mute else "mute",
        )

        if int(self.chat_data.get("count_unseen") or 0) > 0:
            add_item(i18n.tr("ctx_mark_read"), "object-select-symbolic", "mark_read")

        is_archived = bool(self.chat_data.get("is_archived"))
        add_item(
            i18n.tr("ctx_unarchive") if is_archived else i18n.tr("ctx_archive"),
            "folder-symbolic",
            "unarchive" if is_archived else "archive",
        )

        if self._obj_type == "User":
            add_item(i18n.tr("ctx_clear_history"), "user-trash-symbolic", "clear_history", destructive=True)
            add_item(i18n.tr("ctx_delete_chat"), "edit-delete-symbolic", "delete_chat", destructive=True)
        elif self._obj_type == "Group":
            add_item(i18n.tr("ctx_leave_group"), "user-trash-symbolic", "leave_group", destructive=True)
        elif self._obj_type == "Channel":
            add_item(i18n.tr("ctx_leave_channel"), "user-trash-symbolic", "leave_channel", destructive=True)

        popover.set_child(box)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        popover.set_pointing_to(rect)
        return popover

    def update_data(
        self,
        chat: dict[str, Any],
        abs_map: dict[str, dict[str, Any]],
        my_user_guid: str | None = None,
        draft_text: str | None = None,
    ) -> None:
        self.chat_data = chat
        abs_obj = chat.get("abs_object") or abs_map.get(self.object_guid)
        thumb = (abs_obj or {}).get("avatar_thumbnail") or {}
        self.avatar_file_id = str(thumb.get("file_id") or "")
        title = get_object_display_name(abs_obj, self.object_guid, my_user_guid=my_user_guid)

        self.avatar.set_text(title)
        self.title_label.set_text(title)

        obj_type = infer_object_type(self.object_guid, abs_obj)
        self._obj_type = obj_type
        icon_name = {
            "Group": "system-users-symbolic",
            "Channel": "audio-speakers-symbolic",
            "Bot": "application-x-executable-symbolic",
            "Service": "emblem-system-symbolic",
        }.get(obj_type)
        if icon_name:
            self.type_icon.set_from_icon_name(icon_name)
            self.type_icon.set_visible(True)
        else:
            self.type_icon.set_visible(False)

        self.verified_icon.set_visible(bool(abs_obj and abs_obj.get("is_verified")))
        self.mute_icon.set_visible(bool(chat.get("is_mute")))
        self.pin_icon.set_visible(bool(chat.get("is_pinned")))

        last_msg = chat.get("last_message") or {}
        ts = chat.get("time") or last_msg.get("time")
        self.time_label.set_text(format_chat_time(ts))

        clean_draft = (draft_text or "").strip().replace("\n", " ")
        if clean_draft:
            self.preview_label.set_text(i18n.tr("draft_prefix", text=clean_draft))
            self.preview_label.add_css_class("draft-preview")
        else:
            self.preview_label.remove_css_class("draft-preview")
            preview = extract_message_preview(last_msg, abs_map)
            if last_msg and not last_msg.get("event_data") and obj_type == "Group":
                author_guid = str(last_msg.get("author_object_guid") or "")
                author_title = (last_msg.get("author_title") or "").strip()
                if not author_title and author_guid:
                    if my_user_guid and author_guid == my_user_guid:
                        author_title = i18n.tr("you")
                    elif author_guid in abs_map:
                        author_title = get_object_display_name(abs_map[author_guid], author_guid)
                if author_title:
                    preview = f"{author_title}: {preview}"

            if not preview:
                chat_status = str(chat.get("status") or "")
                if chat_status and chat_status != "Active":
                    preview = (
                        i18n.tr("deleted_group") if obj_type == "Group" else i18n.tr("no_access")
                    )
                elif chat.get("last_deleted_mid"):
                    preview = i18n.tr("deleted_message")
            self.preview_label.set_text(preview)

        unseen = int(chat.get("count_unseen") or 0)
        last_mid = str(chat.get("last_message_id") or "")
        last_seen_mid = str(chat.get("last_seen_my_mid") or "")
        if unseen > 0 and last_mid and last_mid == last_seen_mid:
            unseen = 0

        if unseen > 0:
            self.unread_label.set_text(format_digits(unseen))
            if chat.get("is_mute"):
                self.unread_label.add_css_class("muted-badge")
            else:
                self.unread_label.remove_css_class("muted-badge")
            self.unread_label.set_visible(True)
        else:
            self.unread_label.remove_css_class("muted-badge")
            self.unread_label.set_visible(False)

        self.preview_label.remove_css_class("typing-accent")

    def set_typing_hint(self, text: str | None) -> None:
        """Temporarily display an active typing/recording hint in the preview line."""
        if text:
            self.preview_label.set_text(text)
            self.preview_label.add_css_class("typing-accent")
        else:
            self.preview_label.remove_css_class("typing-accent")

    def set_avatar_texture(self, texture: Gdk.Texture | None) -> None:
        self.avatar.set_custom_image(texture)

    @property
    def avatar_descriptor(self) -> dict[str, Any] | None:
        abs_obj = self.chat_data.get("abs_object") or {}
        thumb = abs_obj.get("avatar_thumbnail")
        if isinstance(thumb, dict) and thumb.get("file_id") and thumb.get("access_hash_rec"):
            return thumb
        return None
