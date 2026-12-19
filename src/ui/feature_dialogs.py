"""Modular Libadwaita dialogs & popovers for Contacts, Folders, Stickers, and Saved GIFs."""

from __future__ import annotations

import threading
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from .. import i18n
from ..client import ShadApiError, ShadClient
from ..models import (
    extract_guid,
    format_last_online,
    get_object_display_name,
    normalize_iran_phone,
)
from ..storage import MediaCache
from .helpers import (
    apply_avatar_from_descriptor as _apply_avatar_from_descriptor,
    plain_action_row,
    plain_toast,
)
from .media_viewer import infer_file_extension


def _safe_row(title: str, subtitle: str = "") -> Adw.ActionRow:
    return plain_action_row(title, subtitle)


class ContactsDialog(Adw.Dialog):
    """Contacts list with instant search, Saved Messages shortcut, Add & Delete Contact."""

    def __init__(
        self,
        *,
        client: ShadClient,
        media_cache: MediaCache,
        texture_cache: dict[str, Gdk.Texture],
        on_open_chat: Callable[[dict[str, Any]], None],
    ) -> None:
        super().__init__(
            title=i18n.tr("contacts_title"),
            content_width=430,
            content_height=540,
        )
        self.client = client
        self.media_cache = media_cache
        self.texture_cache = texture_cache
        self._on_open_chat = on_open_chat
        self._contacts: list[dict[str, Any]] = []
        self._next_start_id: str | None = None
        self._has_continue = False
        self._build_ui()
        self._load_contacts()

    def _show_toast(self, msg: str) -> None:
        self.toast_overlay.add_toast(plain_toast(msg))

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        tb = Adw.ToolbarView()

        header = Adw.HeaderBar()
        add_btn = Gtk.Button.new_from_icon_name("contact-new-symbolic")
        add_btn.set_tooltip_text(i18n.tr("contacts_add_btn"))
        add_btn.connect("clicked", lambda *_: self._open_add_contact_dialog())
        header.pack_end(add_btn)
        tb.add_top_bar(header)

        top_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        top_box.set_margin_top(8)
        top_box.set_margin_bottom(6)
        top_box.set_margin_start(12)
        top_box.set_margin_end(12)

        self._search_entry = Gtk.SearchEntry(placeholder_text=i18n.tr("contacts_search_placeholder"))
        self._search_entry.connect("search-changed", lambda *_: self._render_list())
        top_box.append(self._search_entry)

        if self.client.my_user_guid:
            saved_btn = Gtk.Button()
            saved_btn.add_css_class("flat")
            saved_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            saved_row.append(Gtk.Image.new_from_icon_name("user-bookmarks-symbolic"))
            saved_row.append(Gtk.Label(label=i18n.tr("saved_messages_title"), xalign=0.0))
            saved_btn.set_child(saved_row)
            saved_btn.connect(
                "clicked",
                lambda *_: (
                    self.close(),
                    self._on_open_chat(self.client.user or {"user_guid": self.client.my_user_guid}),
                ),
            )
            top_box.append(saved_btn)

        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)

        spin = Adw.Spinner()
        spin.set_halign(Gtk.Align.CENTER)
        spin.set_valign(Gtk.Align.CENTER)
        self._stack.add_named(spin, "loading")

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        list_wrap.set_margin_top(4)
        list_wrap.set_margin_bottom(12)
        list_wrap.set_margin_start(12)
        list_wrap.set_margin_end(12)

        self._listbox = Gtk.ListBox()
        self._listbox.add_css_class("boxed-list")
        self._listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self._listbox.connect("row-activated", self._on_row_activated)
        list_wrap.append(self._listbox)

        self._more_btn = Gtk.Button(label=i18n.tr("load_more_chats"))
        self._more_btn.set_visible(False)
        self._more_btn.connect("clicked", lambda *_: self._load_contacts(append=True))
        list_wrap.append(self._more_btn)

        scroll.set_child(list_wrap)
        self._stack.add_named(scroll, "list")
        self._stack.add_named(
            Adw.StatusPage(
                icon_name="avatar-default-symbolic",
                title=i18n.tr("contacts_empty"),
            ),
            "empty",
        )

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.append(top_box)
        outer.append(self._stack)
        tb.set_content(outer)
        self.toast_overlay.set_child(tb)
        self.set_child(self.toast_overlay)

    def _load_contacts(self, *, append: bool = False) -> None:
        if not append:
            self._stack.set_visible_child_name("loading")
        start_id = self._next_start_id if append else None

        def worker() -> None:
            try:
                res = self.client.get_contacts(start_id=start_id)
                users = [u for u in (res.get("users") or []) if isinstance(u, dict)]
                has_cont = bool(res.get("has_continue"))
                next_id = res.get("next_start_id")

                def done() -> bool:
                    if not append:
                        self._contacts.clear()
                    existing = {extract_guid(u) for u in self._contacts}
                    for u in users:
                        ug = extract_guid(u)
                        if ug and ug not in existing:
                            self._contacts.append(u)
                            existing.add(ug)
                    self._has_continue = has_cont
                    self._next_start_id = str(next_id) if next_id else None
                    self._more_btn.set_visible(self._has_continue and bool(self._next_start_id))
                    self._render_list()
                    return False

                GLib.idle_add(done)
            except Exception:
                GLib.idle_add(self._render_list)

        threading.Thread(target=worker, daemon=True).start()

    def _render_list(self) -> None:
        while child := self._listbox.get_first_child():
            self._listbox.remove(child)

        q = self._search_entry.get_text().strip().lower()
        shown = 0
        for u in self._contacts:
            ug = extract_guid(u)
            if not ug:
                continue
            name = get_object_display_name(u, ug, my_user_guid=self.client.my_user_guid)
            uname = str(u.get("username") or "").strip()
            phone = str(u.get("phone") or "").strip()
            hay = f"{name} {uname} {phone}".lower()
            if q and q not in hay:
                continue
            sub_parts = []
            if uname:
                sub_parts.append(f"@{uname}")
            online_s = format_last_online(u)
            if online_s:
                sub_parts.append(online_s)
            elif phone:
                sub_parts.append(phone)

            row = _safe_row(name, " · ".join(sub_parts))
            row.set_activatable(True)
            row._contact_obj = u  # type: ignore[attr-defined]
            av = Adw.Avatar(size=36, text=name, show_initials=True)
            _apply_avatar_from_descriptor(
                av,
                u.get("avatar_thumbnail"),
                client=self.client,
                media_cache=self.media_cache,
                texture_cache=self.texture_cache,
            )
            row.add_prefix(av)

            del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.add_css_class("circular")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.connect("clicked", lambda *_b, guid=ug: self._delete_contact(guid))
            row.add_suffix(del_btn)
            self._listbox.append(row)
            shown += 1

        self._stack.set_visible_child_name("list" if shown > 0 else "empty")

    def _on_row_activated(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        obj = getattr(row, "_contact_obj", None)
        if isinstance(obj, dict):
            self.close()
            self._on_open_chat(obj)

    def _delete_contact(self, user_guid: str) -> None:
        def worker() -> None:
            try:
                self.client.delete_contact(user_guid)

                def done() -> bool:
                    self._contacts = [u for u in self._contacts if extract_guid(u) != user_guid]
                    self._render_list()
                    self._show_toast(i18n.tr("contacts_deleted_toast"))
                    return False

                GLib.idle_add(done)
            except ShadApiError as exc:
                GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _open_add_contact_dialog(self) -> None:
        dlg = Adw.AlertDialog(heading=i18n.tr("contacts_add_btn"))
        grp = Adw.PreferencesGroup()
        fn_row = Adw.EntryRow(title=i18n.tr("prof_first_name"))
        ln_row = Adw.EntryRow(title=i18n.tr("prof_last_name"))
        ph_row = Adw.EntryRow(title=i18n.tr("contacts_phone_label"))
        grp.add(fn_row)
        grp.add(ln_row)
        grp.add(ph_row)
        dlg.set_extra_child(grp)
        dlg.add_response("cancel", i18n.tr("cancel_btn"))
        dlg.add_response("save", i18n.tr("save_btn"))
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")
        dlg.set_close_response("cancel")

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp != "save":
                return
            fn = fn_row.get_text().strip()
            ln = ln_row.get_text().strip()
            raw_phone = ph_row.get_text().strip()
            if not fn or not raw_phone:
                return
            try:
                phone = normalize_iran_phone(raw_phone)
            except ValueError:
                phone = raw_phone.lstrip("+")

            def worker() -> None:
                try:
                    res = self.client.add_address_book(fn, ln, phone)
                    user_obj = res.get("user")

                    def done() -> bool:
                        if isinstance(user_obj, dict):
                            ug = extract_guid(user_obj)
                            if ug and all(extract_guid(u) != ug for u in self._contacts):
                                self._contacts.insert(0, user_obj)
                        self._render_list()
                        self._show_toast(i18n.tr("contacts_added_toast"))
                        return False

                    GLib.idle_add(done)
                except ShadApiError as exc:
                    GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

            threading.Thread(target=worker, daemon=True).start()

        dlg.connect("response", on_resp)
        dlg.present(self)


class FoldersDialog(Adw.Dialog):
    """Manage custom Shad chat folders & add suggested folders."""

    _CHAT_TYPES: tuple[tuple[str, str], ...] = (
        ("Contacts", "folders_type_contacts"),
        ("NonConatcts", "folders_type_noncontacts"),
        ("Groups", "folders_type_groups"),
        ("Channels", "folders_type_channels"),
        ("Bots", "folders_type_bots"),
    )

    def __init__(
        self,
        *,
        client: ShadClient,
        folders: list[dict[str, Any]],
        on_folders_changed: Callable[[list[dict[str, Any]]], None],
    ) -> None:
        super().__init__(
            title=i18n.tr("folders_title"),
            content_width=430,
            content_height=540,
        )
        self.client = client
        self._folders = [dict(f) for f in folders if isinstance(f, dict)]
        self._suggested: list[dict[str, Any]] = []
        self._on_folders_changed = on_folders_changed
        self._build_ui()
        self._load_suggested()

    def _show_toast(self, msg: str) -> None:
        self.toast_overlay.add_toast(plain_toast(msg))

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        tb = Adw.ToolbarView()

        header = Adw.HeaderBar()
        add_btn = Gtk.Button.new_from_icon_name("folder-new-symbolic")
        add_btn.set_tooltip_text(i18n.tr("folders_create_title"))
        add_btn.connect("clicked", lambda *_: self._open_create_dialog())
        header.pack_end(add_btn)
        tb.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=410, tightening_threshold=280)
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(18)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        self._custom_group = Adw.PreferencesGroup(title=i18n.tr("folders_custom_group"))
        self._custom_rows: list[Gtk.Widget] = []
        box.append(self._custom_group)

        self._sugg_group = Adw.PreferencesGroup(title=i18n.tr("folders_suggested_group"))
        self._sugg_rows: list[Gtk.Widget] = []
        self._sugg_group.set_visible(False)
        box.append(self._sugg_group)

        clamp.set_child(box)
        scroll.set_child(clamp)
        tb.set_content(scroll)
        self.toast_overlay.set_child(tb)
        self.set_child(self.toast_overlay)
        self._render()

    def _clear_group(self, grp: Adw.PreferencesGroup, tracked: list[Gtk.Widget]) -> None:
        for w in tracked:
            grp.remove(w)
        tracked.clear()

    def _render(self) -> None:
        self._clear_group(self._custom_group, self._custom_rows)
        for f in self._folders:
            fid = str(f.get("folder_id") or "")
            name = str(f.get("name") or fid)
            if not fid or fid == "all_chats":
                continue
            inc = [str(t) for t in (f.get("include_chat_types") or [])]
            row = _safe_row(name, ", ".join(inc))
            row.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic"))
            del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.add_css_class("circular")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.connect("clicked", lambda *_b, folder_id=fid: self._delete_folder(folder_id))
            row.add_suffix(del_btn)
            self._custom_group.add(row)
            self._custom_rows.append(row)

        self._clear_group(self._sugg_group, self._sugg_rows)
        existing_ids = {str(f.get("folder_id") or "") for f in self._folders}
        shown_sugg = 0
        for sf in self._suggested:
            fid = str(sf.get("folder_id") or sf.get("suggestion_folder_id") or "")
            name = str(sf.get("name") or "")
            if not name or fid in existing_ids:
                continue
            inc = [str(t) for t in (sf.get("include_chat_types") or [])]
            row = _safe_row(name, ", ".join(inc))
            add_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
            add_btn.add_css_class("flat")
            add_btn.add_css_class("circular")
            add_btn.set_valign(Gtk.Align.CENTER)
            add_btn.connect(
                "clicked",
                lambda *_b, item=sf: self._create_folder(
                    str(item.get("name") or ""),
                    list(item.get("include_chat_types") or []),
                ),
            )
            row.add_suffix(add_btn)
            self._sugg_group.add(row)
            self._sugg_rows.append(row)
            shown_sugg += 1
        self._sugg_group.set_visible(shown_sugg > 0)

    def _load_suggested(self) -> None:
        def worker() -> None:
            try:
                res = self.client.get_suggested_folders()
                items = [
                    x
                    for x in (res.get("folders") or res.get("suggested_folders") or [])
                    if isinstance(x, dict)
                ]

                def done() -> bool:
                    self._suggested = items
                    self._render()
                    return False

                GLib.idle_add(done)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _create_folder(self, name: str, chat_types: list[str]) -> None:
        if not name.strip():
            return

        def worker() -> None:
            try:
                res = self.client.add_folder(name.strip(), include_chat_types=chat_types)
                folder = res.get("folder")
                if not isinstance(folder, dict):
                    folder = {
                        "folder_id": f"custom_{len(self._folders) + 1}",
                        "name": name.strip(),
                        "include_chat_types": chat_types,
                    }

                def done() -> bool:
                    self._folders.append(folder)
                    self._render()
                    self._on_folders_changed(list(self._folders))
                    self._show_toast(i18n.tr("folders_created_toast"))
                    return False

                GLib.idle_add(done)
            except ShadApiError as exc:
                GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _delete_folder(self, folder_id: str) -> None:
        def worker() -> None:
            try:
                self.client.delete_folder(folder_id)

                def done() -> bool:
                    self._folders = [f for f in self._folders if str(f.get("folder_id") or "") != folder_id]
                    self._render()
                    self._on_folders_changed(list(self._folders))
                    self._show_toast(i18n.tr("folders_deleted_toast"))
                    return False

                GLib.idle_add(done)
            except ShadApiError as exc:
                GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _open_create_dialog(self) -> None:
        dlg = Adw.AlertDialog(heading=i18n.tr("folders_create_title"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        grp = Adw.PreferencesGroup()
        name_row = Adw.EntryRow(title=i18n.tr("folders_name_label"))
        grp.add(name_row)
        box.append(grp)

        type_checks: dict[str, Gtk.CheckButton] = {}
        type_lbl = Gtk.Label(label=i18n.tr("folders_types_label"), xalign=0.0)
        type_lbl.add_css_class("heading")
        box.append(type_lbl)
        for api_type, tr_key in self._CHAT_TYPES:
            cb = Gtk.CheckButton(label=i18n.tr(tr_key))
            type_checks[api_type] = cb
            box.append(cb)

        dlg.set_extra_child(box)
        dlg.add_response("cancel", i18n.tr("cancel_btn"))
        dlg.add_response("create", i18n.tr("save_btn"))
        dlg.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("create")
        dlg.set_close_response("cancel")

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp != "create":
                return
            name = name_row.get_text().strip()
            selected = [k for k, cb in type_checks.items() if cb.get_active()]
            if name and selected:
                self._create_folder(name, selected)

        dlg.connect("response", on_resp)
        dlg.present(self)


class StickerGifPopover(Gtk.Popover):
    """Tabbed Stickers & Saved GIFs picker popover modeled on web.shad.ir."""

    def __init__(
        self,
        *,
        client: ShadClient,
        media_cache: MediaCache,
        texture_cache: dict[str, Gdk.Texture],
        on_send_sticker: Callable[[dict[str, Any]], None],
        on_send_gif: Callable[[dict[str, Any]], None],
    ) -> None:
        super().__init__()
        self.client = client
        self.media_cache = media_cache
        self.texture_cache = texture_cache
        self._on_send_sticker = on_send_sticker
        self._on_send_gif = on_send_gif
        self._loaded = False
        self._sticker_gen = 0

        self.set_size_request(310, 320)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        root.set_margin_top(8)
        root.set_margin_bottom(8)
        root.set_margin_start(8)
        root.set_margin_end(8)

        self._tabs = Adw.ToggleGroup()
        self._tabs.add(Adw.Toggle(name="stickers", label=i18n.tr("stickers_tab")))
        self._tabs.add(Adw.Toggle(name="gifs", label=i18n.tr("gifs_tab")))
        self._tabs.set_active_name("stickers")
        self._tabs.connect("notify::active-name", lambda *_: self._on_tab_changed())
        root.append(self._tabs)

        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)

        # Stickers tab
        st_scroll = Gtk.ScrolledWindow(vexpand=True)
        st_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._st_flow = Gtk.FlowBox()
        self._st_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._st_flow.set_min_children_per_line(4)
        self._st_flow.set_max_children_per_line(5)
        self._st_flow.set_row_spacing(6)
        self._st_flow.set_column_spacing(6)
        st_scroll.set_child(self._st_flow)
        self._stack.add_named(st_scroll, "stickers")

        # GIFs tab
        gif_scroll = Gtk.ScrolledWindow(vexpand=True)
        gif_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._gif_flow = Gtk.FlowBox()
        self._gif_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._gif_flow.set_min_children_per_line(2)
        self._gif_flow.set_max_children_per_line(3)
        self._gif_flow.set_row_spacing(6)
        self._gif_flow.set_column_spacing(6)
        gif_scroll.set_child(self._gif_flow)
        self._stack.add_named(gif_scroll, "gifs")

        root.append(self._stack)
        self.set_child(root)

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self._loaded = True
            self.refresh()

    def refresh(self) -> None:
        self._load_stickers()
        self._load_gifs()

    def _on_tab_changed(self) -> None:
        name = self._tabs.get_active_name() or "stickers"
        self._stack.set_visible_child_name(name)

    @staticmethod
    def _extract_set_stickers(set_obj: dict[str, Any]) -> list[dict[str, Any]]:
        for key in ("stickers", "top_stickers"):
            items = set_obj.get(key)
            if isinstance(items, list) and items:
                return [st for st in items if isinstance(st, dict)]
        return []

    def _sticker_priority(self, st: dict[str, Any]) -> int:
        sfile = st.get("file") if isinstance(st.get("file"), dict) else None
        if not sfile or not sfile.get("file_id"):
            return 1
        fid = str(sfile.get("file_id") or "")
        desc = {**sfile, "type": "Image"}
        ext = infer_file_extension(desc)
        if sfile.get("thumb_inline") or self.media_cache.path_for(fid, ext).exists():
            return 0
        # Legacy < 11-digit Shad sticker IDs mostly return HTTP 500 error3; prefer modern sets first.
        return 0 if len(fid) >= 11 else 2

    def _load_stickers(self) -> None:
        self._sticker_gen += 1
        gen = self._sticker_gen

        def worker() -> None:
            my_stickers: list[dict[str, Any]] = []
            try:
                my_sets = self.client.get_my_sticker_sets()
                sets_list = [s for s in (my_sets.get("sticker_sets") or []) if isinstance(s, dict)]
                set_ids = [str(s.get("sticker_set_id") or "") for s in sets_list if s.get("sticker_set_id")]
                if set_ids:
                    try:
                        det = self.client.get_stickers_by_set_ids(set_ids[:8])
                        my_stickers.extend(st for st in (det.get("stickers") or []) if isinstance(st, dict))
                    except Exception:
                        pass
                if not my_stickers and sets_list:
                    for s in sets_list[:6]:
                        my_stickers.extend(self._extract_set_stickers(s))
            except Exception:
                pass

            trend_stickers: list[dict[str, Any]] = []
            try:
                trend = self.client.get_trend_sticker_sets()
                for s in (trend.get("sticker_sets") or [])[:12]:
                    if not isinstance(s, dict):
                        continue
                    items = self._extract_set_stickers(s)
                    if not items and s.get("sticker_set_id"):
                        try:
                            one = self.client.get_sticker_set_by_id(str(s["sticker_set_id"]))
                            items = [st for st in (one.get("stickers") or []) if isinstance(st, dict)]
                        except Exception:
                            items = []
                    trend_stickers.extend(items)
            except Exception:
                pass

            deduped: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            for idx, st in enumerate(my_stickers + trend_stickers):
                sid = str(st.get("sticker_id") or "")
                sfile = st.get("file") if isinstance(st.get("file"), dict) else {}
                fid = str(sfile.get("file_id") or "")
                key = (sid, fid) if (sid or fid) else (f"idx:{idx}", "")
                if key in seen:
                    continue
                seen.add(key)
                deduped.append(st)

            stickers = sorted(deduped, key=self._sticker_priority)[:48]
            GLib.idle_add(self._populate_stickers, stickers, gen)

        threading.Thread(target=worker, daemon=True).start()

    def _populate_stickers(self, stickers: list[dict[str, Any]], gen: int) -> bool:
        if gen != self._sticker_gen:
            return False
        while child := self._st_flow.get_first_child():
            self._st_flow.remove(child)
        if not stickers:
            self._loaded = False
            lbl = Gtk.Label(label=i18n.tr("stickers_empty"))
            lbl.add_css_class("dim-label")
            self._st_flow.append(lbl)
            return False

        state: dict[str, Any] = {"ok": 0, "failed": []}

        def on_ok(stack: Gtk.Stack) -> None:
            if gen != self._sticker_gen:
                return
            stack.set_visible_child_name("pic")
            state["ok"] += 1
            if state["ok"] == 1 and state["failed"]:
                for child in state["failed"]:
                    child.set_visible(False)
                state["failed"].clear()

        def on_fail(btn_ref: Gtk.Button) -> None:
            if gen != self._sticker_gen:
                return
            target = btn_ref.get_parent() if isinstance(btn_ref.get_parent(), Gtk.FlowBoxChild) else btn_ref
            if target is None:
                return
            if state["ok"] > 0:
                target.set_visible(False)
            else:
                state["failed"].append(target)

        for st in stickers:
            emoji = str(st.get("emoji_character") or "🧩")
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.set_size_request(60, 60)
            sfile = st.get("file") if isinstance(st.get("file"), dict) else None
            if sfile and sfile.get("file_id"):
                stack = Gtk.Stack()
                emoji_lbl = Gtk.Label(label=emoji)
                pic = Gtk.Picture()
                pic.set_size_request(52, 52)
                pic.set_content_fit(Gtk.ContentFit.CONTAIN)
                stack.add_named(emoji_lbl, "emoji")
                stack.add_named(pic, "pic")
                stack.set_visible_child_name("emoji")
                btn.set_child(stack)
                btn.connect("clicked", lambda *_b, item=st: (self.popdown(), self._on_send_sticker(item)))
                self._st_flow.append(btn)
                self._load_thumb_into_picture(
                    pic,
                    {**sfile, "type": "Image"},
                    on_loaded=lambda sk=stack: on_ok(sk),
                    on_failed=lambda b=btn: on_fail(b),
                )
            else:
                btn.set_label(emoji)
                btn.connect("clicked", lambda *_b, item=st: (self.popdown(), self._on_send_sticker(item)))
                self._st_flow.append(btn)
        return False

    def _load_gifs(self) -> None:
        def worker() -> None:
            gifs: list[dict[str, Any]] = []
            try:
                res = self.client.get_my_gif_set()
                gifs = [g for g in (res.get("gifs") or []) if isinstance(g, dict)]
            except Exception:
                pass
            GLib.idle_add(self._populate_gifs, gifs[:36])

        threading.Thread(target=worker, daemon=True).start()

    def _populate_gifs(self, gifs: list[dict[str, Any]]) -> bool:
        while child := self._gif_flow.get_first_child():
            self._gif_flow.remove(child)
        if not gifs:
            lbl = Gtk.Label(label=i18n.tr("gifs_empty"))
            lbl.add_css_class("dim-label")
            self._gif_flow.append(lbl)
            return False

        for gf in gifs:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.set_size_request(86, 72)
            pic = Gtk.Picture()
            pic.set_size_request(80, 66)
            pic.set_content_fit(Gtk.ContentFit.COVER)
            btn.set_child(pic)
            self._load_thumb_into_picture(pic, gf)
            btn.connect("clicked", lambda *_b, item=gf: (self.popdown(), self._on_send_gif(item)))
            self._gif_flow.append(btn)
        return False

    def _load_thumb_into_picture(
        self,
        pic: Gtk.Picture,
        desc: dict[str, Any],
        *,
        on_loaded: Callable[[], None] | None = None,
        on_failed: Callable[[], None] | None = None,
    ) -> None:
        fid = str(desc.get("file_id") or "")
        if not fid:
            if on_failed is not None:
                on_failed()
            return
        cache_key = f"picker:{fid}"
        if cache_key in self.texture_cache:
            pic.set_paintable(self.texture_cache[cache_key])
            if on_loaded is not None:
                on_loaded()
            return
        thumb_b64 = desc.get("thumb_inline")
        if isinstance(thumb_b64, str) and thumb_b64:
            try:
                import base64

                raw = base64.b64decode(thumb_b64.split(",", 1)[-1])
                tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(raw))
                self.texture_cache[cache_key] = tex
                pic.set_paintable(tex)
                if on_loaded is not None:
                    on_loaded()
                return
            except Exception:
                pass
        ext = infer_file_extension(desc) or "bin"
        cached = self.media_cache.get(fid, ext)
        if cached:
            try:
                tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(cached))
                self.texture_cache[cache_key] = tex
                pic.set_paintable(tex)
                if on_loaded is not None:
                    on_loaded()
                return
            except Exception:
                pass
        if desc.get("dc_id") is None or not desc.get("access_hash_rec"):
            if on_failed is not None:
                on_failed()
            return

        def worker() -> None:
            try:
                data = self.client.download_file(desc)
                self.media_cache.put(fid, data, ext)

                def apply() -> bool:
                    try:
                        tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
                        self.texture_cache[cache_key] = tex
                        pic.set_paintable(tex)
                        if on_loaded is not None:
                            on_loaded()
                    except Exception:
                        if on_failed is not None:
                            on_failed()
                    return False

                GLib.idle_add(apply)
            except Exception:
                if on_failed is not None:
                    GLib.idle_add(on_failed)

        threading.Thread(target=worker, daemon=True).start()
