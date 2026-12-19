"""Unified Libadwaita Chat / User / Group / Channel profile & shared media dialog."""

from __future__ import annotations

import threading
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from .. import i18n
from ..client import ShadApiError, ShadClient
from ..jalali import format_digits
from ..models import (
    extract_guid,
    format_file_size,
    format_last_online,
    get_object_display_name,
    infer_object_type,
)
from ..storage import MediaCache
from .helpers import (
    apply_avatar_from_descriptor,
    make_copyable_row,
    plain_action_row,
    plain_toast,
)


class ChatProfileDialog(Adw.Dialog):
    """Unified rich profile/info dialog for Users, Groups, and Channels."""

    def __init__(
        self,
        *,
        guid: str,
        chat: dict[str, Any] | None,
        abs_map: dict[str, dict[str, Any]],
        client: ShadClient,
        media_cache: MediaCache,
        texture_cache: dict[str, Gdk.Texture],
        on_download_media: Callable[[dict[str, Any], Gtk.Button, Gtk.Picture | None], None],
        on_open_external: Callable[[dict[str, Any], Gtk.Button | None], None] | None = None,
        on_chat_action: Callable[[dict[str, Any], str], None] | None = None,
        on_open_chat: Callable[[str], None] | None = None,
        allow_send_message: bool = False,
    ) -> None:
        self.guid = guid
        self.chat: dict[str, Any] = dict(chat or {"object_guid": guid})
        self.abs_map = abs_map
        self.client = client
        self.media_cache = media_cache
        self.texture_cache = texture_cache
        self._on_download_media = on_download_media
        self._on_open_external = on_open_external
        self._on_chat_action = on_chat_action
        self._on_open_chat = on_open_chat
        self._allow_send_message = allow_send_message

        abs_obj = self.chat.get("abs_object") or abs_map.get(guid) or {}
        self.obj_type = infer_object_type(guid, abs_obj)
        self._entity_info: dict[str, Any] = dict(abs_obj)
        self._online_count: int | None = None
        self._join_link: str = str(abs_obj.get("join_link") or "")

        super().__init__(
            title=i18n.tr("chat_info_heading"),
            content_width=470,
            content_height=560,
        )
        self._build_ui()
        self._load_fresh_info()

    def _show_toast(self, msg: str) -> None:
        self.toast_overlay.add_toast(plain_toast(msg))

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(6)
        root.set_margin_bottom(12)
        root.set_margin_start(12)
        root.set_margin_end(12)

        tabs = Adw.ToggleGroup()
        tabs.set_homogeneous(False)
        tab_defs: list[tuple[str, str]] = [("info", i18n.tr("tab_info"))]
        if self.obj_type == "User" and self.guid != self.client.my_user_guid:
            tab_defs.append(("common_groups", i18n.tr("tab_common_groups")))
        elif self.obj_type == "Group" or (
            self.obj_type == "Channel" and "ViewMembers" in (self.chat.get("access") or [])
        ):
            tab_defs.append(("members", i18n.tr("tab_members")))
        if self.obj_type == "Channel":
            tab_defs.append(("related", i18n.tr("tab_related")))
        tab_defs.extend(
            [
                ("Media", i18n.tr("tab_media")),
                ("File", i18n.tr("tab_files")),
                ("Voice", i18n.tr("tab_voice")),
                ("Music", i18n.tr("tab_music")),
                ("Gif", i18n.tr("tab_gifs")),
            ]
        )
        for tname, tlabel in tab_defs:
            tabs.add(Adw.Toggle(name=tname, label=tlabel))
        tabs.set_active_name("info")

        tab_scroll = Gtk.ScrolledWindow()
        tab_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        tab_scroll.set_child(tabs)
        root.append(tab_scroll)

        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)

        info_scroll = Gtk.ScrolledWindow(vexpand=True)
        info_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        info_clamp = Adw.Clamp(maximum_size=430, tightening_threshold=280)
        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        info_box.set_margin_top(8)
        info_box.set_margin_bottom(16)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hero.set_halign(Gtk.Align.CENTER)
        self._avatar = Adw.Avatar(size=92, show_initials=True)
        hero.append(self._avatar)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title_row.set_halign(Gtk.Align.CENTER)
        self._title_lbl = Gtk.Label()
        self._title_lbl.add_css_class("title-2")
        self._title_lbl.set_wrap(True)
        self._title_lbl.set_justify(Gtk.Justification.CENTER)
        title_row.append(self._title_lbl)

        self._verified_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self._verified_icon.add_css_class("accent")
        self._verified_icon.set_visible(False)
        title_row.append(self._verified_icon)
        hero.append(title_row)

        self._subtitle_lbl = Gtk.Label()
        self._subtitle_lbl.add_css_class("dim-label")
        self._subtitle_lbl.set_justify(Gtk.Justification.CENTER)
        hero.append(self._subtitle_lbl)

        self._actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._actions_box.set_halign(Gtk.Align.CENTER)
        hero.append(self._actions_box)
        info_box.append(hero)

        self._details_group = Adw.PreferencesGroup(title=i18n.tr("prof_info_section"))
        self._details_rows: list[Gtk.Widget] = []
        info_box.append(self._details_group)

        info_clamp.set_child(info_box)
        info_scroll.set_child(info_clamp)
        self._stack.add_named(info_scroll, "info")

        list_box_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._member_search = Gtk.SearchEntry(placeholder_text=i18n.tr("search_members_placeholder"))
        self._member_search.set_visible(False)
        self._member_search.connect("search-changed", lambda *_: self._load_members_tab())
        list_box_wrap.append(self._member_search)

        list_scroll = Gtk.ScrolledWindow(vexpand=True)
        list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._list_box = Gtk.ListBox()
        self._list_box.add_css_class("boxed-list")
        list_scroll.set_child(self._list_box)
        list_box_wrap.append(list_scroll)
        self._stack.add_named(list_box_wrap, "list")

        spin = Adw.Spinner()
        spin.set_halign(Gtk.Align.CENTER)
        spin.set_valign(Gtk.Align.CENTER)
        self._stack.add_named(spin, "loading")

        root.append(self._stack)
        toolbar.set_content(root)
        self.toast_overlay.set_child(toolbar)
        self.set_child(self.toast_overlay)

        tabs.connect("notify::active-name", self._on_tab_changed)
        self._render_overview()

    def _clear_details(self) -> None:
        for w in self._details_rows:
            self._details_group.remove(w)
        self._details_rows.clear()
        while child := self._actions_box.get_first_child():
            self._actions_box.remove(child)

    def _render_overview(self) -> None:
        info = self._entity_info
        chat = self.chat
        title = get_object_display_name(
            info, self.guid, my_user_guid=self.client.my_user_guid
        )
        self._avatar.set_text(title)
        apply_avatar_from_descriptor(
            self._avatar,
            info.get("avatar_thumbnail"),
            client=self.client,
            media_cache=self.media_cache,
            texture_cache=self.texture_cache,
        )
        self._title_lbl.set_text(title)
        self._verified_icon.set_visible(bool(info.get("is_verified")))

        if self.obj_type == "User":
            sub = format_last_online(info) or i18n.tr("type_User")
        elif self.obj_type == "Group":
            cnt = info.get("count_members") or chat.get("count_members")
            if cnt and self._online_count is not None:
                sub = i18n.tr(
                    "prof_online_count",
                    members=format_digits(cnt),
                    online=format_digits(self._online_count),
                )
            elif cnt:
                sub = i18n.tr("members_count", n=format_digits(cnt))
            else:
                sub = i18n.tr("type_Group")
        elif self.obj_type == "Channel":
            cnt = info.get("count_members") or chat.get("count_members")
            sub = (
                i18n.tr("prof_subscribers_count", n=format_digits(cnt))
                if cnt
                else i18n.tr("type_Channel")
            )
        else:
            sub = i18n.tr(f"type_{self.obj_type}") if self.obj_type in ("Bot", "Service") else self.obj_type
        self._subtitle_lbl.set_text(sub)

        self._clear_details()

        if self._allow_send_message and self._on_open_chat is not None and self.obj_type == "User":
            send_btn = Gtk.Button()
            send_btn.add_css_class("pill")
            send_btn.add_css_class("suggested-action")
            send_btn.set_child(
                Adw.ButtonContent(icon_name="mail-send-symbolic", label=i18n.tr("prof_send_message"))
            )
            send_btn.connect(
                "clicked",
                lambda *_: (self.close(), self._on_open_chat(self.guid)),  # type: ignore[misc]
            )
            self._actions_box.append(send_btn)

        if self._on_chat_action is not None and not (
            self.obj_type == "User" and self.guid == self.client.my_user_guid
        ):
            is_mute = bool(chat.get("is_mute"))
            mute_btn = Gtk.Button()
            mute_btn.add_css_class("pill")
            mute_btn.set_child(
                Adw.ButtonContent(
                    icon_name="audio-volume-high-symbolic" if is_mute else "audio-volume-muted-symbolic",
                    label=i18n.tr("ctx_unmute") if is_mute else i18n.tr("ctx_mute"),
                )
            )
            mute_btn.connect("clicked", lambda *_: self._toggle_mute())
            self._actions_box.append(mute_btn)

            is_pinned = bool(chat.get("is_pinned"))
            pin_btn = Gtk.Button()
            pin_btn.add_css_class("pill")
            pin_btn.set_child(
                Adw.ButtonContent(
                    icon_name="view-pin-symbolic",
                    label=i18n.tr("ctx_unpin") if is_pinned else i18n.tr("ctx_pin"),
                )
            )
            pin_btn.connect("clicked", lambda *_: self._toggle_pin())
            self._actions_box.append(pin_btn)

        if self.obj_type == "User" and self.guid != self.client.my_user_guid and self._on_chat_action is not None:
            is_blocked = bool(chat.get("is_blocked") or info.get("is_blocked"))
            blk_btn = Gtk.Button()
            blk_btn.add_css_class("pill")
            if not is_blocked:
                blk_btn.add_css_class("destructive-action")
            blk_btn.set_child(
                Adw.ButtonContent(
                    icon_name="action-unavailable-symbolic",
                    label=i18n.tr("prof_unblock_user") if is_blocked else i18n.tr("prof_block_user"),
                )
            )
            blk_btn.connect("clicked", lambda *_: self._toggle_block())
            self._actions_box.append(blk_btn)

        bio = (info.get("bio") or info.get("description") or "").strip()
        if bio:
            lbl_key = "prof_bio" if self.obj_type == "User" else "prof_description"
            r_bio = make_copyable_row(i18n.tr(lbl_key), bio, self._show_toast)
            self._details_group.add(r_bio)
            self._details_rows.append(r_bio)

        uname = (info.get("username") or "").strip()
        if uname:
            r_u = make_copyable_row(i18n.tr("prof_username"), f"@{uname}", self._show_toast)
            self._details_group.add(r_u)
            self._details_rows.append(r_u)

        phone = (info.get("phone") or "").strip()
        if phone:
            fmt_phone = phone if phone.startswith("+") else f"+{phone}"
            r_p = make_copyable_row(i18n.tr("prof_phone"), fmt_phone, self._show_toast)
            self._details_group.add(r_p)
            self._details_rows.append(r_p)

        link = (self._join_link or info.get("join_link") or "").strip()
        if link:
            r_link = make_copyable_row(i18n.tr("prof_invite_link"), link, self._show_toast)
            self._details_group.add(r_link)
            self._details_rows.append(r_link)

        if "count_unseen" in chat:
            r_meta = plain_action_row(
                i18n.tr("prof_unread_count"),
                format_digits(int(chat.get("count_unseen") or 0)),
            )
            r_meta.add_css_class("property")
            self._details_group.add(r_meta)
            self._details_rows.append(r_meta)

        r_guid = make_copyable_row(i18n.tr("prof_guid"), self.guid, self._show_toast)
        self._details_group.add(r_guid)
        self._details_rows.append(r_guid)

    def _toggle_mute(self) -> None:
        if self._on_chat_action is None:
            return
        act = "unmute" if self.chat.get("is_mute") else "mute"
        self.chat["is_mute"] = not bool(self.chat.get("is_mute"))
        self._on_chat_action(self.chat, act)
        self._render_overview()

    def _toggle_pin(self) -> None:
        if self._on_chat_action is None:
            return
        act = "unpin" if self.chat.get("is_pinned") else "pin"
        self.chat["is_pinned"] = not bool(self.chat.get("is_pinned"))
        self._on_chat_action(self.chat, act)
        self._render_overview()

    def _toggle_block(self) -> None:
        is_blocked = bool(self.chat.get("is_blocked"))
        api_act = "Unblock" if is_blocked else "Block"

        def worker() -> None:
            try:
                self.client.set_block_user(self.guid, action=api_act)
                self.chat["is_blocked"] = not is_blocked
                GLib.idle_add(self._render_overview)
            except ShadApiError as exc:
                GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _load_fresh_info(self) -> None:
        if not self.client.is_authenticated:
            return

        def worker() -> None:
            entity: dict[str, Any] = {}
            fresh_chat: dict[str, Any] | None = None
            online_cnt: int | None = None
            join_link = ""

            try:
                if self.obj_type == "Group":
                    res = self.client.get_group_info(self.guid)
                    if isinstance(res.get("group"), dict):
                        entity = res["group"]
                    if isinstance(res.get("chat"), dict):
                        fresh_chat = res["chat"]
                    try:
                        oc = self.client.get_group_online_count(self.guid)
                        if "online_count" in oc:
                            online_cnt = int(oc["online_count"])
                    except Exception:
                        pass
                    try:
                        lnk = self.client.get_group_link(self.guid)
                        join_link = str(lnk.get("join_link") or "")
                    except Exception:
                        pass
                elif self.obj_type == "Channel":
                    res = self.client.get_channel_info(self.guid)
                    if isinstance(res.get("channel"), dict):
                        entity = res["channel"]
                    if isinstance(res.get("chat"), dict):
                        fresh_chat = res["chat"]
                    join_link = str(entity.get("join_link") or "")
                    if not join_link:
                        try:
                            lnk = self.client.get_channel_link(self.guid)
                            join_link = str(lnk.get("join_link") or "")
                        except Exception:
                            pass
                else:
                    res = self.client.get_user_info(self.guid)
                    if isinstance(res.get("user"), dict):
                        entity = res["user"]
                    if isinstance(res.get("chat"), dict):
                        fresh_chat = res["chat"]
            except Exception:
                return

            def apply() -> bool:
                if entity:
                    self._entity_info.update(entity)
                    self.abs_map[self.guid] = {**self.abs_map.get(self.guid, {}), **entity}
                if fresh_chat:
                    self.chat.update(fresh_chat)
                if online_cnt is not None:
                    self._online_count = online_cnt
                if join_link:
                    self._join_link = join_link
                self._render_overview()
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, daemon=True).start()

    def _clear_list(self) -> None:
        while child := self._list_box.get_first_child():
            self._list_box.remove(child)

    def _on_tab_changed(self, grp: Adw.ToggleGroup, _p: Any) -> None:
        active = grp.get_active_name() or "info"
        if active == "info":
            self._stack.set_visible_child_name("info")
            return
        self._member_search.set_visible(active == "members")
        self._stack.set_visible_child_name("loading")
        self._clear_list()

        if active == "members":
            self._load_members_tab()
        elif active == "common_groups":
            self._load_common_groups_tab()
        elif active == "related":
            self._load_related_tab()
        else:
            self._load_shared_media_tab(active)

    def _load_members_tab(self) -> None:
        q = self._member_search.get_text().strip()
        self._stack.set_visible_child_name("loading")
        self._clear_list()

        def worker() -> None:
            try:
                if self.obj_type == "Channel":
                    res = self.client.get_channel_all_members(self.guid, search_text=q)
                else:
                    res = self.client.get_group_all_members(self.guid, search_text=q)
                members = list(res.get("in_chat_members") or [])
            except Exception:
                members = []
            GLib.idle_add(self._populate_members, members)

        threading.Thread(target=worker, daemon=True).start()

    def _populate_members(self, members: list[dict[str, Any]]) -> None:
        if not members:
            self._list_box.append(plain_action_row(i18n.tr("no_shared_items")))
        else:
            for m in members:
                mg = extract_guid(m)
                if mg:
                    self.abs_map[mg] = {**self.abs_map.get(mg, {}), **m}
                name = get_object_display_name(m, mg)
                status = format_last_online(m)
                join_type = str(m.get("join_type") or "")
                role_txt = i18n.tr(f"role_{join_type}") if join_type in ("Creator", "Admin") else ""
                sub_parts = [p for p in (role_txt, status) if p]
                row = plain_action_row(name, " · ".join(sub_parts), activatable=bool(mg))
                av = Adw.Avatar(size=36, text=name, show_initials=True)
                apply_avatar_from_descriptor(
                    av,
                    m.get("avatar_thumbnail"),
                    client=self.client,
                    media_cache=self.media_cache,
                    texture_cache=self.texture_cache,
                )
                row.add_prefix(av)
                if mg:
                    row.connect("activated", lambda *_r, u_guid=mg, obj=m: self._open_subprofile(u_guid, obj))
                self._list_box.append(row)
        self._stack.set_visible_child_name("list")

    def _load_common_groups_tab(self) -> None:
        def worker() -> None:
            try:
                res = self.client.get_common_groups(self.guid)
                groups = list(res.get("abs_groups") or [])
            except Exception:
                groups = []
            GLib.idle_add(self._populate_objects_list, groups)

        threading.Thread(target=worker, daemon=True).start()

    def _load_related_tab(self) -> None:
        def worker() -> None:
            try:
                res = self.client.get_related_objects(self.guid)
                objs = list(res.get("related_objects") or [])
            except Exception:
                objs = []
            GLib.idle_add(self._populate_objects_list, objs)

        threading.Thread(target=worker, daemon=True).start()

    def _populate_objects_list(self, items: list[dict[str, Any]]) -> None:
        if not items:
            self._list_box.append(plain_action_row(i18n.tr("no_shared_items")))
        else:
            for item in items:
                ao = item.get("abs_object") if isinstance(item.get("abs_object"), dict) else item
                g = extract_guid(ao) or str(item.get("object_guid") or "")
                if g and isinstance(ao, dict):
                    self.abs_map[g] = ao
                name = get_object_display_name(ao, g)
                cnt = ao.get("count_members") if isinstance(ao, dict) else None
                sub = i18n.tr("members_count", n=format_digits(cnt)) if cnt else ""
                row = plain_action_row(name, sub, activatable=bool(g and self._on_open_chat))
                av = Adw.Avatar(size=36, text=name, show_initials=True)
                if isinstance(ao, dict):
                    apply_avatar_from_descriptor(
                        av,
                        ao.get("avatar_thumbnail"),
                        client=self.client,
                        media_cache=self.media_cache,
                        texture_cache=self.texture_cache,
                    )
                row.add_prefix(av)
                if g and self._on_open_chat is not None:
                    row.connect("activated", lambda *_r, target=g: (self.close(), self._on_open_chat(target)))  # type: ignore[misc]
                self._list_box.append(row)
        self._stack.set_visible_child_name("list")

    def _load_shared_media_tab(self, filter_type: str) -> None:
        def worker() -> None:
            try:
                lm = self.chat.get("last_message_id")
                res = self.client.get_messages(
                    self.guid,
                    sort="FromMax",
                    max_id=(int(str(lm)) + 1) if lm else None,
                    filter_type=filter_type,
                    limit=30,
                )
                msgs = list(res.get("messages") or [])
            except Exception:
                msgs = []
            GLib.idle_add(self._populate_shared_media, msgs)

        threading.Thread(target=worker, daemon=True).start()

    def _populate_shared_media(self, msgs: list[dict[str, Any]]) -> None:
        if not msgs:
            self._list_box.append(plain_action_row(i18n.tr("no_shared_items")))
        else:
            for m in msgs:
                fi = m.get("file_inline")
                if not isinstance(fi, dict):
                    continue
                fname = (fi.get("file_name") or "").strip() or i18n.tr("file_type_File")
                fsize = format_file_size(fi.get("size"))
                row = plain_action_row(fname, fsize)
                dl = Gtk.Button(label=i18n.tr("download"))
                dl.add_css_class("flat")
                dl.set_valign(Gtk.Align.CENTER)
                dl.connect("clicked", lambda b, item=fi: self._on_download_media(item, b, None))
                row.add_suffix(dl)
                if self._on_open_external is not None:
                    ext = Gtk.Button.new_from_icon_name("document-open-symbolic")
                    ext.add_css_class("flat")
                    ext.add_css_class("circular")
                    ext.set_valign(Gtk.Align.CENTER)
                    ext.set_tooltip_text(i18n.tr("open_external_tooltip"))
                    ext.connect("clicked", lambda b, item=fi: self._on_open_external(item, b))  # type: ignore[misc]
                    row.add_suffix(ext)
                self._list_box.append(row)
        self._stack.set_visible_child_name("list")

    def _open_subprofile(self, user_guid: str, member_obj: dict[str, Any]) -> None:
        sub_dlg = ChatProfileDialog(
            guid=user_guid,
            chat={"object_guid": user_guid, "abs_object": member_obj},
            abs_map=self.abs_map,
            client=self.client,
            media_cache=self.media_cache,
            texture_cache=self.texture_cache,
            on_download_media=self._on_download_media,
            on_open_external=self._on_open_external,
            on_chat_action=self._on_chat_action,
            on_open_chat=self._on_open_chat,
            allow_send_message=True,
        )
        sub_dlg.present(self)
