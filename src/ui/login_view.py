"""Phone + Optional 2FA + OTP login view built with GTK4 & Libadwaita."""

from __future__ import annotations

import threading
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from .. import i18n
from ..client import ShadApiError, ShadClient
from ..jalali import format_digits, normalize_digits
from ..models import normalize_iran_phone
from ..resources import load_logo_gicon

ERROR_KEYS = {
    "INVALID_INPUT": "err_INVALID_INPUT",
    "CodeIsInvalid": "err_CodeIsInvalid",
    "CodeIsExpired": "err_CodeIsExpired",
    "CodeIsUsed": "err_CodeIsUsed",
    "InvalidPassKey": "err_InvalidPassKey",
    "TOO_REQUESTS": "err_TOO_REQUESTS",
    "CONNECTION_ERROR": "err_CONNECTION_ERROR",
    "TIMEOUT": "err_TIMEOUT",
}


class LoginView(Adw.Bin):
    """Multi-step Phone -> (2FA PassKey) -> OTP authentication widget."""

    def __init__(
        self,
        client: ShadClient,
        on_login_success: Callable[[dict[str, Any], str], None],
    ) -> None:
        super().__init__()
        self.client = client
        self.on_login_success = on_login_success

        self._phone_full = ""
        self._phone_code_hash = ""
        self._code_digits_count = 0
        self._pass_key = ""
        self._busy = False
        self._countdown = 0
        self._timer_id: int | None = None

        self._build_ui()

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        title_widget = Adw.WindowTitle(
            title=i18n.tr("app_title"),
            subtitle=i18n.tr("login_subtitle"),
        )
        header.set_title_widget(title_widget)

        lang_menu = Gio.Menu()
        lang_menu.append(i18n.tr("menu_lang_auto"), "win.language::auto")
        lang_menu.append(i18n.tr("menu_lang_en"), "win.language::en")
        lang_menu.append(i18n.tr("menu_lang_fa"), "win.language::fa")

        top_menu = Gio.Menu()
        top_menu.append_submenu(i18n.tr("menu_language"), lang_menu)

        lang_btn = Gtk.MenuButton(icon_name="preferences-desktop-locale-symbolic")
        lang_btn.set_tooltip_text(i18n.tr("menu_language"))
        lang_btn.set_menu_model(top_menu)
        header.pack_end(lang_btn)

        toolbar.add_top_bar(header)

        self.error_banner = Adw.Banner()
        self.error_banner.set_use_markup(False)
        self.error_banner.set_revealed(False)
        self.error_banner.set_button_label(i18n.tr("close_btn"))
        self.error_banner.connect("button-clicked", lambda *_: self.error_banner.set_revealed(False))
        toolbar.add_top_bar(self.error_banner)

        scrolled = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp(maximum_size=400, tightening_threshold=260)
        clamp.set_margin_top(24)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root_box.set_valign(Gtk.Align.CENTER)

        gicon = load_logo_gicon()
        if gicon is not None:
            icon = Gtk.Image.new_from_gicon(gicon)
            icon.set_pixel_size(44)
        else:
            icon = Gtk.Image.new_from_icon_name("mail-unread-symbolic")
            icon.set_pixel_size(44)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        icon.set_hexpand(False)
        icon.set_vexpand(False)
        root_box.append(icon)

        heading = Gtk.Label(label=i18n.tr("login_heading"))
        heading.set_wrap(True)
        heading.set_justify(Gtk.Justification.CENTER)
        heading.add_css_class("title-2")
        root_box.append(heading)

        desc = Gtk.Label(label=i18n.tr("login_desc"))
        desc.set_wrap(True)
        desc.set_justify(Gtk.Justification.CENTER)
        desc.add_css_class("dim-label")
        root_box.append(desc)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.stack.set_hhomogeneous(False)

        self._build_phone_page()
        self._build_password_page()
        self._build_otp_page()

        root_box.append(self.stack)
        clamp.set_child(root_box)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        self.set_child(toolbar)

    def _build_phone_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        group = Adw.PreferencesGroup(
            title=i18n.tr("phone_group_title"),
            description=i18n.tr("phone_group_desc"),
        )
        self.phone_row = Adw.EntryRow(title=i18n.tr("phone_entry_title"))
        self.phone_row.set_input_purpose(Gtk.InputPurpose.PHONE)
        self.phone_row.connect("entry-activated", lambda *_: self._on_send_code())
        group.add(self.phone_row)
        box.append(group)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_box.set_halign(Gtk.Align.CENTER)

        self.send_code_btn = Gtk.Button(label=i18n.tr("send_code_btn"))
        self.send_code_btn.add_css_class("suggested-action")
        self.send_code_btn.add_css_class("pill")
        self.send_code_btn.connect("clicked", lambda *_: self._on_send_code())
        btn_box.append(self.send_code_btn)

        self.phone_spinner = Adw.Spinner()
        self.phone_spinner.set_visible(False)
        btn_box.append(self.phone_spinner)

        box.append(btn_box)
        self.stack.add_named(box, "phone")

    def _build_password_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        self.pass_group = Adw.PreferencesGroup(title=i18n.tr("two_fa_title"))
        self.pass_row = Adw.PasswordEntryRow(title=i18n.tr("two_fa_entry_title"))
        self.pass_row.connect("entry-activated", lambda *_: self._on_submit_password())
        self.pass_group.add(self.pass_row)
        box.append(self.pass_group)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_halign(Gtk.Align.CENTER)

        self.pass_btn = Gtk.Button(label=i18n.tr("two_fa_continue_btn"))
        self.pass_btn.add_css_class("suggested-action")
        self.pass_btn.add_css_class("pill")
        self.pass_btn.connect("clicked", lambda *_: self._on_submit_password())
        actions.append(self.pass_btn)

        self.pass_spinner = Adw.Spinner()
        self.pass_spinner.set_visible(False)
        actions.append(self.pass_spinner)

        box.append(actions)

        back_btn = Gtk.Button(label=i18n.tr("change_phone_btn"))
        back_btn.add_css_class("flat")
        back_btn.set_halign(Gtk.Align.CENTER)
        back_btn.connect("clicked", lambda *_: self._reset_to_phone())
        box.append(back_btn)

        self.stack.add_named(box, "password")

    def _build_otp_page(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        self.otp_group = Adw.PreferencesGroup(title=i18n.tr("otp_group_title"))
        self.otp_row = Adw.EntryRow(title=i18n.tr("otp_entry_title"))
        self.otp_row.set_input_purpose(Gtk.InputPurpose.DIGITS)
        self.otp_row.connect("entry-activated", lambda *_: self._on_verify_code())
        self.otp_row.connect("changed", self._on_otp_changed)
        self.otp_group.add(self.otp_row)
        box.append(self.otp_group)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions.set_halign(Gtk.Align.CENTER)

        self.verify_btn = Gtk.Button(label=i18n.tr("verify_btn"))
        self.verify_btn.add_css_class("suggested-action")
        self.verify_btn.add_css_class("pill")
        self.verify_btn.connect("clicked", lambda *_: self._on_verify_code())
        actions.append(self.verify_btn)

        self.otp_spinner = Adw.Spinner()
        self.otp_spinner.set_visible(False)
        actions.append(self.otp_spinner)
        box.append(actions)

        secondary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        secondary.set_halign(Gtk.Align.CENTER)

        self.resend_btn = Gtk.Button(label=i18n.tr("resend_btn"))
        self.resend_btn.add_css_class("flat")
        self.resend_btn.set_sensitive(False)
        self.resend_btn.connect("clicked", lambda *_: self._on_resend_code())
        secondary.append(self.resend_btn)

        edit_phone_btn = Gtk.Button(label=i18n.tr("change_phone_btn"))
        edit_phone_btn.add_css_class("flat")
        edit_phone_btn.connect("clicked", lambda *_: self._reset_to_phone())
        secondary.append(edit_phone_btn)

        box.append(secondary)
        self.stack.add_named(box, "otp")

    # ------------------------------------------------------------------
    # State & Actions
    # ------------------------------------------------------------------

    def _show_error(self, message: str) -> None:
        self.error_banner.set_title(message)
        self.error_banner.set_revealed(True)

    def _clear_error(self) -> None:
        self.error_banner.set_revealed(False)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.send_code_btn.set_sensitive(not busy)
        self.pass_btn.set_sensitive(not busy)
        self.verify_btn.set_sensitive(not busy)
        self.phone_spinner.set_visible(busy and self.stack.get_visible_child_name() == "phone")
        self.pass_spinner.set_visible(busy and self.stack.get_visible_child_name() == "password")
        self.otp_spinner.set_visible(busy and self.stack.get_visible_child_name() == "otp")

    def _reset_to_phone(self) -> None:
        self._stop_timer()
        self._clear_error()
        self._pass_key = ""
        self._phone_code_hash = ""
        self.pass_row.set_text("")
        self.otp_row.set_text("")
        self.stack.set_visible_child_name("phone")

    def _start_timer(self, seconds: int = 60) -> None:
        self._stop_timer()
        self._countdown = seconds
        self._update_resend_label()
        self._timer_id = GLib.timeout_add_seconds(1, self._tick_timer)

    def _stop_timer(self) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None

    def _tick_timer(self) -> bool:
        self._countdown -= 1
        self._update_resend_label()
        if self._countdown <= 0:
            self._timer_id = None
            return False
        return True

    def _update_resend_label(self) -> None:
        if self._countdown > 0:
            self.resend_btn.set_sensitive(False)
            self.resend_btn.set_label(
                i18n.tr("resend_countdown", n=format_digits(self._countdown))
            )
        else:
            self.resend_btn.set_sensitive(True)
            self.resend_btn.set_label(i18n.tr("resend_btn"))

    def _on_send_code(self) -> None:
        if self._busy:
            return
        self._clear_error()
        try:
            phone_full = normalize_iran_phone(self.phone_row.get_text())
        except ValueError as exc:
            self._show_error(str(exc))
            return
        if not phone_full:
            self._show_error(i18n.tr("err_enter_phone"))
            return

        self._phone_full = phone_full
        self._pass_key = ""
        self._request_send_code(pass_key=None)

    def _on_submit_password(self) -> None:
        if self._busy:
            return
        self._clear_error()
        pw = normalize_digits(self.pass_row.get_text())
        if not pw or len(pw) > 64:
            self._show_error(i18n.tr("err_invalid_password"))
            return
        self._pass_key = pw
        self._request_send_code(pass_key=pw)

    def _on_resend_code(self) -> None:
        if self._busy or self._countdown > 0:
            return
        self._clear_error()
        self._request_send_code(pass_key=self._pass_key or None)

    def _request_send_code(self, pass_key: str | None) -> None:
        self._set_busy(True)
        phone_full = self._phone_full

        def worker() -> None:
            try:
                res = self.client.send_code(
                    phone_full,
                    send_type="SMS",
                    pass_key=pass_key,
                )
                GLib.idle_add(self._handle_send_code_result, res)
            except ShadApiError as exc:
                err_key = ERROR_KEYS.get(exc.error_code)
                msg = i18n.tr(err_key) if err_key else str(exc)
                GLib.idle_add(self._handle_error, msg)
            except Exception as exc:
                GLib.idle_add(self._handle_error, i18n.tr("err_unexpected", err=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_send_code_result(self, res: dict[str, Any]) -> None:
        self._set_busy(False)
        status = str(res.get("status") or "")
        if status == "OK":
            self._phone_code_hash = str(res.get("phone_code_hash") or "")
            raw_digits = res.get("code_digits_count")
            self._code_digits_count = int(raw_digits) if raw_digits else 0
            send_type = str(res.get("send_type") or "SMS")
            channel_label = (
                i18n.tr("otp_channel_sms")
                if send_type == "SMS"
                else i18n.tr("otp_channel_internal")
            )
            digits_hint = (
                i18n.tr("otp_digits_part", n=format_digits(self._code_digits_count))
                if self._code_digits_count > 0
                else ""
            )
            self.otp_group.set_description(
                i18n.tr(
                    "otp_sent_desc",
                    digits=digits_hint,
                    channel=channel_label,
                    phone=self._phone_full,
                )
            )
            self.otp_row.set_text("")
            self.stack.set_visible_child_name("otp")
            self.otp_row.grab_focus()
            self._start_timer(60)
        elif status == "SendPassKey":
            hint = (res.get("hint_pass_key") or "").strip()
            self.pass_group.set_description(
                f"{i18n.tr('two_fa_hint_prefix')}{hint}"
                if hint
                else i18n.tr("two_fa_desc_default")
            )
            self.stack.set_visible_child_name("password")
            self.pass_row.grab_focus()
        elif status == "InvalidPassKey":
            self.stack.set_visible_child_name("password")
            self._show_error(i18n.tr("err_InvalidPassKey"))
        else:
            err_key = ERROR_KEYS.get(status)
            self._show_error(
                i18n.tr(err_key) if err_key else i18n.tr("err_unexpected_status", status=status)
            )

    def _on_otp_changed(self, row: Adw.EntryRow) -> None:
        code = normalize_digits(row.get_text()).strip()
        if (
            not self._busy
            and self.stack.get_visible_child_name() == "otp"
            and code.isdigit()
            and self._code_digits_count > 0
            and len(code) == self._code_digits_count
        ):
            self._on_verify_code()

    def _on_verify_code(self) -> None:
        if self._busy:
            return
        self._clear_error()
        code = normalize_digits(self.otp_row.get_text()).strip()
        if not code.isdigit():
            self._show_error(i18n.tr("err_digits_only"))
            return

        self._set_busy(True)
        phone_full = self._phone_full
        code_hash = self._phone_code_hash

        def worker() -> None:
            try:
                res = self.client.sign_in(phone_full, code_hash, code)
                GLib.idle_add(self._handle_sign_in_success, res)
            except ShadApiError as exc:
                err_key = ERROR_KEYS.get(exc.error_code)
                msg = i18n.tr(err_key) if err_key else str(exc)
                GLib.idle_add(self._handle_error, msg)
            except Exception as exc:
                GLib.idle_add(self._handle_error, i18n.tr("err_signin", err=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_sign_in_success(self, _res: dict[str, Any]) -> None:
        self._set_busy(False)
        self._stop_timer()
        session_data = self.client.export_session(phone_number=self._phone_full)
        self.on_login_success(session_data, self._phone_full)

    def _handle_error(self, msg: str) -> None:
        self._set_busy(False)
        self._show_error(msg)
