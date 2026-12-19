"""Message context actions, selection mode & in-chat search mixin."""

from __future__ import annotations

import threading
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from .. import i18n
from ..client import ShadApiError
from ..formatting import markdown_to_shad_metadata
from ..jalali import format_digits
from ..models import (
    chat_sort_key,
    extract_guid,
    get_object_display_name,
    infer_object_type,
)
from .helpers import plain_action_row
from .poll_dialogs import PollVotersDialog


class MessageActionsMixin:
    """Handles per-message context menus, polls, bulk selection, dialogs, and search."""

    def _on_message_context_action(
        self,
        msg: dict[str, Any],
        action: str,
        payload: Any = None,
    ) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        mid = str(msg.get("message_id") or "")

        if action == "reply":
            self._set_reply_target(msg)
            return

        if action == "copy":
            text = (msg.get("text") or "").strip()
            if text:
                display = Gdk.Display.get_default()
                if display is not None:
                    display.get_clipboard().set(text)
                    self.show_toast(i18n.tr("msg_copied_toast"))
            return

        if action == "copy_link":
            def worker() -> None:
                try:
                    res = self.client.get_message_share_url(guid, mid)
                    url = res.get("share_url") if res.get("has_share_url") else None
                    GLib.idle_add(self._copy_url_result, url)
                except Exception:
                    GLib.idle_add(self.show_toast, i18n.tr("msg_link_unavailable"))

            threading.Thread(target=worker, daemon=True).start()
            return

        if action == "download" and isinstance(payload, tuple):
            btn, picture = payload
            fi = msg.get("file_inline")
            if isinstance(fi, dict):
                self._on_download_media(fi, btn, picture)
            return

        if action == "open_external":
            fi = msg.get("file_inline")
            if isinstance(fi, dict):
                self._on_open_external_media(fi, None)
            return

        if action == "react" and isinstance(payload, dict):
            rid = str(payload.get("reaction_id") or "")
            act = str(payload.get("action") or "Add")

            def worker() -> None:
                try:
                    res = self.client.action_on_message_reaction(guid, mid, act, rid)
                    GLib.idle_add(self._on_reactions_updated, guid, mid, res.get("reactions"))
                except ShadApiError as exc:
                    GLib.idle_add(self._handle_api_error, exc)

            threading.Thread(target=worker, daemon=True).start()
            return

        if action == "vote_poll":
            poll_id = str((msg.get("poll") or {}).get("poll_id") or "")
            if poll_id and payload is not None:
                def worker() -> None:
                    try:
                        res = self.client.vote_poll(poll_id, payload)
                        GLib.idle_add(self._on_poll_voted, guid, mid, res.get("poll_status"))
                    except ShadApiError as exc:
                        GLib.idle_add(self._handle_api_error, exc)

                threading.Thread(target=worker, daemon=True).start()
            return

        if action == "refresh_poll":
            poll_id = str((msg.get("poll") or {}).get("poll_id") or "")
            if poll_id:
                def worker() -> None:
                    try:
                        res = self.client.get_poll_status(poll_id)
                        GLib.idle_add(self._on_poll_voted, guid, mid, res.get("poll_status"), True)
                    except ShadApiError as exc:
                        GLib.idle_add(self._handle_api_error, exc)

                threading.Thread(target=worker, daemon=True).start()
            return

        if action == "poll_voters":
            poll = msg.get("poll")
            if isinstance(poll, dict) and poll.get("poll_id"):
                dlg = PollVotersDialog(
                    poll=poll,
                    client=self.client,
                    abs_map=self.abs_map,
                    media_cache=self.media_cache,
                    texture_cache=self._texture_cache,
                    on_open_user=self._open_user_profile,
                )
                dlg.present(self)
            return

        if action in ("pin", "unpin"):
            api_act = "Unpin" if action == "unpin" else "Pin"

            def worker() -> None:
                try:
                    res = self.client.set_pin_message(guid, mid, api_act)
                    cu = res.get("chat_update")
                    if isinstance(cu, dict):
                        GLib.idle_add(self._apply_chat_updates, [cu])
                    else:
                        GLib.idle_add(self._refresh_all)
                except ShadApiError as exc:
                    GLib.idle_add(self._handle_api_error, exc)

            threading.Thread(target=worker, daemon=True).start()
            return

        if action == "seen_by":
            def worker() -> None:
                try:
                    res = self.client.get_group_message_read_participants(guid, mid)
                    GLib.idle_add(self._show_seen_by_dialog, res)
                except ShadApiError as exc:
                    GLib.idle_add(self._handle_api_error, exc)

            threading.Thread(target=worker, daemon=True).start()
            return

        if action == "edit":
            self._open_edit_message_dialog(guid, msg)
            return

        if action == "save_gif":
            if mid:
                def worker() -> None:
                    try:
                        self.client.add_to_my_gif_set(guid, mid)
                        GLib.idle_add(self.show_toast, i18n.tr("gif_saved_toast"))
                        GLib.idle_add(lambda: (self.sticker_popover.refresh(), False)[1])
                    except ShadApiError as exc:
                        GLib.idle_add(self._handle_api_error, exc)

                threading.Thread(target=worker, daemon=True).start()
            return

        if action == "select":
            if mid:
                self._selected_message_ids.add(mid)
                self._set_selection_mode(True)
            return

        if action == "bot_button" and isinstance(payload, dict):
            bid = str(payload.get("id") or "")
            btext = "/start" if bid == "start" else str(payload.get("button_text") or "")
            if bid and btext:
                def worker() -> None:
                    try:
                        self.client.send_message_api_call(
                            guid, mid, btext, aux_data={"button_id": bid}
                        )
                        GLib.idle_add(self.show_toast, i18n.tr("bot_action_sent"))
                    except ShadApiError as exc:
                        GLib.idle_add(self._handle_api_error, exc)

                threading.Thread(target=worker, daemon=True).start()
            return

        if action == "forward":
            self._open_forward_dialog(guid, [mid])
            return

        if action == "delete":
            self._confirm_delete_message(guid, msg)
            return

    def _on_bubble_link_activated(self, uri: str, msg: dict[str, Any]) -> bool:
        if uri.startswith("shad-mention:"):
            target = uri.split(":", 1)[1].strip()
            if target.startswith("@"):
                uname = target.lstrip("@")

                def worker() -> None:
                    try:
                        res = self.client.get_object_by_username(uname)
                        chat_obj = res.get("chat") if isinstance(res, dict) else None
                        g = str((chat_obj or {}).get("object_guid") or "")
                        if g and isinstance((chat_obj or {}).get("abs_object"), dict):
                            self.abs_map[g] = chat_obj["abs_object"]
                        if g:
                            GLib.idle_add(self._open_user_profile, g)
                    except Exception:
                        pass

                threading.Thread(target=worker, daemon=True).start()
            elif target:
                self._open_user_profile(target)
            return True

        if uri.startswith("shad-tag:"):
            tag_val = "#" + uri.split(":", 1)[1].strip()
            self.inchat_search_btn.set_active(True)
            self.inchat_search_entry.set_text(tag_val)
            self._run_inchat_server_search()
            return True

        guid = self.active_chat_guid
        mid = str(msg.get("message_id") or "")
        if guid and mid and uri.startswith(("http://", "https://")) and self.client.is_authenticated:
            threading.Thread(
                target=lambda: self._safe_click_url(guid, mid, uri),
                daemon=True,
            ).start()
        return False

    def _safe_click_url(self, guid: str, mid: str, uri: str) -> None:
        try:
            self.client.click_message_url(guid, mid, uri)
        except Exception:
            pass

    def _set_selection_mode(self, active: bool) -> None:
        self._selection_mode = bool(active)
        if not self._selection_mode:
            self._selected_message_ids.clear()
        self.select_bar.set_visible(self._selection_mode)
        self.select_count_lbl.set_text(
            i18n.tr("select_count", n=format_digits(len(self._selected_message_ids)))
        )
        for mid_key, bubble in self._message_widgets_by_id.items():
            bubble.set_selection_mode(self._selection_mode, mid_key in self._selected_message_ids)

    def _on_message_selection_toggled(self, mid: str, selected: bool) -> None:
        if selected:
            self._selected_message_ids.add(mid)
        else:
            self._selected_message_ids.discard(mid)
        self.select_count_lbl.set_text(
            i18n.tr("select_count", n=format_digits(len(self._selected_message_ids)))
        )

    def _bulk_forward_selected(self) -> None:
        guid = self.active_chat_guid
        mids = sorted(self._selected_message_ids)
        if guid and mids:
            self._open_forward_dialog(guid, mids)

    def _bulk_delete_selected(self) -> None:
        guid = self.active_chat_guid
        mids = sorted(self._selected_message_ids)
        if not guid or not mids:
            return
        conv = self.convs.get(guid) or {}
        msgs_map = conv.get("messages") or {}
        first_msg = msgs_map.get(mids[0]) or {"message_id": mids[0]}
        self._confirm_delete_message(guid, first_msg, message_ids=mids)

    def _copy_url_result(self, url: str | None) -> None:
        if not url:
            self.show_toast(i18n.tr("msg_link_unavailable"))
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(url)
            self.show_toast(i18n.tr("msg_copied_toast"))

    def _on_reactions_updated(self, guid: str, mid: str, reactions: Any) -> None:
        conv = self.convs.get(guid)
        if not conv or mid not in conv["messages"]:
            return
        new_reactions = reactions or []
        conv["messages"][mid]["reactions"] = new_reactions
        if guid == self.active_chat_guid:
            bubble = self._message_widgets_by_id.get(mid)
            if bubble is not None:
                bubble.update_reactions(new_reactions)
            else:
                self._render_messages(scroll_to_bottom=False)

    def _on_poll_voted(
        self,
        guid: str,
        mid: str,
        poll_status: Any,
        is_refresh: bool = False,
    ) -> None:
        conv = self.convs.get(guid)
        if not conv or mid not in conv["messages"]:
            return
        poll = conv["messages"][mid].get("poll")
        if isinstance(poll, dict) and isinstance(poll_status, dict):
            poll["poll_status"] = poll_status
        if guid == self.active_chat_guid:
            bubble = self._message_widgets_by_id.get(mid)
            if bubble is not None and isinstance(poll_status, dict):
                bubble.update_poll_status(poll_status)
            else:
                self._render_messages(scroll_to_bottom=False)
        self.show_toast(
            i18n.tr("poll_refreshed_toast" if is_refresh else "poll_voted_toast")
        )

    def _show_seen_by_dialog(self, res: dict[str, Any]) -> None:
        participants = res.get("read_participants") or res.get("participants") or []
        names: list[str] = []
        for p in participants:
            if isinstance(p, dict):
                g = extract_guid(p)
                names.append(get_object_display_name(self.abs_map.get(g) or p, g))
        body = "\n".join(names) if names else i18n.tr("msg_seen_by_empty")
        dlg = Adw.AlertDialog(heading=i18n.tr("msg_seen_by"), body=body)
        dlg.add_response("ok", i18n.tr("close_btn"))
        dlg.present(self)

    def _open_edit_message_dialog(self, guid: str, msg: dict[str, Any]) -> None:
        mid = str(msg.get("message_id") or "")
        entry = Gtk.Entry()
        entry.set_text(msg.get("text") or "")

        dlg = Adw.AlertDialog(heading=i18n.tr("msg_edit_title"))
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", i18n.tr("cancel_btn"))
        dlg.add_response("save", i18n.tr("save_btn"))
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")
        dlg.set_close_response("cancel")

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp != "save":
                return
            raw_text = entry.get_text().strip()
            if not raw_text:
                return
            clean_text, metadata = markdown_to_shad_metadata(raw_text)

            def worker() -> None:
                try:
                    res = self.client.edit_message(guid, mid, clean_text, metadata=metadata)
                    mu = res.get("message_update") or {
                        "action": "Edit",
                        "message_id": mid,
                        "message": {
                            **msg,
                            "text": clean_text,
                            **({"metadata": metadata} if metadata else {}),
                            "is_edited": True,
                        },
                    }
                    GLib.idle_add(self._apply_message_updates, guid, [mu], None)
                except ShadApiError as exc:
                    GLib.idle_add(self._handle_api_error, exc)

            threading.Thread(target=worker, daemon=True).start()

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _open_forward_dialog(self, from_guid: str, mids: str | list[str]) -> None:
        mid_list = [mids] if isinstance(mids, str) else list(mids)
        dlg = Adw.Dialog(title=i18n.tr("forward_title"), content_width=400, content_height=460)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        hint = Gtk.Label(label=i18n.tr("forward_choose_chat"), xalign=0.0)
        hint.add_css_class("dim-label")
        box.append(hint)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        listbox = Gtk.ListBox()
        listbox.add_css_class("boxed-list")

        sorted_chats = sorted(self.chats.values(), key=chat_sort_key, reverse=True)
        for chat in sorted_chats:
            to_guid = str(chat.get("object_guid") or "")
            if not to_guid:
                continue
            ao = chat.get("abs_object") or self.abs_map.get(to_guid)
            obj_type = infer_object_type(to_guid, ao)
            if obj_type == "Channel" and "SendMessages" not in (chat.get("access") or []):
                continue
            title = get_object_display_name(ao, to_guid, my_user_guid=self.client.my_user_guid)
            row = plain_action_row(title, activatable=True)
            row.add_prefix(Adw.Avatar(size=32, text=title, show_initials=True))
            row.connect(
                "activated",
                lambda *_r, dest=to_guid: (
                    dlg.close(),
                    self._do_forward(from_guid, dest, mid_list),
                ),
            )
            listbox.append(row)

        scroll.set_child(listbox)
        box.append(scroll)
        toolbar.set_content(box)
        dlg.set_child(toolbar)
        dlg.present(self)

    def _do_forward(self, from_guid: str, to_guid: str, mids: str | list[str]) -> None:
        mid_list = [mids] if isinstance(mids, str) else list(mids)

        def worker() -> None:
            try:
                res = self.client.forward_messages(from_guid, to_guid, mid_list)
                updates = res.get("message_updates") or []
                if updates:
                    GLib.idle_add(self._apply_message_updates, to_guid, updates, None)
                cu = res.get("chat_update")
                if isinstance(cu, dict):
                    GLib.idle_add(self._apply_chat_updates, [cu])
                GLib.idle_add(self._set_selection_mode, False)
                toast_msg = (
                    i18n.tr("msgs_forwarded_toast", n=format_digits(len(mid_list)))
                    if len(mid_list) > 1
                    else i18n.tr("forwarded_toast")
                )
                GLib.idle_add(self.show_toast, toast_msg)
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _confirm_delete_message(
        self,
        guid: str,
        msg: dict[str, Any],
        *,
        message_ids: list[str] | None = None,
    ) -> None:
        mid = str(msg.get("message_id") or "")
        mids = message_ids if message_ids else [mid]
        chat = self.chats.get(guid) or {}
        access = set(chat.get("access") or [])
        is_mine = str(msg.get("author_object_guid") or "") == self.client.my_user_guid
        obj_type = infer_object_type(guid, chat.get("abs_object") or self.abs_map.get(guid))
        can_global = (
            is_mine
            or "DeleteGlobalAllMessages" in access
            or (is_mine and "DeleteGlobalMyMessages" in access)
            or obj_type == "User"
        )

        dlg = Adw.AlertDialog(
            heading=i18n.tr("msg_delete"),
            body=i18n.tr("msg_delete_body"),
        )
        dlg.add_response("cancel", i18n.tr("cancel_btn"))
        dlg.add_response("local", i18n.tr("msg_delete_local"))
        if can_global:
            dlg.add_response("global", i18n.tr("msg_delete_global"))
            dlg.set_response_appearance("global", Adw.ResponseAppearance.DESTRUCTIVE)
        else:
            dlg.set_response_appearance("local", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp not in ("local", "global"):
                return
            del_type = "Global" if resp == "global" else "Local"

            def worker() -> None:
                try:
                    self.client.delete_messages(guid, mids, delete_type=del_type)
                    del_updates = [{"action": "Delete", "message_id": m} for m in mids]
                    GLib.idle_add(self._apply_message_updates, guid, del_updates, None)
                    GLib.idle_add(self._set_selection_mode, False)
                    if len(mids) > 1:
                        GLib.idle_add(
                            self.show_toast,
                            i18n.tr("msgs_deleted_toast", n=format_digits(len(mids))),
                        )
                except ShadApiError as exc:
                    GLib.idle_add(self._handle_api_error, exc)

            threading.Thread(target=worker, daemon=True).start()

        dlg.connect("response", on_resp)
        dlg.present(self)

    # ------------------------------------------------------------------
    # In-Chat Search Navigation
    # ------------------------------------------------------------------

    def _on_inchat_search_toggled(self, btn: Gtk.ToggleButton) -> None:
        active = btn.get_active()
        self.inchat_search_bar.set_search_mode(active)
        if active:
            self.inchat_search_entry.grab_focus()
        else:
            self._inchat_match_ids = []
            self._inchat_match_index = -1
            self.inchat_match_lbl.set_visible(False)
            self.inchat_prev_btn.set_visible(False)
            self.inchat_next_btn.set_visible(False)
            self.inchat_search_entry.set_text("")

    def _on_inchat_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self.chat_search_query = entry.get_text()
        self._render_messages(scroll_to_bottom=False)
        q = self.chat_search_query.strip()
        if not q or not self.active_chat_guid:
            self._inchat_match_ids = []
            self._inchat_match_index = -1
            self.inchat_match_lbl.set_visible(False)
            self.inchat_prev_btn.set_visible(False)
            self.inchat_next_btn.set_visible(False)
            return
        local_ids = list(self._message_widgets_by_id.keys())
        self._update_inchat_matches(local_ids)

    def _update_inchat_matches(self, ids: list[str]) -> None:
        self._inchat_match_ids = list(dict.fromkeys(str(i) for i in ids if i))
        self._inchat_match_ids.sort(
            key=lambda k: int(k) if k.lstrip("-").isdigit() else 0,
        )
        total = len(self._inchat_match_ids)
        if total > 0:
            self._inchat_match_index = total - 1
            self.inchat_match_lbl.set_text(
                i18n.tr(
                    "inchat_search_matches",
                    cur=format_digits(self._inchat_match_index + 1),
                    total=format_digits(total),
                )
            )
            self.inchat_match_lbl.set_visible(True)
            self.inchat_prev_btn.set_visible(total > 1)
            self.inchat_next_btn.set_visible(total > 1)
        else:
            self._inchat_match_index = -1
            self.inchat_match_lbl.set_visible(False)
            self.inchat_prev_btn.set_visible(False)
            self.inchat_next_btn.set_visible(False)

    def _step_inchat_match(self, delta: int) -> None:
        total = len(self._inchat_match_ids)
        if total <= 0:
            return
        self._inchat_match_index = (self._inchat_match_index + delta) % total
        self.inchat_match_lbl.set_text(
            i18n.tr(
                "inchat_search_matches",
                cur=format_digits(self._inchat_match_index + 1),
                total=format_digits(total),
            )
        )
        mid = self._inchat_match_ids[self._inchat_match_index]
        # Clear filter temporarily if target isn't in loaded window so jumping fetches/renders it cleanly
        if mid not in self._message_widgets_by_id and self.chat_search_query:
            self.chat_search_query = ""
        self._jump_to_message(mid)

    def _run_inchat_server_search(self) -> None:
        guid = self.active_chat_guid
        q = self.inchat_search_entry.get_text().strip()
        if not guid or not q or not self.client.is_authenticated:
            return
        stype = "Hashtag" if q.startswith("#") else "Text"
        clean_q = q.lstrip("#") if stype == "Hashtag" else q
        if not clean_q:
            return
        self.inchat_server_btn.set_sensitive(False)

        def worker() -> None:
            try:
                res = self.client.search_chat_messages(guid, clean_q, search_type=stype)
                mids = [str(m) for m in (res.get("message_ids") or []) if m]

                def done() -> bool:
                    self.inchat_server_btn.set_sensitive(True)
                    if guid != self.active_chat_guid:
                        return False
                    self._update_inchat_matches(mids)
                    if mids:
                        self.chat_search_query = ""
                        self._jump_to_message(self._inchat_match_ids[-1])
                    else:
                        self.show_toast(i18n.tr("global_search_empty"))
                    return False

                GLib.idle_add(done)
            except Exception:
                GLib.idle_add(lambda: (self.inchat_server_btn.set_sensitive(True), False)[1])

        threading.Thread(target=worker, daemon=True).start()
