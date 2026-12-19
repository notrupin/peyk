"""Chat list, folder filter, avatar loading, and WebSocket push sync mixin for MainWindow."""

from __future__ import annotations

import threading
import time
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib

from .. import i18n
from ..client import ShadApiError
from ..models import (
    chat_sort_key,
    extract_message_preview,
    folder_matches_chat,
    get_object_display_name,
    infer_object_type,
)
from ..notifications import render_circular_notification_icon
from .chat_row import ChatRow


class ChatSyncMixin:
    """Handles initial/delta chat synchronization, avatars, notifications, and WS events."""

    def _refresh_dcs_if_stale(self, *, force: bool = False) -> bool:
        """Refresh Shad DC endpoints when stale so dead cached API/socket nodes never stall."""
        now = time.monotonic()
        if (
            not force
            and self.client.dcs.get("storages")
            and getattr(self, "_dcs_refreshed_at", 0.0) > 0.0
            and (now - self._dcs_refreshed_at) < 300.0
        ):
            return False
        prev_sockets = self.client.socket_urls()
        try:
            self.client.refresh_dcs()
        except ShadApiError:
            return False
        self._dcs_refreshed_at = time.monotonic()
        if self.client.socket_urls() != prev_sockets and hasattr(self, "socket_client"):
            self.socket_client.notify_urls_updated()
        return True

    def _refresh_dcs_from_socket(self) -> None:
        if self._refresh_dcs_if_stale(force=True) and self.client.is_authenticated:
            snap = self.client.export_session()
            GLib.idle_add(lambda s=snap: (self.session_store.save(s), False)[1])

    def _refresh_all(self) -> None:
        if not self.client.is_authenticated:
            return

        def worker() -> None:
            try:
                self._refresh_dcs_if_stale()
                res = self.client.get_chats(start_id=None)
                folders: list[dict[str, Any]] = []
                try:
                    f_res = self.client.get_folders()
                    folders = list(f_res.get("folders") or [])
                except Exception:
                    folders = []
                reactions: list[dict[str, Any]] = []
                try:
                    reactions = self.client.get_available_reactions()
                except Exception:
                    reactions = []
                GLib.idle_add(self._on_chats_loaded, res, False, folders, reactions)
            except ShadApiError as exc:
                GLib.idle_add(self._on_chats_refresh_failed, exc, None)
            except Exception as exc:
                err_txt = str(exc)
                GLib.idle_add(self._on_chats_refresh_failed, None, err_txt)

        threading.Thread(target=worker, daemon=True).start()

    def _on_chats_refresh_failed(
        self,
        api_exc: ShadApiError | None,
        detail: str | None,
    ) -> None:
        if not self.chats and (api_exc is None or not api_exc.is_invalid_session):
            self.sidebar_stack.set_visible_child_name("empty")
        if api_exc is not None:
            self._handle_api_error(api_exc)
        elif detail:
            self.show_toast(i18n.tr("chats_load_error", err=detail))

    def _load_more_chats(self) -> None:
        start_id = self.chat_state.get("start_id")
        if not start_id:
            return
        self.load_more_chats_btn.set_sensitive(False)

        def worker() -> None:
            try:
                res = self.client.get_chats(start_id=start_id)
                GLib.idle_add(self._on_chats_loaded, res, True, None, None)
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)
            finally:
                GLib.idle_add(self.load_more_chats_btn.set_sensitive, True)

        threading.Thread(target=worker, daemon=True).start()

    def _poll_updates(self) -> None:
        state = self.chat_state.get("state")
        if not state:
            return

        def worker() -> None:
            try:
                res = self.client.get_chats_updates(state)
                GLib.idle_add(self._on_chats_updates, res)
            except ShadApiError as exc:
                if exc.is_invalid_session:
                    GLib.idle_add(self._handle_api_error, exc)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _on_chats_loaded(
        self,
        res: dict[str, Any],
        append: bool,
        folders: list[dict[str, Any]] | None = None,
        reactions: list[dict[str, Any]] | None = None,
    ) -> None:
        chats_list = res.get("chats") or []
        if not append:
            self.chats.clear()

        for chat in chats_list:
            guid = str(chat.get("object_guid") or "")
            if not guid:
                continue
            self.chats[guid] = chat
            abs_obj = chat.get("abs_object")
            if isinstance(abs_obj, dict):
                self.abs_map[guid] = abs_obj

        if folders is not None and not append:
            self.folders = folders
        if not append:
            self._sync_folder_toggles()
        if reactions:
            self.available_reactions = reactions
        if not append:
            self.notifications.record_initial_watermarks(self.chats)

        self.chat_state["has_continue"] = bool(res.get("has_continue"))
        self.chat_state["start_id"] = res.get("next_start_id")
        if not append and res.get("state") is not None:
            self.chat_state["state"] = res.get("state")

        self.load_more_chats_btn.set_visible(self.chat_state["has_continue"])
        self._rebuild_chat_list()
        self.session_store.save(self.client.export_session())
        self._reconcile_cached_convs_with_chats()

    def _sync_folder_toggles(self) -> None:
        if self._archived_toggle is not None:
            self.filter_group.remove(self._archived_toggle)
            self._archived_toggle = None
        for t in self._folder_toggles:
            self.filter_group.remove(t)
        self._folder_toggles.clear()

        has_archived = any(bool(c.get("is_archived")) for c in self.chats.values())
        if has_archived:
            arch_t = Adw.Toggle(name="archived", label=i18n.tr("filter_archived"))
            self.filter_group.add(arch_t)
            self._archived_toggle = arch_t

        for folder in self.folders:
            fid = str(folder.get("folder_id") or "")
            name = (folder.get("name") or "").strip()
            if not fid or not name or fid == "all_chats":
                continue
            t = Adw.Toggle(name=f"folder:{fid}", label=name)
            self.filter_group.add(t)
            self._folder_toggles.append(t)

        if self.filter_category == "archived" and not has_archived:
            self.filter_category = "all"
            self.filter_group.set_active_name("all")
        elif self.filter_category.startswith("folder:"):
            valid_names = {f"folder:{f.get('folder_id')}" for f in self.folders}
            if self.filter_category not in valid_names:
                self.filter_category = "all"
                self.filter_group.set_active_name("all")

    def _on_chats_updates(self, res: dict[str, Any]) -> None:
        if res.get("status") == "OldState":
            self._refresh_all()
            return
        if res.get("new_state") is not None:
            self.chat_state["state"] = res.get("new_state")
        updated = res.get("chats") or []
        if updated:
            newly_arrived: list[tuple[str, dict[str, Any]]] = []
            for chat in updated:
                guid = str(chat.get("object_guid") or "")
                if not guid:
                    continue
                prev_mid_str = str((self.chats.get(guid) or {}).get("last_message_id") or "")
                self.chats[guid] = chat
                if isinstance(chat.get("abs_object"), dict):
                    self.abs_map[guid] = chat["abs_object"]
                last_msg = chat.get("last_message")
                new_mid_str = str(chat.get("last_message_id") or (last_msg or {}).get("message_id") or "")
                if (
                    isinstance(last_msg, dict)
                    and new_mid_str
                    and new_mid_str != prev_mid_str
                ):
                    newly_arrived.append((guid, last_msg))
            self._sync_folder_toggles()
            self._rebuild_chat_list()
            if self.active_chat_guid:
                self._refresh_active_read_receipts()
            for guid, m in newly_arrived:
                self._maybe_notify_message(guid, m)
            self._reconcile_cached_convs_with_chats()

    def _chat_draft_preview(self, guid: str) -> str:
        d = self.drafts.get(guid)
        if not isinstance(d, dict):
            return ""
        return str(d.get("text") or "").strip()

    def _rebuild_chat_list(self) -> None:
        selected_guid = self.active_chat_guid

        sorted_chats = sorted(self.chats.values(), key=chat_sort_key, reverse=True)
        q = self.search_query.strip().lower()
        cat = self.filter_category

        active_folder: dict[str, Any] | None = None
        if cat.startswith("folder:"):
            target_fid = cat.split(":", 1)[1]
            active_folder = next(
                (f for f in self.folders if str(f.get("folder_id") or "") == target_fid),
                None,
            )

        visible_items: list[tuple[str, dict[str, Any]]] = []
        for chat in sorted_chats:
            guid = str(chat.get("object_guid") or "")
            if not guid:
                continue
            abs_obj = chat.get("abs_object") or self.abs_map.get(guid)
            obj_type = infer_object_type(guid, abs_obj)
            is_arch = bool(chat.get("is_archived"))

            if cat == "archived":
                if not is_arch:
                    continue
            elif not q and is_arch and active_folder is None:
                # Keep archived conversations out of the main inbox unless searching or inside Archived
                continue

            if active_folder is not None:
                if not folder_matches_chat(active_folder, chat, abs_obj):
                    continue
            elif cat == "unread" and int(chat.get("count_unseen") or 0) <= 0:
                continue
            elif cat == "user" and obj_type != "User":
                continue
            elif cat == "group" and obj_type != "Group":
                continue
            elif cat == "channel" and obj_type != "Channel":
                continue

            if q:
                title = get_object_display_name(abs_obj, guid, self.client.my_user_guid).lower()
                preview = extract_message_preview(chat.get("last_message"), self.abs_map).lower()
                if q not in title and q not in preview:
                    continue

            visible_items.append((guid, chat))

        new_order = [g for g, _c in visible_items]

        # Anti-lag fast path: if visible order matches existing rows, update in-place without rebuilding widgets
        if new_order == self._ordered_row_guids and all(g in self._rows_by_guid for g in new_order):
            for guid, chat in visible_items:
                row = self._rows_by_guid[guid]
                row.update_data(
                    chat,
                    self.abs_map,
                    my_user_guid=self.client.my_user_guid,
                    draft_text=self._chat_draft_preview(guid),
                )
                self._ensure_row_avatar(row)
            if selected_guid and selected_guid in self._rows_by_guid and not self.split_view.get_collapsed():
                if self.chat_listbox.get_selected_row() is not self._rows_by_guid[selected_guid]:
                    self.chat_listbox.select_row(self._rows_by_guid[selected_guid])
        else:
            existing_rows = dict(self._rows_by_guid)
            while child := self.chat_listbox.get_first_child():
                self.chat_listbox.remove(child)
            self._rows_by_guid.clear()
            self._ordered_row_guids = []

            for guid, chat in visible_items:
                row = existing_rows.get(guid)
                if row is None:
                    row = ChatRow(guid, on_context_action=self._on_chat_context_action)
                row.update_data(
                    chat,
                    self.abs_map,
                    my_user_guid=self.client.my_user_guid,
                    draft_text=self._chat_draft_preview(guid),
                )
                self._rows_by_guid[guid] = row
                self._ordered_row_guids.append(guid)
                self.chat_listbox.append(row)
                self._ensure_row_avatar(row)
                if selected_guid == guid and not self.split_view.get_collapsed():
                    self.chat_listbox.select_row(row)

        if not visible_items:
            self.sidebar_stack.set_visible_child_name("empty")
        else:
            self.sidebar_stack.set_visible_child_name("list")

    def _ensure_row_avatar(self, row: ChatRow) -> None:
        desc = row.avatar_descriptor
        if not desc:
            row.set_avatar_texture(None)
            return
        file_id = str(desc["file_id"])
        if file_id in self._texture_cache:
            row.set_avatar_texture(self._texture_cache[file_id])
            return

        cached = self.media_cache.get(file_id, "avatar")
        if cached:
            tex = self._bytes_to_texture(cached)
            if tex:
                self._put_texture_cache(file_id, tex)
                row.set_avatar_texture(tex)
            return

        if file_id in self._avatar_inflight:
            return
        self._avatar_inflight.add(file_id)

        def worker() -> None:
            try:
                data = self.client.download_file(desc)
                self.media_cache.put(file_id, data, "avatar")
                GLib.idle_add(self._apply_avatar_bytes, file_id, data)
            except Exception:
                pass
            finally:
                self._avatar_inflight.discard(file_id)

        self._avatar_pool.submit(worker)

    def _apply_avatar_bytes(self, file_id: str, data: bytes) -> None:
        tex = self._bytes_to_texture(data)
        if not tex:
            return
        self._put_texture_cache(file_id, tex)
        for guid, row in self._rows_by_guid.items():
            if row.avatar_file_id == file_id:
                row.set_avatar_texture(tex)
                if guid == self.active_chat_guid:
                    self.active_avatar.set_custom_image(tex)

    @staticmethod
    def _bytes_to_texture(data: bytes) -> Gdk.Texture | None:
        try:
            return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
        except Exception:
            return None

    # ------------------------------------------------------------------
    # WebSocket Real-Time Event Handlers
    # ------------------------------------------------------------------

    def _on_ws_status(self, connected: bool, detail: str) -> None:
        self.ws_status_lbl.set_text(detail)
        if connected:
            reconnected = self._was_ws_disconnected
            self._ws_has_connected_once = True
            self._was_ws_disconnected = False
            self.ws_status_lbl.remove_css_class("ws-dot-offline")
            self.ws_status_lbl.add_css_class("ws-dot-online")
            self.offline_banner.set_revealed(False)
            if reconnected and self.client.is_authenticated:
                for guid, conv in self.convs.items():
                    if guid != self.active_chat_guid:
                        conv["needs_sync"] = True
                if self.chat_state.get("state"):
                    self._poll_updates()
                else:
                    self._refresh_all()
                if self.active_chat_guid:
                    self._sync_conv_latest(self.active_chat_guid, force_latest=True)
        else:
            if self._ws_has_connected_once:
                self._was_ws_disconnected = True
            self.ws_status_lbl.remove_css_class("ws-dot-online")
            self.ws_status_lbl.add_css_class("ws-dot-offline")
            is_transient = detail in (i18n.tr("ws_connecting"), i18n.tr("ws_stopped"))
            if self._ws_has_connected_once or not is_transient:
                self.offline_banner.set_revealed(True)

    def _on_ws_push(self, payload: dict[str, Any]) -> None:
        chat_updates = payload.get("chat_updates")
        if isinstance(chat_updates, list) and chat_updates:
            self._apply_chat_updates(chat_updates)

        msg_updates = payload.get("message_updates")
        if isinstance(msg_updates, list) and msg_updates:
            grouped: dict[str, list[dict[str, Any]]] = {}
            for u in msg_updates:
                g = str(u.get("object_guid") or "")
                if g:
                    grouped.setdefault(g, []).append(u)
            for g, items in grouped.items():
                self._apply_message_updates(g, items, None)

        activities = payload.get("show_activities")
        if isinstance(activities, list) and activities:
            self._handle_activities(activities)

    def _apply_chat_updates(self, updates: list[dict[str, Any]]) -> None:
        changed = False
        missing_guids: list[str] = []
        newly_arrived: list[tuple[str, dict[str, Any]]] = []
        for u in updates:
            action = u.get("action")
            guid = str(u.get("object_guid") or "")
            if not guid:
                continue
            if action == "Delete":
                if guid in self.chats:
                    del self.chats[guid]
                    if self.active_chat_guid == guid:
                        self.active_chat_guid = None
                        self.content_stack.set_visible_child_name("empty")
                    changed = True
            elif action == "New" and isinstance(u.get("chat"), dict):
                self.chats[guid] = u["chat"]
                if isinstance(u["chat"].get("abs_object"), dict):
                    self.abs_map[guid] = u["chat"]["abs_object"]
                lm = u["chat"].get("last_message")
                if isinstance(lm, dict):
                    newly_arrived.append((guid, lm))
                changed = True
            elif action == "Edit":
                prev_mid_str = str((self.chats.get(guid) or {}).get("last_message_id") or "")
                if isinstance(u.get("chat"), dict):
                    existing = self.chats.get(guid, {})
                    existing.update(u["chat"])
                    self.chats[guid] = existing
                    changed = True
                elif guid in self.chats:
                    for key in (
                        "last_message",
                        "last_message_id",
                        "count_unseen",
                        "last_seen_my_mid",
                        "last_seen_peer_mid",
                        "time",
                        "is_pinned",
                        "is_mute",
                        "is_archived",
                        "is_blocked",
                        "access",
                        "status",
                        "count_members",
                        "last_pinned_message",
                    ):
                        if key in u:
                            self.chats[guid][key] = u[key]
                    changed = True
                else:
                    missing_guids.append(guid)
                if guid in self.chats:
                    if int(self.chats[guid].get("count_unseen") or 0) == 0:
                        self.notifications.withdraw_for_chat(guid)
                    last_msg = self.chats[guid].get("last_message")
                    new_mid_str = str(
                        self.chats[guid].get("last_message_id")
                        or (last_msg or {}).get("message_id")
                        or ""
                    )
                    if (
                        isinstance(last_msg, dict)
                        and new_mid_str
                        and new_mid_str != prev_mid_str
                    ):
                        newly_arrived.append((guid, last_msg))

        if missing_guids:
            def worker() -> None:
                try:
                    res = self.client.get_chats_by_id(missing_guids)
                    for c in res.get("chats") or []:
                        g = str(c.get("object_guid") or "")
                        if g:
                            self.chats[g] = c
                            if isinstance(c.get("abs_object"), dict):
                                self.abs_map[g] = c["abs_object"]
                    GLib.idle_add(self._rebuild_chat_list)
                except Exception:
                    pass

            threading.Thread(target=worker, daemon=True).start()

        if changed:
            self._sync_folder_toggles()
            self._rebuild_chat_list()
            if self.active_chat_guid:
                self._update_active_header()
                self._refresh_active_read_receipts()
        for guid, msg in newly_arrived:
            self._maybe_notify_message(guid, msg)
        self._reconcile_cached_convs_with_chats()

    def _maybe_notify_message(self, guid: str, msg: dict[str, Any]) -> None:
        chat = self.chats.get(guid)
        if not self.notifications.should_notify(
            guid,
            msg,
            chat=chat,
            my_user_guid=self.client.my_user_guid,
            active_chat_guid=self.active_chat_guid,
            window_active=self.is_active(),
            enabled=self.notifications_enabled,
        ):
            return

        abs_obj = (chat.get("abs_object") if chat else None) or self.abs_map.get(guid)
        chat_title = get_object_display_name(
            abs_obj, guid, my_user_guid=self.client.my_user_guid
        )
        chat_type = infer_object_type(guid, abs_obj)
        author_guid = str(msg.get("author_object_guid") or "")
        sender_name = (msg.get("author_title") or "").strip() or get_object_display_name(
            self.abs_map.get(author_guid),
            author_guid,
            my_user_guid=self.client.my_user_guid,
        )
        unseen = int((chat or {}).get("count_unseen") or 1)
        thumb = (abs_obj or {}).get("avatar_thumbnail") or {}
        fid = str(thumb.get("file_id") or "")
        tex = self._texture_cache.get(fid)
        native = self.get_native()
        renderer = native.get_renderer() if native is not None else None
        icon = render_circular_notification_icon(tex, renderer=renderer)

        self.notifications.notify_message(
            guid,
            msg,
            chat_title=chat_title,
            chat_type=chat_type,
            sender_name=sender_name,
            abs_map=self.abs_map,
            unread_count=unseen,
            show_preview=self.notification_preview,
            icon=icon,
        )

    def _apply_message_updates(
        self,
        object_guid: str,
        updates: list[dict[str, Any]],
        new_state: Any,
    ) -> None:
        conv = self.convs.get(object_guid)
        if not conv:
            chat = self.chats.get(object_guid)
            if chat is not None:
                sidebar_touched = False
                new_incoming: list[dict[str, Any]] = []
                for u in updates:
                    m = u.get("message")
                    if u.get("action") == "New" and isinstance(m, dict):
                        chat["last_message"] = m
                        chat["last_message_id"] = str(m.get("message_id") or "")
                        chat["time"] = m.get("time") or chat.get("time")
                        if str(m.get("author_object_guid") or "") != self.client.my_user_guid:
                            chat["count_unseen"] = int(chat.get("count_unseen") or 0) + 1
                            new_incoming.append(m)
                        sidebar_touched = True
                if sidebar_touched:
                    self._rebuild_chat_list()
                for m in new_incoming:
                    self._maybe_notify_message(object_guid, m)
            return
        if new_state is not None:
            conv["state"] = new_state

        was_near_bottom = object_guid == self.active_chat_guid and self._is_near_bottom()
        msgs_map = conv["messages"]
        prev_max_id = self._parse_msg_id(conv.get("max_id"))
        touched = False
        gap_detected = False
        new_incoming_open: list[dict[str, Any]] = []

        for u in updates:
            action = u.get("action")
            if action == "Delete":
                mid = str(u.get("message_id") or "")
                if mid in msgs_map:
                    del msgs_map[mid]
                    touched = True
            elif action in ("New", "Edit") or ("message" in u and isinstance(u["message"], dict)):
                m = u.get("message")
                if isinstance(m, dict):
                    mid = str(m.get("message_id") or u.get("message_id") or "")
                    if mid:
                        if action == "New" and prev_max_id is not None:
                            prev_mid = self._parse_msg_id(u.get("prev_message_id"))
                            if prev_mid is not None and prev_mid not in (prev_max_id, prev_max_id - 1):
                                gap_detected = True
                            cur_mid_num = self._parse_msg_id(mid)
                            if cur_mid_num is not None and cur_mid_num > prev_max_id:
                                prev_max_id = cur_mid_num
                        m["message_id"] = mid
                        msgs_map[mid] = m
                        touched = True
                        if action == "New":
                            new_incoming_open.append(m)

        if touched and msgs_map:
            ids = [int(k) for k in msgs_map if k.lstrip("-").isdigit()]
            if ids:
                conv["min_id"] = min(ids)
                conv["max_id"] = max(ids)

        if gap_detected:
            conv["needs_sync"] = True

        if touched and object_guid == self.active_chat_guid:
            self._render_messages(scroll_to_bottom=was_near_bottom)
            if self.auto_mark_read and self.is_active():
                self._mark_active_chat_read()

        if new_incoming_open and self.client.auth and self.client.private_key_pem not in (None, "dummy"):
            missing = any(
                str(m.get("author_object_guid") or "") not in self.abs_map
                for m in new_incoming_open
                if m.get("author_object_guid")
            )
            if missing or gap_detected:
                def bg_resolve() -> None:
                    if missing:
                        self._fetch_missing_abs_for_messages(new_incoming_open)
                        if object_guid == self.active_chat_guid:
                            GLib.idle_add(
                                lambda: (self._render_messages(scroll_to_bottom=False), False)[1]
                            )
                    if gap_detected and object_guid == self.active_chat_guid:
                        GLib.idle_add(lambda: (self._sync_conv_latest(object_guid, force_latest=True), False)[1])

                threading.Thread(target=bg_resolve, daemon=True).start()

        for m in new_incoming_open:
            self._maybe_notify_message(object_guid, m)

    def _handle_activities(self, activities: list[dict[str, Any]]) -> None:
        for act in activities:
            guid = str(act.get("object_guid") or "")
            if not guid:
                continue
            atype = str(act.get("type") or "")
            label = {
                "Typing": i18n.tr("activity_typing"),
                "Recording": i18n.tr("activity_recording"),
                "Uploading": i18n.tr("activity_uploading"),
            }.get(atype)
            if not label:
                continue

            row = self._rows_by_guid.get(guid)
            if row is not None:
                row.set_typing_hint(label)
                old_row_timer = self._sidebar_typing_timers.pop(guid, None)
                if old_row_timer is not None:
                    GLib.source_remove(old_row_timer)
                self._sidebar_typing_timers[guid] = GLib.timeout_add_seconds(
                    5, lambda g=guid: self._clear_sidebar_activity(g)
                )

            if guid == self.active_chat_guid:
                self.active_subtitle_lbl.set_text(label)
                old_timer = self._activity_timers.pop(guid, None)
                if old_timer is not None:
                    GLib.source_remove(old_timer)
                self._activity_timers[guid] = GLib.timeout_add_seconds(
                    5, lambda g=guid: self._clear_activity(g)
                )

    def _clear_sidebar_activity(self, guid: str) -> bool:
        self._sidebar_typing_timers.pop(guid, None)
        row = self._rows_by_guid.get(guid)
        chat = self.chats.get(guid)
        if row is not None and chat is not None:
            row.update_data(
                chat,
                self.abs_map,
                my_user_guid=self.client.my_user_guid,
                draft_text=self._chat_draft_preview(guid),
            )
        return False

    def _clear_activity(self, guid: str) -> bool:
        self._activity_timers.pop(guid, None)
        if guid == self.active_chat_guid:
            self._update_active_header()
        return False
