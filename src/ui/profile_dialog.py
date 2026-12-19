"""Libadwaita profile & info dialogs for Own Account, Contacts/Users, Groups, and Channels."""

from __future__ import annotations

import re
import threading
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import i18n
from ..client import ShadApiError, ShadClient
from ..jalali import format_digits
from ..models import extract_guid, format_last_online, get_object_display_name
from ..storage import MediaCache, SessionStore
from .helpers import (
    apply_avatar_from_descriptor as _apply_avatar_from_descriptor,
    copy_to_clipboard,
    make_copyable_row,
    plain_action_row as _plain_row,
    plain_toast,
)

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{5,32}$")


class OwnProfileDialog(Adw.Dialog):
    """Account Profile dialog showing user info, bio, username, phone, security, and active sessions."""

    def __init__(
        self,
        *,
        client: ShadClient,
        session_store: SessionStore,
        media_cache: MediaCache,
        texture_cache: dict[str, Gdk.Texture],
        on_profile_updated: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            title=i18n.tr("profile_heading"),
            content_width=450,
            content_height=560,
        )
        self.client = client
        self.session_store = session_store
        self.media_cache = media_cache
        self.texture_cache = texture_cache
        self._on_profile_updated = on_profile_updated

        self._user: dict[str, Any] = dict(client.user or {})
        self._avatars: list[dict[str, Any]] = []
        self._sessions_data: dict[str, Any] | None = None
        self._privacy_data: dict[str, Any] | None = None
        self._privacy_syncing = False
        self._build_ui()
        self._refresh_from_server()

    def _show_toast(self, msg: str) -> None:
        self.toast_overlay.add_toast(plain_toast(msg))

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp(maximum_size=420, tightening_threshold=280)
        clamp.set_margin_top(16)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(14)
        clamp.set_margin_end(14)

        self._root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)

        # Hero header
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hero.set_halign(Gtk.Align.CENTER)

        self._avatar = Adw.Avatar(size=92, show_initials=True)
        hero.append(self._avatar)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title_row.set_halign(Gtk.Align.CENTER)
        self._name_lbl = Gtk.Label()
        self._name_lbl.add_css_class("title-2")
        self._name_lbl.set_wrap(True)
        self._name_lbl.set_justify(Gtk.Justification.CENTER)
        title_row.append(self._name_lbl)

        self._verified_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self._verified_icon.add_css_class("accent")
        self._verified_icon.set_tooltip_text(i18n.tr("prof_verified"))
        self._verified_icon.set_visible(False)
        title_row.append(self._verified_icon)
        hero.append(title_row)

        self._subtitle_lbl = Gtk.Label()
        self._subtitle_lbl.add_css_class("dim-label")
        self._subtitle_lbl.set_justify(Gtk.Justification.CENTER)
        hero.append(self._subtitle_lbl)

        hero_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hero_btns.set_halign(Gtk.Align.CENTER)

        edit_btn = Gtk.Button()
        edit_btn.add_css_class("pill")
        edit_btn.set_child(
            Adw.ButtonContent(
                icon_name="document-edit-symbolic",
                label=i18n.tr("prof_edit_btn"),
            )
        )
        edit_btn.connect("clicked", lambda *_: self._open_edit_dialog())
        hero_btns.append(edit_btn)

        photo_btn = Gtk.Button()
        photo_btn.add_css_class("pill")
        photo_btn.set_child(
            Adw.ButtonContent(
                icon_name="camera-photo-symbolic",
                label=i18n.tr("prof_change_photo"),
            )
        )
        photo_btn.connect("clicked", lambda *_: self._choose_new_avatar())
        hero_btns.append(photo_btn)

        self._rm_photo_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        self._rm_photo_btn.add_css_class("circular")
        self._rm_photo_btn.set_tooltip_text(i18n.tr("prof_remove_photo"))
        self._rm_photo_btn.connect("clicked", lambda *_: self._remove_current_avatar())
        self._rm_photo_btn.set_visible(False)
        hero_btns.append(self._rm_photo_btn)

        hero.append(hero_btns)
        self._root_box.append(hero)

        # Account Info group
        self._info_group = Adw.PreferencesGroup(title=i18n.tr("prof_info_section"))
        self._info_rows: list[Gtk.Widget] = []
        self._root_box.append(self._info_group)

        # Privacy Settings group (matches web.shad.ir setSetting fields)
        self._privacy_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(i18n.tr("prof_privacy_group"), -1)
        )
        self._privacy_rows: list[Gtk.Widget] = []
        self._privacy_group.set_visible(False)
        self._root_box.append(self._privacy_group)

        # Security & Active Sessions group
        self._sec_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(i18n.tr("prof_security_section"), -1)
        )
        self._sec_rows: list[Gtk.Widget] = []
        self._root_box.append(self._sec_group)

        clamp.set_child(self._root_box)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.toast_overlay.set_child(toolbar)
        self.set_child(self.toast_overlay)

        self._render_sections()

    def _clear_group(self, group: Adw.PreferencesGroup, tracked: list[Gtk.Widget]) -> None:
        for w in tracked:
            group.remove(w)
        tracked.clear()

    def _render_sections(self) -> None:
        u = self._user
        guid = self.client.my_user_guid or extract_guid(u) or "—"
        display_name = get_object_display_name(u, guid, my_user_guid=None)
        self._avatar.set_text(display_name)
        _apply_avatar_from_descriptor(
            self._avatar,
            u.get("avatar_thumbnail"),
            client=self.client,
            media_cache=self.media_cache,
            texture_cache=self.texture_cache,
        )
        self._name_lbl.set_text(display_name)
        self._verified_icon.set_visible(bool(u.get("is_verified")))
        av_thumb = u.get("avatar_thumbnail") or {}
        self._rm_photo_btn.set_visible(bool(av_thumb.get("file_id")) or bool(self._avatars))

        uname = (u.get("username") or "").strip()
        status_str = format_last_online(u) or i18n.tr("status_online")
        sub_parts = [f"@{uname}"] if uname else []
        sub_parts.append(status_str)
        self._subtitle_lbl.set_text(" · ".join(sub_parts))

        self._clear_group(self._info_group, self._info_rows)
        phone_val = (u.get("phone") or self.client.phone_number or "").strip()
        if phone_val:
            fmt_phone = phone_val if phone_val.startswith("+") else f"+{phone_val}"
            r_phone = make_copyable_row(i18n.tr("prof_phone"), fmt_phone, self._show_toast)
            self._info_group.add(r_phone)
            self._info_rows.append(r_phone)

        if uname:
            r_user = make_copyable_row(i18n.tr("prof_username"), f"@{uname}", self._show_toast)
            self._info_group.add(r_user)
            self._info_rows.append(r_user)

        bio = (u.get("bio") or u.get("description") or "").strip()
        if bio:
            r_bio = make_copyable_row(i18n.tr("prof_bio"), bio, self._show_toast)
        else:
            r_bio = _plain_row(i18n.tr("prof_bio"), i18n.tr("prof_bio_empty"))
            r_bio.add_css_class("property")
            r_bio.set_selectable(False)
        self._info_group.add(r_bio)
        self._info_rows.append(r_bio)

        birth = (u.get("birth_date") or "").strip()
        if birth:
            r_birth = _plain_row(i18n.tr("prof_birth_date"), birth)
            r_birth.add_css_class("property")
            r_birth.set_selectable(False)
            self._info_group.add(r_birth)
            self._info_rows.append(r_birth)

        r_guid = make_copyable_row(i18n.tr("prof_guid"), guid, self._show_toast)
        self._info_group.add(r_guid)
        self._info_rows.append(r_guid)

        # Privacy & Security rows
        self._clear_group(self._privacy_group, self._privacy_rows)
        self._clear_group(self._sec_group, self._sec_rows)
        priv = (self._privacy_data or {}).get("privacy_setting") or {}
        if priv:
            self._privacy_group.set_visible(True)
            self._privacy_syncing = True
            try:
                privacy_specs = [
                    ("show_my_last_online", "priv_last_seen", ["Everybody", "MyContacts", "Nobody"]),
                    ("show_my_phone_number", "priv_phone", ["Everybody", "MyContacts", "Nobody"]),
                    ("show_my_profile_photo", "priv_photo", ["Everybody", "MyContacts"]),
                    ("link_forward_message", "priv_forward", ["Everybody", "MyContacts", "Nobody"]),
                    ("can_join_chat_by", "priv_groups", ["Everybody", "MyContacts"]),
                ]
                opt_labels = {
                    "Everybody": i18n.tr("priv_everybody"),
                    "MyContacts": i18n.tr("priv_contacts"),
                    "Nobody": i18n.tr("priv_nobody"),
                }
                for field_key, title_key, allowed in privacy_specs:
                    if field_key not in priv:
                        continue
                    cur_val = str(priv.get(field_key) or allowed[0])
                    combo = Adw.ComboRow(title=i18n.tr(title_key))
                    combo.set_use_markup(False)
                    model = Gtk.StringList.new([opt_labels[v] for v in allowed])
                    combo.set_model(model)
                    sel_idx = allowed.index(cur_val) if cur_val in allowed else 0
                    combo.set_selected(sel_idx)

                    def on_priv_changed(c: Adw.ComboRow, _pspec: Any, fk: str = field_key, opts: list[str] = allowed) -> None:
                        if self._privacy_syncing:
                            return
                        new_val = opts[min(c.get_selected(), len(opts) - 1)]
                        self._update_privacy_field(fk, new_val)

                    combo.connect("notify::selected", on_priv_changed)
                    self._privacy_group.add(combo)
                    self._privacy_rows.append(combo)
            finally:
                self._privacy_syncing = False
        else:
            self._privacy_group.set_visible(False)

        if priv:
            two_step = str(priv.get("sign_in_type") or "")
            two_step_label = (
                i18n.tr("prof_two_step_enabled")
                if two_step and two_step != "Sms"
                else i18n.tr("prof_two_step_disabled")
            )
            r_2fa = _plain_row(i18n.tr("prof_two_step"), two_step_label)
            r_2fa.add_css_class("property")
            r_2fa.add_prefix(Gtk.Image.new_from_icon_name("security-high-symbolic"))
            self._sec_group.add(r_2fa)
            self._sec_rows.append(r_2fa)

            if "count_blocked_user" in priv:
                r_blk = _plain_row(
                    i18n.tr("prof_blocked_users"),
                    format_digits(priv["count_blocked_user"]),
                )
                r_blk.add_css_class("property")
                r_blk.add_prefix(Gtk.Image.new_from_icon_name("action-unavailable-symbolic"))
                manage_blk_btn = Gtk.Button(label=i18n.tr("prof_blocked_manage"))
                manage_blk_btn.set_valign(Gtk.Align.CENTER)
                manage_blk_btn.connect("clicked", lambda *_: self._open_blocked_users_dialog())
                r_blk.add_suffix(manage_blk_btn)
                self._sec_group.add(r_blk)
                self._sec_rows.append(r_blk)

        sess_list: list[dict[str, Any]] = []
        active_sess = (self._sessions_data or {}).get("active_session")
        if isinstance(active_sess, dict):
            sess_list.append({**active_sess, "_is_current": True})
        other_sessions = [
            s for s in ((self._sessions_data or {}).get("other_sessions") or []) if isinstance(s, dict)
        ]
        sess_list.extend(other_sessions)

        if sess_list:
            sess_expander = Adw.ExpanderRow()
            sess_expander.set_use_markup(False)
            sess_expander.set_title(i18n.tr("prof_active_sessions"))
            sess_expander.set_subtitle(format_digits(len(sess_list)))
            sess_expander.add_prefix(Gtk.Image.new_from_icon_name("computer-symbolic"))
            for s in sess_list[:15]:
                dev = (s.get("device") or s.get("app_brand") or "Session").strip()
                if s.get("_is_current"):
                    dev = f"{dev} ({i18n.tr('prof_current_session')})"
                sub_items = [
                    str(p).strip()
                    for p in (s.get("app_type"), s.get("app_version"), s.get("location"), s.get("ip"))
                    if p
                ]
                sr = _plain_row(dev, " · ".join(sub_items))
                sr.set_selectable(False)
                skey = str(s.get("session_key") or "")
                if not s.get("_is_current") and skey:
                    term_btn = Gtk.Button(label=i18n.tr("prof_terminate_btn"))
                    term_btn.add_css_class("flat")
                    term_btn.add_css_class("destructive-action")
                    term_btn.set_valign(Gtk.Align.CENTER)
                    term_btn.connect("clicked", lambda *_b, key=skey: self._terminate_session(key))
                    sr.add_suffix(term_btn)
                sess_expander.add_row(sr)
            if other_sessions:
                term_all_row = _plain_row(i18n.tr("prof_terminate_all"), activatable=True)
                term_all_row.add_prefix(Gtk.Image.new_from_icon_name("user-trash-symbolic"))
                term_all_row.connect("activated", lambda *_: self._confirm_terminate_other_sessions())
                sess_expander.add_row(term_all_row)
            self._sec_group.add(sess_expander)
            self._sec_rows.append(sess_expander)

        r_proto = _plain_row(
            i18n.tr("prof_protocol"),
            "API v6 (RSA-SHA256 + AES-256-CBC)",
        )
        r_proto.add_css_class("property")
        self._sec_group.add(r_proto)
        self._sec_rows.append(r_proto)

    def _update_privacy_field(self, field_key: str, value: str) -> None:
        def worker() -> None:
            try:
                self.client.set_setting({field_key: value})
                priv = (self._privacy_data or {}).setdefault("privacy_setting", {})
                priv[field_key] = value
                GLib.idle_add(self._show_toast, i18n.tr("priv_updated_toast"))
            except ShadApiError as exc:
                GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))
                GLib.idle_add(self._render_sections)

        threading.Thread(target=worker, daemon=True).start()

    def _terminate_session(self, session_key: str) -> None:
        def worker() -> None:
            try:
                self.client.terminate_session(session_key)
                if isinstance(self._sessions_data, dict):
                    others = self._sessions_data.get("other_sessions") or []
                    self._sessions_data["other_sessions"] = [
                        s for s in others if str((s or {}).get("session_key") or "") != session_key
                    ]
                GLib.idle_add(self._render_sections)
                GLib.idle_add(self._show_toast, i18n.tr("prof_session_terminated"))
            except ShadApiError as exc:
                GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _confirm_terminate_other_sessions(self) -> None:
        dlg = Adw.AlertDialog(
            heading=i18n.tr("prof_terminate_all"),
            body=i18n.tr("prof_terminate_all_confirm"),
        )
        dlg.add_response("cancel", i18n.tr("cancel_btn"))
        dlg.add_response("confirm", i18n.tr("ctx_confirm"))
        dlg.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp != "confirm":
                return

            def worker() -> None:
                try:
                    self.client.terminate_other_sessions()
                    if isinstance(self._sessions_data, dict):
                        self._sessions_data["other_sessions"] = []
                    GLib.idle_add(self._render_sections)
                    GLib.idle_add(self._show_toast, i18n.tr("prof_other_sessions_terminated"))
                except ShadApiError as exc:
                    GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

            threading.Thread(target=worker, daemon=True).start()

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _open_blocked_users_dialog(self) -> None:
        dlg = Adw.Dialog(
            title=i18n.tr("prof_blocked_users"),
            content_width=400,
            content_height=460,
        )
        tb = Adw.ToolbarView()
        tb.add_top_bar(Adw.HeaderBar())
        stack = Gtk.Stack()
        spin = Adw.Spinner()
        spin.set_halign(Gtk.Align.CENTER)
        spin.set_valign(Gtk.Align.CENTER)
        stack.add_named(spin, "loading")

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        listbox = Gtk.ListBox()
        listbox.add_css_class("boxed-list")
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.set_margin_top(12)
        listbox.set_margin_bottom(12)
        listbox.set_margin_start(12)
        listbox.set_margin_end(12)
        scroll.set_child(listbox)
        stack.add_named(scroll, "list")
        stack.add_named(
            Adw.StatusPage(
                icon_name="action-unavailable-symbolic",
                title=i18n.tr("prof_blocked_empty"),
            ),
            "empty",
        )
        tb.set_content(stack)
        dlg.set_child(tb)
        dlg.present(self)

        def populate(users: list[dict[str, Any]]) -> None:
            while child := listbox.get_first_child():
                listbox.remove(child)
            if not users:
                stack.set_visible_child_name("empty")
                return
            for obj in users:
                ug = extract_guid(obj)
                name = get_object_display_name(obj, ug or "User")
                row = _plain_row(name, f"@{obj['username']}" if obj.get("username") else ug)
                av = Adw.Avatar(size=36, text=name, show_initials=True)
                _apply_avatar_from_descriptor(
                    av,
                    obj.get("avatar_thumbnail"),
                    client=self.client,
                    media_cache=self.media_cache,
                    texture_cache=self.texture_cache,
                )
                row.add_prefix(av)
                unblock_btn = Gtk.Button(label=i18n.tr("prof_unblock_btn"))
                unblock_btn.set_valign(Gtk.Align.CENTER)

                def on_unblock(_b: Gtk.Button, target: str = ug, r: Adw.ActionRow = row) -> None:
                    def uworker() -> None:
                        try:
                            self.client.set_block_user(target, "Unblock")

                            def done() -> bool:
                                listbox.remove(r)
                                priv = (self._privacy_data or {}).get("privacy_setting") or {}
                                if "count_blocked_user" in priv:
                                    priv["count_blocked_user"] = max(0, int(priv["count_blocked_user"]) - 1)
                                self._render_sections()
                                if listbox.get_first_child() is None:
                                    stack.set_visible_child_name("empty")
                                return False

                            GLib.idle_add(done)
                        except ShadApiError as exc:
                            GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))

                    threading.Thread(target=uworker, daemon=True).start()

                unblock_btn.connect("clicked", on_unblock)
                row.add_suffix(unblock_btn)
                listbox.append(row)
            stack.set_visible_child_name("list")

        def worker() -> None:
            try:
                res = self.client.get_blocked_users()
                users = [
                    u
                    for u in (res.get("users") or res.get("blocked_users") or res.get("abs_objects") or [])
                    if isinstance(u, dict)
                ]
                GLib.idle_add(populate, users)
            except Exception:
                GLib.idle_add(populate, [])

        threading.Thread(target=worker, daemon=True).start()

    def _choose_new_avatar(self) -> None:
        fd = Gtk.FileDialog()
        f_filter = Gtk.FileFilter()
        f_filter.add_mime_type("image/*")
        fd.set_default_filter(f_filter)
        win = self.get_root()
        parent = win if isinstance(win, Gtk.Window) else None
        fd.open(parent, None, self._on_avatar_file_picked)

    def _on_avatar_file_picked(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(res)
        except Exception:
            return
        if gfile is None:
            return
        path = gfile.get_path()
        guid = self.client.my_user_guid or extract_guid(self._user)
        if not path or not guid:
            return

        def worker() -> None:
            try:
                out = self.client.upload_avatar_from_file(guid, path)
                u_upd = out.get("user")
                def finish() -> bool:
                    if isinstance(u_upd, dict):
                        self._user.update(u_upd)
                        if "avatar_thumbnail" not in u_upd:
                            self._user.pop("avatar_thumbnail", None)
                    elif isinstance(out.get("avatar"), dict):
                        av_obj = out["avatar"]
                        if isinstance(av_obj.get("thumbnail"), dict):
                            self._user["avatar_thumbnail"] = av_obj["thumbnail"]
                    self.client.user = dict(self._user)
                    self.session_store.save(self.client.export_session())
                    self._render_sections()
                    self._show_toast(i18n.tr("prof_photo_updated"))
                    if self._on_profile_updated is not None:
                        self._on_profile_updated()
                    self._refresh_from_server()
                    return False

                GLib.idle_add(finish)
            except ShadApiError as exc:
                err_txt = str(exc)
                GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=err_txt))
            except Exception as exc:
                err_txt = str(exc)
                GLib.idle_add(self._show_toast, i18n.tr("err_unexpected", err=err_txt))

        threading.Thread(target=worker, daemon=True).start()

    def _remove_current_avatar(self) -> None:
        guid = self.client.my_user_guid or extract_guid(self._user)
        if not guid:
            return
        cur_fid = str((self._user.get("avatar_thumbnail") or {}).get("file_id") or "")
        self._rm_photo_btn.set_sensitive(False)

        def worker() -> None:
            try:
                avatars = list(self._avatars)
                if not avatars:
                    av_res = self.client.get_avatars(guid)
                    avatars = [a for a in (av_res.get("avatars") or []) if isinstance(a, dict)]

                target_avatar_id = ""
                if cur_fid:
                    for av in avatars:
                        m_fid = str((av.get("main") or {}).get("file_id") or "")
                        t_fid = str((av.get("thumbnail") or {}).get("file_id") or "")
                        if cur_fid in (m_fid, t_fid):
                            target_avatar_id = str(av.get("avatar_id") or "")
                            break
                if not target_avatar_id and avatars:
                    target_avatar_id = str(avatars[0].get("avatar_id") or "")
                if not target_avatar_id:
                    raise ShadApiError("AVATAR_NOT_FOUND", message="No avatar_id returned by getAvatars")

                res = self.client.delete_avatar(guid, target_avatar_id)
                remaining_avatars = [
                    a for a in avatars if str(a.get("avatar_id") or "") != target_avatar_id
                ]
                fresh_user = res.get("user") if isinstance(res.get("user"), dict) else None
                if fresh_user is None:
                    try:
                        ui_res = self.client.get_user_info(guid)
                        if isinstance(ui_res.get("user"), dict):
                            fresh_user = ui_res["user"]
                    except Exception:
                        fresh_user = None
                try:
                    av2 = self.client.get_avatars(guid)
                    if isinstance(av2.get("avatars"), list):
                        remaining_avatars = [a for a in av2["avatars"] if isinstance(a, dict)]
                except Exception:
                    pass

                def finish() -> bool:
                    self._rm_photo_btn.set_sensitive(True)
                    if cur_fid:
                        self.texture_cache.pop(cur_fid, None)
                    self._avatars = remaining_avatars
                    if isinstance(fresh_user, dict):
                        self._user.update(fresh_user)
                        if "avatar_thumbnail" not in fresh_user:
                            self._user.pop("avatar_thumbnail", None)
                    elif remaining_avatars and isinstance(remaining_avatars[0].get("thumbnail"), dict):
                        self._user["avatar_thumbnail"] = remaining_avatars[0]["thumbnail"]
                    else:
                        self._user.pop("avatar_thumbnail", None)
                    self.client.user = dict(self._user)
                    self.session_store.save(self.client.export_session())
                    self._render_sections()
                    self._show_toast(i18n.tr("prof_photo_removed"))
                    if self._on_profile_updated is not None:
                        self._on_profile_updated()
                    return False

                GLib.idle_add(finish)
            except ShadApiError as exc:
                err_txt = str(exc)

                def on_api_err() -> bool:
                    self._rm_photo_btn.set_sensitive(True)
                    self._show_toast(i18n.tr("server_error_toast", err=err_txt))
                    return False

                GLib.idle_add(on_api_err)
            except Exception as exc:
                err_txt = str(exc)

                def on_err() -> bool:
                    self._rm_photo_btn.set_sensitive(True)
                    self._show_toast(i18n.tr("err_unexpected", err=err_txt))
                    return False

                GLib.idle_add(on_err)

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_from_server(self) -> None:
        my_guid = self.client.my_user_guid
        if not self.client.is_authenticated or not my_guid:
            return

        def worker() -> None:
            fresh_user: dict[str, Any] | None = None
            avatars_list: list[dict[str, Any]] | None = None
            sessions_res: dict[str, Any] | None = None
            privacy_res: dict[str, Any] | None = None
            try:
                res = self.client.get_user_info(my_guid)
                if isinstance(res.get("user"), dict):
                    fresh_user = res["user"]
            except Exception:
                pass
            try:
                av_res = self.client.get_avatars(my_guid)
                if isinstance(av_res.get("avatars"), list):
                    avatars_list = [a for a in av_res["avatars"] if isinstance(a, dict)]
            except Exception:
                pass
            try:
                sessions_res = self.client.get_my_sessions()
            except Exception:
                pass
            try:
                privacy_res = self.client.get_privacy_setting()
            except Exception:
                pass

            def on_done() -> bool:
                if fresh_user:
                    self._user.update(fresh_user)
                    if "avatar_thumbnail" not in fresh_user:
                        self._user.pop("avatar_thumbnail", None)
                    self.client.user = dict(self._user)
                    self.session_store.save(self.client.export_session())
                if avatars_list is not None:
                    self._avatars = avatars_list
                if sessions_res is not None:
                    self._sessions_data = sessions_res
                if privacy_res is not None:
                    self._privacy_data = privacy_res
                self._render_sections()
                return False

            GLib.idle_add(on_done)

        threading.Thread(target=worker, daemon=True).start()

    def _open_edit_dialog(self) -> None:
        dlg = Adw.AlertDialog(heading=i18n.tr("prof_edit_btn"))
        group = Adw.PreferencesGroup()

        fn_row = Adw.EntryRow(title=i18n.tr("prof_first_name"))
        fn_row.set_text(str(self._user.get("first_name") or ""))
        group.add(fn_row)

        ln_row = Adw.EntryRow(title=i18n.tr("prof_last_name"))
        ln_row.set_text(str(self._user.get("last_name") or ""))
        group.add(ln_row)

        bio_row = Adw.EntryRow(title=i18n.tr("prof_bio"))
        bio_row.set_text(str(self._user.get("bio") or self._user.get("description") or ""))
        group.add(bio_row)

        uname_row = Adw.EntryRow(title=f"{i18n.tr('prof_username')} ({i18n.tr('prof_username_hint')})")
        uname_row.set_text(str(self._user.get("username") or ""))
        group.add(uname_row)

        dlg.set_extra_child(group)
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
            bio = bio_row.get_text().strip()
            new_uname = uname_row.get_text().lstrip("@").strip()
            old_uname = str(self._user.get("username") or "").strip()

            if new_uname and not USERNAME_RE.match(new_uname):
                self._show_toast(i18n.tr("prof_username_invalid"))
                return

            def worker() -> None:
                try:
                    if new_uname and new_uname != old_uname:
                        chk = self.client.check_user_username(new_uname)
                        if chk.get("exist"):
                            GLib.idle_add(self._show_toast, i18n.tr("prof_username_taken"))
                            return
                        u_res = self.client.update_username(new_uname)
                        if isinstance(u_res.get("user"), dict):
                            self._user.update(u_res["user"])
                        else:
                            self._user["username"] = new_uname

                    p_res = self.client.update_profile(first_name=fn or None, last_name=ln, bio=bio)
                    if isinstance(p_res.get("user"), dict):
                        self._user.update(p_res["user"])
                    else:
                        if fn:
                            self._user["first_name"] = fn
                        self._user["last_name"] = ln
                        self._user["bio"] = bio

                    def finish() -> bool:
                        self.client.user = dict(self._user)
                        self.session_store.save(self.client.export_session())
                        self._render_sections()
                        self._show_toast(i18n.tr("prof_updated_toast"))
                        if self._on_profile_updated is not None:
                            self._on_profile_updated()
                        return False

                    GLib.idle_add(finish)
                except ShadApiError as exc:
                    GLib.idle_add(self._show_toast, i18n.tr("server_error_toast", err=exc))
                except Exception as exc:
                    GLib.idle_add(self._show_toast, i18n.tr("err_unexpected", err=exc))

            threading.Thread(target=worker, daemon=True).start()

        dlg.connect("response", on_resp)
        dlg.present(self)


# Re-export ChatProfileDialog for backward compatibility with earlier imports.
from .chat_profile_dialog import ChatProfileDialog  # noqa: E402, F401

__all__ = [
    "ChatProfileDialog",
    "OwnProfileDialog",
    "copy_to_clipboard",
    "make_copyable_row",
]
