"""Chat context actions, global search, active chat timeline & message rendering mixin."""

from __future__ import annotations

import threading
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from .. import i18n
from ..client import ShadApiError
from ..jalali import date_key, format_date_separator, format_digits
from ..models import (
    extract_guid,
    extract_message_preview,
    get_object_display_name,
    infer_object_type,
)
from .chat_row import ChatRow
from .helpers import plain_action_row
from .message_row import MessageBubble


class ChatTimelineMixin:
    """Manages active chat opening, draft persistence, message pagination, and timeline rendering."""

    def _on_chat_context_action(self, chat: dict[str, Any], action: str) -> None:
        guid = str(chat.get("object_guid") or "")
        if not guid:
            return
        abs_obj = chat.get("abs_object") or self.abs_map.get(guid)
        title = get_object_display_name(abs_obj, guid, my_user_guid=self.client.my_user_guid)

        if action in ("pin", "unpin", "mute", "unmute", "archive", "unarchive"):
            api_action = {
                "pin": "Pin",
                "unpin": "Unpin",
                "mute": "Mute",
                "unmute": "Unmute",
                "archive": "Archive",
                "unarchive": "UnArchive",
            }[action]

            def worker() -> None:
                try:
                    res = self.client.set_action_chat(guid, api_action)
                    cu = res.get("chat_update") or {
                        "action": "Edit",
                        "object_guid": guid,
                        "is_pinned": action == "pin" if action in ("pin", "unpin") else chat.get("is_pinned"),
                        "is_mute": action == "mute" if action in ("mute", "unmute") else chat.get("is_mute"),
                        "is_archived": action == "archive" if action in ("archive", "unarchive") else chat.get("is_archived"),
                    }
                    GLib.idle_add(self._apply_chat_updates, [cu])
                except ShadApiError as exc:
                    GLib.idle_add(self._handle_api_error, exc)

            threading.Thread(target=worker, daemon=True).start()
            return

        if action == "mark_read":
            last_mid = chat.get("last_message_id") or (chat.get("last_message") or {}).get("message_id")
            if last_mid:
                def worker() -> None:
                    try:
                        self.client.seen_chats({guid: str(last_mid)})
                        GLib.idle_add(self._on_chat_marked_read, guid, str(last_mid))
                    except Exception:
                        pass

                threading.Thread(target=worker, daemon=True).start()
            return

        if action in ("clear_history", "delete_chat", "leave_group", "leave_channel"):
            if action == "clear_history":
                body = i18n.tr("ctx_clear_history_body", title=title)
            elif action == "delete_chat":
                body = i18n.tr("ctx_delete_chat_body", title=title)
            else:
                body = i18n.tr("ctx_leave_body", title=title)
            dlg = Adw.AlertDialog(heading=title, body=body)
            dlg.add_response("cancel", i18n.tr("cancel_btn"))
            dlg.add_response("confirm", i18n.tr("ctx_confirm"))
            dlg.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.set_default_response("cancel")
            dlg.set_close_response("cancel")
            dlg.connect("response", lambda _d, resp: self._exec_destructive_chat_action(chat, action) if resp == "confirm" else None)
            dlg.present(self)

    def _exec_destructive_chat_action(self, chat: dict[str, Any], action: str) -> None:
        guid = str(chat.get("object_guid") or "")
        last_mid = chat.get("last_message_id") or "0"

        def worker() -> None:
            try:
                if action == "clear_history":
                    self.client.delete_chat_history(guid, last_mid)
                    GLib.idle_add(self._on_chat_cleared_local, guid)
                elif action == "delete_chat":
                    self.client.delete_user_chat(guid, last_mid)
                    GLib.idle_add(self._apply_chat_updates, [{"action": "Delete", "object_guid": guid}])
                elif action == "leave_group":
                    self.client.leave_group(guid)
                    GLib.idle_add(self._apply_chat_updates, [{"action": "Delete", "object_guid": guid}])
                elif action == "leave_channel":
                    self.client.leave_channel(guid)
                    GLib.idle_add(self._apply_chat_updates, [{"action": "Delete", "object_guid": guid}])
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_chat_cleared_local(self, guid: str) -> None:
        if guid in self.convs:
            self.convs[guid]["messages"].clear()
        if guid == self.active_chat_guid:
            self._render_messages(scroll_to_bottom=False)
        self._refresh_all()

    def _run_global_search(self) -> None:
        query = self.search_query.strip()
        if not query:
            return

        dlg = Adw.Dialog(title=i18n.tr("global_search_results"), content_width=440, content_height=460)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        stack = Gtk.Stack()

        spin_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        spin_box.set_valign(Gtk.Align.CENTER)
        spin_box.set_halign(Gtk.Align.CENTER)
        spin_box.append(Adw.Spinner())
        stack.add_named(spin_box, "loading")

        scroll = Gtk.ScrolledWindow(vexpand=True)
        listbox = Gtk.ListBox()
        listbox.add_css_class("boxed-list")
        listbox.set_margin_top(12)
        listbox.set_margin_bottom(12)
        listbox.set_margin_start(12)
        listbox.set_margin_end(12)
        scroll.set_child(listbox)
        stack.add_named(scroll, "list")

        empty = Adw.StatusPage(
            icon_name="system-search-symbolic",
            title=i18n.tr("global_search_empty"),
        )
        stack.add_named(empty, "empty")
        toolbar.set_content(stack)
        dlg.set_child(toolbar)
        dlg.present(self)

        def worker() -> None:
            try:
                objs: list[dict[str, Any]] = []
                if query.startswith("@") and len(query) >= 5:
                    res = self.client.get_object_by_username(query)
                    if res.get("exist") and isinstance(res.get("chat"), dict):
                        c = res["chat"]
                        ao = c.get("abs_object") or {}
                        objs.append({"object_guid": c.get("object_guid"), "type": ao.get("type"), **ao})
                if not objs:
                    objs = self.client.search_global_objects(query)
                GLib.idle_add(populate, objs)
            except Exception:
                GLib.idle_add(populate, [])

        def populate(objs: list[dict[str, Any]]) -> None:
            if not objs:
                stack.set_visible_child_name("empty")
                return
            for obj in objs:
                g = extract_guid(obj)
                if not g:
                    continue
                self.abs_map[g] = obj
                name = get_object_display_name(obj, g)
                uname = obj.get("username")
                sub = f"@{uname}" if uname else i18n.tr(f"type_{infer_object_type(g, obj)}")
                row = plain_action_row(name, sub, activatable=True)
                row.add_prefix(Adw.Avatar(size=36, text=name, show_initials=True))
                row.connect(
                    "activated",
                    lambda *_r, guid=g, ao=obj: (
                        dlg.close(),
                        self.chats.setdefault(guid, {"object_guid": guid, "abs_object": ao}),
                        self._rebuild_chat_list(),
                        self._open_chat(guid),
                    ),
                )
                listbox.append(row)
            stack.set_visible_child_name("list")

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Active Chat & Messages
    # ------------------------------------------------------------------

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self.search_query = entry.get_text()
        self.global_search_btn.set_visible(bool(self.search_query.strip()))
        self._rebuild_chat_list()

    def _on_filter_changed(self, group: Adw.ToggleGroup, _pspec: Any) -> None:
        self.filter_category = group.get_active_name() or "all"
        self._rebuild_chat_list()

    def _on_split_view_collapsed_changed(self, split_view: Adw.NavigationSplitView, _pspec: Any) -> None:
        collapsed = split_view.get_collapsed()
        if collapsed:
            self.chat_listbox.unselect_all()
            self.chat_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
            if not split_view.get_show_content():
                if self.active_chat_guid:
                    self._save_chat_draft(self.active_chat_guid)
                self.active_chat_guid = None
        else:
            self.chat_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            if self.active_chat_guid and self.active_chat_guid in self._rows_by_guid:
                self.chat_listbox.select_row(self._rows_by_guid[self.active_chat_guid])

    def _on_split_view_show_content_changed(self, split_view: Adw.NavigationSplitView, _pspec: Any) -> None:
        if split_view.get_collapsed() and not split_view.get_show_content():
            self.chat_listbox.unselect_all()
            if self.active_chat_guid:
                self._save_chat_draft(self.active_chat_guid)
            self.active_chat_guid = None

    def _on_chat_row_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if isinstance(row, ChatRow):
            self._activate_chat_row(row)

    def _on_chat_row_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if isinstance(row, ChatRow):
            self._activate_chat_row(row)

    def _activate_chat_row(self, row: ChatRow) -> None:
        if (
            row.object_guid == self.active_chat_guid
            and self.content_stack.get_visible_child_name() == "chat"
            and (not self.split_view.get_collapsed() or self.split_view.get_show_content())
        ):
            self.split_view.set_show_content(True)
            return
        self._open_chat(row.object_guid)

    def _save_chat_draft(self, guid: str) -> None:
        text = self.msg_entry.get_text()
        reply_mid = str((self.reply_to_msg or {}).get("message_id") or "")
        if text.strip() or reply_mid:
            self.drafts[guid] = {"text": text, "reply_to": reply_mid}
        else:
            self.drafts.pop(guid, None)
        self.draft_store.save(self.drafts)
        row = self._rows_by_guid.get(guid)
        chat = self.chats.get(guid)
        if row is not None and chat is not None:
            row.update_data(
                chat,
                self.abs_map,
                my_user_guid=self.client.my_user_guid,
                draft_text=self._chat_draft_preview(guid),
            )

    def _restore_chat_draft(self, guid: str) -> None:
        d = self.drafts.get(guid)
        self._restoring_draft = True
        try:
            if isinstance(d, dict):
                txt = str(d.get("text") or "")
                self.msg_entry.set_text(txt)
                self.msg_entry.set_position(len(txt))
                rep_mid = str(d.get("reply_to") or "")
                conv = self.convs.get(guid) or {}
                rep_msg = (conv.get("messages") or {}).get(rep_mid) if rep_mid else None
                self._set_reply_target(rep_msg)
            else:
                self.msg_entry.set_text("")
                self._set_reply_target(None)
        finally:
            self._restoring_draft = False

    def _open_chat(self, object_guid: str) -> None:
        prev_guid = self.active_chat_guid
        if prev_guid and prev_guid != object_guid:
            self._save_chat_draft(prev_guid)

        self._set_selection_mode(False)
        self.active_chat_guid = object_guid
        self.chat_search_query = ""
        self._inchat_match_ids = []
        self._inchat_match_index = -1
        self.inchat_search_entry.set_text("")
        self.inchat_search_btn.set_active(False)
        self._restore_chat_draft(object_guid)

        chat = self.chats.get(object_guid) or {}
        unseen_cnt = int(chat.get("count_unseen") or 0)
        if unseen_cnt > 0:
            self._unread_marker_count_by_guid[object_guid] = unseen_cnt
        self.notifications.withdraw_for_chat(object_guid)

        self.content_stack.set_visible_child_name("chat")
        self.split_view.set_show_content(True)
        self._update_active_header()

        conv = self.convs.get(object_guid)
        if conv and conv.get("messages"):
            self._render_messages(scroll_to_bottom=True)
            self._sync_conv_latest(
                object_guid,
                force_latest=bool(conv.get("needs_sync") or self._conv_is_behind(object_guid)),
            )
        else:
            self._load_initial_messages(object_guid)

        if self.auto_mark_read:
            self._mark_active_chat_read()

    def open_chat_from_notification(self, guid: str) -> None:
        """Open `guid` when user activates a desktop notification."""
        if not self.client.is_authenticated or not guid:
            return
        self.root_stack.set_visible_child_name("messenger")
        if guid not in self._rows_by_guid and self.filter_category != "all":
            self.filter_category = "all"
            self.filter_group.set_active_name("all")
            self._rebuild_chat_list()
        row = self._rows_by_guid.get(guid)
        if row is not None and not self.split_view.get_collapsed():
            self.chat_listbox.select_row(row)
        if guid in self.chats:
            self._open_chat(guid)
        self.notifications.withdraw_for_chat(guid)

    def mark_chat_read_from_notification(self, guid: str) -> None:
        """Mark `guid` as read directly from a notification's action button."""
        self.notifications.withdraw_for_chat(guid)
        self._send_mark_chat_read(guid)

    def _send_mark_chat_read(self, guid: str) -> None:
        chat = self.chats.get(guid)
        if not chat:
            return
        last_mid = chat.get("last_message_id") or (chat.get("last_message") or {}).get("message_id")
        if not last_mid:
            return
        mid_str = str(last_mid)
        if (
            self._last_seen_sent_by_guid.get(guid) == mid_str
            and int(chat.get("count_unseen") or 0) == 0
        ):
            return
        self._last_seen_sent_by_guid[guid] = mid_str

        def worker() -> None:
            try:
                self.client.seen_chats({guid: mid_str})
                GLib.idle_add(self._on_chat_marked_read, guid, mid_str)
            except Exception:
                self._last_seen_sent_by_guid.pop(guid, None)

        threading.Thread(target=worker, daemon=True).start()

    def _chat_permissions(self, chat: dict[str, Any], obj_type: str) -> dict[str, bool]:
        access = set(chat.get("access") or [])
        can_send = True
        if obj_type == "Channel" and "SendMessages" not in access:
            can_send = False
        can_pin = "PinMessages" in access or obj_type == "User"
        return {
            "can_send": can_send,
            "can_pin": can_pin,
            "edit_all": "EditAllMessages" in access,
            "edit_my": "EditMyMessages" in access or obj_type == "User" or "SendMessages" in access,
        }

    def _update_active_header(self) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        chat = self.chats.get(guid) or {}
        abs_obj = chat.get("abs_object") or self.abs_map.get(guid) or {}
        title = get_object_display_name(abs_obj, guid, my_user_guid=self.client.my_user_guid)
        self.active_title_lbl.set_text(title)
        self.active_avatar.set_text(title)

        thumb = abs_obj.get("avatar_thumbnail") or {}
        fid = str(thumb.get("file_id") or "")
        self.active_avatar.set_custom_image(self._texture_cache.get(fid))

        obj_type = infer_object_type(guid, abs_obj)
        subtitle = (
            i18n.tr(f"type_{obj_type}")
            if obj_type in ("User", "Group", "Channel", "Bot", "Service")
            else ""
        )
        count_members = chat.get("count_members") or abs_obj.get("count_members")
        if count_members:
            subtitle = i18n.tr("members_count", n=format_digits(count_members))
        self.active_subtitle_lbl.set_text(subtitle)

        # Pinned banner
        pin_msg = chat.get("last_pinned_message")
        if isinstance(pin_msg, dict):
            self.pinned_lbl.set_text(
                i18n.tr("pinned_prefix", preview=extract_message_preview(pin_msg, self.abs_map))
            )
            self.pinned_bar.set_visible(True)
        else:
            self.pinned_bar.set_visible(False)

        perms = self._chat_permissions(chat, obj_type)
        self.composer_stack.set_visible_child_name("composer" if perms["can_send"] else "no-permission")
        is_my_channel = obj_type == "Channel" and perms["can_send"]
        self.silent_btn.set_visible(is_my_channel)
        if not is_my_channel and self._silent_send:
            self._silent_send = False
            self.silent_btn.set_active(False)
            self.silent_btn.remove_css_class("composer-silent-active")

    def _load_initial_messages(self, object_guid: str) -> None:
        self.msg_loading_box.set_visible(True)
        self.older_msgs_btn.set_visible(False)
        while child := self.msg_list_box.get_first_child():
            self.msg_list_box.remove(child)

        chat = self.chats.get(object_guid) or {}
        last_mid = chat.get("last_message_id") or (chat.get("last_message") or {}).get("message_id")

        def worker() -> None:
            try:
                max_id_arg: int | None = None
                if last_mid:
                    try:
                        max_id_arg = int(str(last_mid)) + 1
                    except ValueError:
                        max_id_arg = None

                res = self.client.get_messages(
                    object_guid,
                    sort="FromMax",
                    max_id=max_id_arg,
                    limit=35,
                )
                msgs = res.get("messages") or []
                if not msgs and last_mid:
                    res = self.client.get_messages_interval(object_guid, str(last_mid))
                    msgs = res.get("messages") or []

                self._fetch_missing_abs_for_messages(msgs)
                GLib.idle_add(self._on_messages_loaded, object_guid, res, False)
            except ShadApiError as exc:
                GLib.idle_add(self._on_messages_error, object_guid, exc)
            except Exception as exc:
                GLib.idle_add(self._on_messages_generic_error, object_guid, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _load_older_messages(self) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        conv = self.convs.get(guid) or {}
        cur_limit = self._msg_render_limit_by_guid.get(guid, 40)
        total_cached = len(conv.get("messages") or {})
        if total_cached > cur_limit:
            self._msg_render_limit_by_guid[guid] = cur_limit + 40
            self._render_messages(scroll_to_bottom=False)
            return
        min_id = conv.get("min_id")
        if min_id is None:
            return
        self.older_msgs_btn.set_sensitive(False)
        self._msg_render_limit_by_guid[guid] = cur_limit + 40

        def worker() -> None:
            try:
                res = self.client.get_messages(
                    guid,
                    sort="FromMax",
                    max_id=int(min_id) - 1,
                    limit=35,
                )
                msgs = res.get("messages") or []
                self._fetch_missing_abs_for_messages(msgs)
                GLib.idle_add(self._on_messages_loaded, guid, res, True)
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)
            finally:
                GLib.idle_add(self.older_msgs_btn.set_sensitive, True)

        threading.Thread(target=worker, daemon=True).start()

    def _reload_active_messages(self) -> None:
        if self.active_chat_guid:
            self._load_initial_messages(self.active_chat_guid)

    @staticmethod
    def _parse_msg_id(mid: Any) -> int | None:
        if mid is None:
            return None
        s = str(mid).strip()
        if s.lstrip("-").isdigit():
            try:
                return int(s)
            except ValueError:
                return None
        return None

    def _conv_is_behind(self, guid: str) -> bool:
        conv = self.convs.get(guid)
        chat = self.chats.get(guid)
        if not conv or not chat:
            return False
        chat_mid = self._parse_msg_id(
            chat.get("last_message_id") or (chat.get("last_message") or {}).get("message_id")
        )
        if chat_mid is None:
            return False
        conv_max = self._parse_msg_id(conv.get("max_id"))
        return conv_max is None or chat_mid > conv_max

    def _reconcile_cached_convs_with_chats(self) -> None:
        """Detect cached conversations whose messages lag behind updated chat headers."""
        for guid, conv in list(self.convs.items()):
            if self._conv_is_behind(guid):
                conv["needs_sync"] = True
                if guid == self.active_chat_guid:
                    self._sync_conv_latest(guid, force_latest=True)

    def _sync_conv_latest(self, object_guid: str, *, force_latest: bool = False) -> None:
        """Catch up a cached conversation using updates + latest page fallback if behind."""
        if not object_guid or not self.client.is_authenticated:
            return
        if object_guid in self._syncing_convs:
            return
        conv = self.convs.get(object_guid) or {}
        state = conv.get("state")
        chat = self.chats.get(object_guid) or {}
        last_mid = chat.get("last_message_id") or (chat.get("last_message") or {}).get("message_id")
        chat_mid_num = self._parse_msg_id(last_mid)
        self._syncing_convs.add(object_guid)

        def worker() -> None:
            try:
                need_full_latest = force_latest or not bool(state)
                if state:
                    try:
                        res = self.client.get_messages_updates(object_guid, state)
                        if res.get("status") == "OldState":
                            need_full_latest = True
                        else:
                            updates = res.get("updated_messages") or []
                            new_msgs = [
                                u["message"] for u in updates if isinstance(u.get("message"), dict)
                            ]
                            if new_msgs:
                                self._fetch_missing_abs_for_messages(new_msgs)
                            new_state = res.get("new_state")
                            if updates or new_state is not None:
                                GLib.idle_add(
                                    self._apply_message_updates,
                                    object_guid,
                                    updates,
                                    new_state,
                                )
                            # Check whether delta updates actually brought us up to chat_mid_num
                            max_seen = self._parse_msg_id(conv.get("max_id"))
                            for m in new_msgs:
                                mm = self._parse_msg_id(m.get("message_id"))
                                if mm is not None and (max_seen is None or mm > max_seen):
                                    max_seen = mm
                            if chat_mid_num is not None and (
                                max_seen is None or chat_mid_num > max_seen
                            ):
                                need_full_latest = True
                    except Exception:
                        need_full_latest = True

                if need_full_latest:
                    max_id_arg: int | None = (
                        None
                        if force_latest or chat_mid_num is None
                        else chat_mid_num + 1
                    )
                    res = self.client.get_messages(
                        object_guid,
                        sort="FromMax",
                        max_id=max_id_arg,
                        limit=35,
                    )
                    msgs = res.get("messages") or []
                    if not msgs and last_mid:
                        res = self.client.get_messages_interval(object_guid, str(last_mid))
                        msgs = res.get("messages") or []
                    self._fetch_missing_abs_for_messages(msgs)

                    def finish_sync(payload: dict[str, Any] = res) -> bool:
                        c = self.convs.get(object_guid)
                        if c is not None:
                            c["needs_sync"] = False
                        self._on_messages_loaded(object_guid, payload, False)
                        return False

                    GLib.idle_add(finish_sync)
                else:
                    def clear_flag() -> bool:
                        c = self.convs.get(object_guid)
                        if c is not None:
                            c["needs_sync"] = False
                        return False

                    GLib.idle_add(clear_flag)
            except Exception:
                pass
            finally:
                GLib.idle_add(lambda g=object_guid: (self._syncing_convs.discard(g), False)[1])

        threading.Thread(target=worker, daemon=True).start()

    def _fetch_message_updates(self, object_guid: str) -> None:
        self._sync_conv_latest(object_guid, force_latest=False)

    def _fetch_missing_abs_for_messages(self, msgs: list[dict[str, Any]]) -> None:
        needed: list[str] = []
        for m in msgs:
            for cand in (
                m.get("author_object_guid"),
                (m.get("forwarded_from") or {}).get("object_guid"),
                (m.get("contact_message") or {}).get("user_guid"),
            ):
                if cand and str(cand) not in self.abs_map:
                    needed.append(str(cand))
            ev = m.get("event_data") or {}
            perf = extract_guid(ev.get("performer_object"))
            if perf and perf not in self.abs_map:
                needed.append(perf)
            for p in ev.get("peer_objects") or []:
                pg = extract_guid(p)
                if pg and pg not in self.abs_map:
                    needed.append(pg)
        if needed:
            try:
                objs = self.client.get_abs_objects(needed)
                for obj in objs:
                    g = extract_guid(obj)
                    if g:
                        self.abs_map[g] = obj
            except Exception:
                pass

    def _on_messages_loaded(self, object_guid: str, res: dict[str, Any], older: bool) -> None:
        conv = self.convs.setdefault(
            object_guid,
            {"messages": {}, "min_id": None, "max_id": None, "has_continue": False, "state": None},
        )
        for msg in res.get("messages") or []:
            mid = str(msg.get("message_id") or "")
            if mid:
                conv["messages"][mid] = msg

        if conv["messages"]:
            ids = [int(k) for k in conv["messages"] if k.lstrip("-").isdigit()]
            if ids:
                conv["min_id"] = min(ids)
                conv["max_id"] = max(ids)

        conv["has_continue"] = bool(res.get("has_continue"))
        if res.get("state") is not None:
            conv["state"] = res.get("state")

        if object_guid == self.active_chat_guid:
            self.msg_loading_box.set_visible(False)
            self.older_msgs_btn.set_visible(conv["has_continue"])
            self._render_messages(scroll_to_bottom=not older)

    def _on_messages_error(self, object_guid: str, exc: ShadApiError) -> None:
        if object_guid == self.active_chat_guid:
            self.msg_loading_box.set_visible(False)
        self._handle_api_error(exc)

    def _on_messages_generic_error(self, object_guid: str, detail: str) -> None:
        if object_guid == self.active_chat_guid:
            self.msg_loading_box.set_visible(False)
        self.show_toast(i18n.tr("msgs_load_error", err=detail))

    @staticmethod
    def _build_divider_row(label: str, *, is_unread: bool = False) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.set_margin_start(20)
        row.set_margin_end(20)
        row.add_css_class("divider-row")
        if is_unread:
            row.add_css_class("new-messages")

        left_sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        left_sep.set_valign(Gtk.Align.CENTER)
        left_sep.set_hexpand(True)
        row.append(left_sep)

        lbl = Gtk.Label(label=label)
        lbl.add_css_class("divider-label")
        row.append(lbl)

        right_sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        right_sep.set_valign(Gtk.Align.CENTER)
        right_sep.set_hexpand(True)
        row.append(right_sep)
        return row

    def _is_msg_read(
        self,
        msg: dict[str, Any],
        chat: dict[str, Any],
        chat_type: str,
    ) -> bool | None:
        author_guid = str(msg.get("author_object_guid") or "")
        guid = str(chat.get("object_guid") or self.active_chat_guid or "")
        if (
            not self.client.my_user_guid
            or author_guid != self.client.my_user_guid
            or guid == self.client.my_user_guid
            or chat_type not in ("User", "Bot")
        ):
            return None
        peer_seen = self._parse_msg_id(chat.get("last_seen_peer_mid"))
        if peer_seen is None:
            return False
        mid_num = self._parse_msg_id(msg.get("message_id"))
        if mid_num is None:
            return False
        if peer_seen >= mid_num:
            return True
        last_msg = chat.get("last_message")
        last_mid = self._parse_msg_id(
            chat.get("last_message_id") or (last_msg or {}).get("message_id")
        )
        return bool(
            isinstance(last_msg, dict)
            and last_mid is not None
            and last_mid > mid_num
            and str(last_msg.get("author_object_guid") or "") not in ("", self.client.my_user_guid)
        )

    def _refresh_active_read_receipts(self) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        chat = self.chats.get(guid) or {}
        abs_obj = chat.get("abs_object") or self.abs_map.get(guid)
        chat_type = infer_object_type(guid, abs_obj)
        for bubble in self._message_widgets_by_id.values():
            bubble.set_read_receipt(self._is_msg_read(bubble.msg, chat, chat_type))

    def _scroll_and_highlight_bubble(self, mid: str) -> bool:
        bubble = self._message_widgets_by_id.get(mid)
        if bubble is None:
            return False
        bubble.grab_focus()
        rect = bubble.compute_bounds(self.msg_list_box)
        if rect[0]:
            adj = self.msg_scroll.get_vadjustment()
            adj.set_value(max(0.0, rect[1].origin.y - 40))
        bubble.highlight()
        return True

    def _jump_to_message(self, mid: str) -> None:
        guid = self.active_chat_guid
        if not guid or not mid:
            return
        if self._scroll_and_highlight_bubble(mid):
            return
        conv = self.convs.get(guid)
        if conv and mid in (conv.get("messages") or {}):
            self._msg_render_limit_by_guid[guid] = max(
                len(conv["messages"]), self._msg_render_limit_by_guid.get(guid, 40)
            )
            self._render_messages(scroll_to_bottom=False)
            GLib.idle_add(lambda m=mid: (self._scroll_and_highlight_bubble(m), False)[1])
            return

        def worker() -> None:
            try:
                res = self.client.get_messages_interval(guid, mid)
                msgs = list(res.get("messages") or [])
                if not msgs:
                    r2 = self.client.get_messages_by_id(guid, [mid])
                    msgs = list(r2.get("messages") or [])
                if msgs:
                    self._fetch_missing_abs_for_messages(msgs)

                def apply() -> bool:
                    if not msgs:
                        self.show_toast(i18n.tr("msg_not_found_toast"))
                        return False
                    c = self.convs.setdefault(
                        guid,
                        {"messages": {}, "min_id": None, "max_id": None, "has_continue": False, "state": None},
                    )
                    for m in msgs:
                        m_id = str(m.get("message_id") or "")
                        if m_id:
                            c["messages"][m_id] = m
                    self._msg_render_limit_by_guid[guid] = max(len(c["messages"]), 80)
                    if guid == self.active_chat_guid:
                        self._render_messages(scroll_to_bottom=False)
                        if not self._scroll_and_highlight_bubble(mid):
                            self.show_toast(i18n.tr("msg_not_found_toast"))
                    return False

                GLib.idle_add(apply)
            except Exception:
                GLib.idle_add(self.show_toast, i18n.tr("msg_not_found_toast"))

        threading.Thread(target=worker, daemon=True).start()

    def _jump_to_pinned_message(self) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        chat = self.chats.get(guid) or {}
        pin_msg = chat.get("last_pinned_message")
        if not isinstance(pin_msg, dict):
            return
        mid = str(pin_msg.get("message_id") or "")
        if mid:
            self._jump_to_message(mid)
            return
        self.show_toast(extract_message_preview(pin_msg, self.abs_map))

    def _render_messages(self, *, scroll_to_bottom: bool = False) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        conv = self.convs.get(guid)
        if not conv:
            return

        while child := self.msg_list_box.get_first_child():
            self.msg_list_box.remove(child)
        self._message_widgets_by_id.clear()

        chat = self.chats.get(guid) or {}
        abs_obj = chat.get("abs_object") or self.abs_map.get(guid)
        chat_type = infer_object_type(guid, abs_obj)
        perms = self._chat_permissions(chat, chat_type)
        pinned_mid = str((chat.get("last_pinned_message") or {}).get("message_id") or "")

        msgs_map: dict[str, dict[str, Any]] = conv["messages"]
        sorted_msgs = sorted(
            msgs_map.values(),
            key=lambda m: int(m["message_id"]) if str(m.get("message_id", "")).lstrip("-").isdigit() else 0,
        )

        q = self.chat_search_query.strip().lower()
        filtered_msgs: list[dict[str, Any]] = []
        for msg in sorted_msgs:
            if q:
                text = (msg.get("text") or "").lower()
                fname = ((msg.get("file_inline") or {}).get("file_name") or "").lower()
                if q not in text and q not in fname:
                    continue
            filtered_msgs.append(msg)

        unseen_cnt = self._unread_marker_count_by_guid.get(guid, 0) if not q else 0
        limit = self._msg_render_limit_by_guid.get(guid, 40)
        if not q and len(filtered_msgs) > limit:
            start_idx = max(0, len(filtered_msgs) - limit)
            if unseen_cnt > limit and unseen_cnt <= 75:
                start_idx = max(0, len(filtered_msgs) - unseen_cnt)
            visible_msgs = filtered_msgs[start_idx:]
            self.older_msgs_btn.set_visible(start_idx > 0 or bool(conv.get("has_continue")))
        else:
            visible_msgs = filtered_msgs
            self.older_msgs_btn.set_visible(bool(conv.get("has_continue")))

        unread_start_idx = (
            max(0, len(visible_msgs) - unseen_cnt)
            if unseen_cnt > 0 and unseen_cnt <= len(visible_msgs)
            else None
        )

        prev_day: tuple[int, int, int] | None = None
        prev_author: str | None = None
        unread_inserted = False

        for idx, msg in enumerate(visible_msgs):
            if unread_start_idx is not None and not unread_inserted and idx == unread_start_idx:
                unread_inserted = True
                self.msg_list_box.append(
                    self._build_divider_row(i18n.tr("unread_divider"), is_unread=True)
                )
                prev_author = None

            cur_day = date_key(msg.get("time"))
            if cur_day and cur_day != prev_day:
                prev_day = cur_day
                prev_author = None
                self.msg_list_box.append(
                    self._build_divider_row(format_date_separator(msg.get("time")))
                )

            cur_author = str(msg.get("author_object_guid") or "")
            is_event_or_fwd = bool(msg.get("event_data") or msg.get("forwarded_from"))
            grouped_with_prev = (
                not q
                and chat_type == "Group"
                and not is_event_or_fwd
                and bool(cur_author)
                and cur_author == prev_author
                and cur_author != self.client.my_user_guid
            )
            prev_author = None if msg.get("event_data") else cur_author

            is_mine = cur_author == self.client.my_user_guid
            can_edit = perms["edit_all"] or (perms["edit_my"] and is_mine)
            bubble = MessageBubble(
                msg,
                chat_type=chat_type,
                my_user_guid=self.client.my_user_guid,
                abs_map=self.abs_map,
                messages_by_id=msgs_map,
                on_download_media=self._on_download_media,
                on_reply_clicked=self._set_reply_target,
                on_context_action=self._on_message_context_action,
                on_sender_clicked=self._open_user_profile,
                media_cache=self.media_cache,
                texture_cache=self._texture_cache,
                audio_controller=self.audio_controller,
                on_open_media=self._on_open_media_msg,
                on_open_external=self._on_open_external_media,
                available_reactions=self.available_reactions,
                can_reply=perms["can_send"],
                can_edit=can_edit,
                can_pin=perms["can_pin"],
                is_pinned=(bool(pinned_mid) and str(msg.get("message_id") or "") == pinned_mid),
                grouped_with_prev=grouped_with_prev,
                is_read=self._is_msg_read(msg, chat, chat_type),
                on_jump_to_message=self._jump_to_message,
                on_link_activated=self._on_bubble_link_activated,
                selection_mode=self._selection_mode,
                is_selected=str(msg.get("message_id") or "") in self._selected_message_ids,
                on_selection_toggled=self._on_message_selection_toggled,
            )
            mid_str = str(msg.get("message_id") or "")
            if mid_str:
                self._message_widgets_by_id[mid_str] = bubble
            self.msg_list_box.append(bubble)

        if scroll_to_bottom:
            GLib.idle_add(self._scroll_messages_to_bottom)
        else:
            self._update_scroll_bottom_btn()

    def _scroll_messages_to_bottom(self) -> bool:
        adj = self.msg_scroll.get_vadjustment()
        adj.set_value(max(0.0, adj.get_upper() - adj.get_page_size()))
        self._update_scroll_bottom_btn()
        return False

    def _is_near_bottom(self) -> bool:
        adj = self.msg_scroll.get_vadjustment()
        return (adj.get_upper() - adj.get_page_size() - adj.get_value()) < 140

    def _update_scroll_bottom_btn(self) -> None:
        adj = self.msg_scroll.get_vadjustment()
        scrollable = (adj.get_upper() - adj.get_page_size()) > 160
        show = scrollable and not self._is_near_bottom()
        if show and not self.scroll_btn_revealer.get_visible():
            self.scroll_btn_revealer.set_visible(True)
        if self.scroll_btn_revealer.get_reveal_child() != show:
            self.scroll_btn_revealer.set_reveal_child(show)
