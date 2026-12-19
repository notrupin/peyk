"""Dialogs for viewing non-anonymous poll voters and creating Regular/Quiz polls."""

from __future__ import annotations

import math
import threading
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from .. import i18n
from ..client import ShadApiError, ShadClient
from ..jalali import format_digits
from ..models import extract_guid, get_object_display_name
from ..storage import MediaCache
from .helpers import (
    apply_avatar_from_descriptor as _apply_avatar_from_descriptor,
    plain_action_row as _plain_row,
    plain_toast,
)


class PollVotersDialog(Adw.Dialog):
    """Paginated voter breakdown modal for non-anonymous Shad polls (`getPollOptionVoters`)."""

    def __init__(
        self,
        *,
        poll: dict[str, Any],
        client: ShadClient,
        abs_map: dict[str, dict[str, Any]],
        media_cache: MediaCache,
        texture_cache: dict[str, Gdk.Texture],
        on_open_user: Callable[[str], None] | None = None,
    ) -> None:
        self.poll = poll
        self.poll_id = str(poll.get("poll_id") or "")
        self.client = client
        self.abs_map = abs_map
        self.media_cache = media_cache
        self.texture_cache = texture_cache
        self._on_open_user = on_open_user
        self._option_states: dict[int, dict[str, Any]] = {}

        super().__init__(
            title=i18n.tr("poll_voters_title"),
            content_width=440,
            content_height=540,
        )
        self._build_ui()
        self._load_all_initial()

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=460, tightening_threshold=300)
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(18)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        q_lbl = Gtk.Label(label=str(self.poll.get("question") or i18n.tr("poll_default")), xalign=0.0)
        q_lbl.set_wrap(True)
        q_lbl.add_css_class("title-3")
        root.append(q_lbl)

        status = self.poll.get("poll_status") or {}
        percents = status.get("percent_vote_options") or []
        total_votes = int(status.get("total_vote") or 0)
        pct_sym = "٪" if i18n.is_rtl() else "%"

        for idx, opt in enumerate(self.poll.get("options") or []):
            pct = int(percents[idx]) if idx < len(percents) else 0
            est_cnt = math.ceil(pct * total_votes / 100.0) if total_votes > 0 and pct > 0 else 0
            title_txt = f"{opt} — {format_digits(pct)}{pct_sym} ({format_digits(est_cnt)})"
            group = Adw.PreferencesGroup(title=GLib.markup_escape_text(title_txt, -1))
            more_btn = Gtk.Button(label=i18n.tr("poll_voters_more"))
            more_btn.add_css_class("flat")
            more_btn.set_visible(False)
            more_btn.connect("clicked", lambda *_b, i=idx: self._load_option_voters(i))
            group.set_header_suffix(more_btn)

            empty_row = _plain_row(i18n.tr("poll_voters_empty"))
            empty_row.set_visible(False)
            group.add(empty_row)
            root.append(group)

            self._option_states[idx] = {
                "group": group,
                "more_btn": more_btn,
                "empty_row": empty_row,
                "start_id": None,
                "loaded_any": False,
                "loading": False,
            }

        clamp.set_child(root)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.toast_overlay.set_child(toolbar)
        self.set_child(self.toast_overlay)

    def _load_all_initial(self) -> None:
        if not self.poll_id or not self.client.is_authenticated:
            return
        for idx in list(self._option_states):
            self._load_option_voters(idx)

    def _load_option_voters(self, idx: int) -> None:
        st = self._option_states.get(idx)
        if not st or st["loading"]:
            return
        st["loading"] = True
        st["more_btn"].set_sensitive(False)
        start_id = st["start_id"]

        def worker() -> None:
            try:
                res = self.client.get_poll_option_voters(self.poll_id, idx, start_id=start_id)
                voters = list(res.get("voters_abs_objects") or [])
                has_cont = bool(res.get("has_continue"))
                nxt = res.get("next_start_id")
                GLib.idle_add(self._apply_voters, idx, voters, has_cont, nxt, None)
            except ShadApiError as exc:
                GLib.idle_add(self._apply_voters, idx, [], False, None, str(exc))
            except Exception as exc:
                GLib.idle_add(self._apply_voters, idx, [], False, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_voters(
        self,
        idx: int,
        voters: list[dict[str, Any]],
        has_continue: bool,
        next_start_id: Any,
        err: str | None,
    ) -> bool:
        st = self._option_states.get(idx)
        if not st:
            return False
        st["loading"] = False
        st["more_btn"].set_sensitive(True)
        st["more_btn"].set_visible(bool(has_continue and next_start_id is not None))
        st["start_id"] = str(next_start_id) if next_start_id is not None else None

        if err:
            self.toast_overlay.add_toast(plain_toast(err))
            return False

        group: Adw.PreferencesGroup = st["group"]
        for v in voters:
            if not isinstance(v, dict):
                continue
            ug = extract_guid(v)
            if ug:
                self.abs_map[ug] = {**self.abs_map.get(ug, {}), **v}
            name = get_object_display_name(v, ug)
            uname = (v.get("username") or "").strip()
            row = _plain_row(name, f"@{uname}" if uname else "", activatable=bool(ug and self._on_open_user))
            av = Adw.Avatar(size=32, text=name, show_initials=True)
            _apply_avatar_from_descriptor(
                av,
                v.get("avatar_thumbnail"),
                client=self.client,
                media_cache=self.media_cache,
                texture_cache=self.texture_cache,
            )
            row.add_prefix(av)
            if ug and self._on_open_user is not None:
                row.connect(
                    "activated",
                    lambda *_r, target=ug: (self.close(), self._on_open_user(target)),  # type: ignore[misc]
                )
            group.add(row)
            st["loaded_any"] = True

        st["empty_row"].set_visible(not st["loaded_any"])
        return False


class CreatePollDialog(Adw.Dialog):
    """Modal creator dialog for Regular (single/multi) and Quiz polls (`createPoll`)."""

    MAX_QUESTION_LEN = 255
    MAX_OPTION_LEN = 100
    MAX_OPTIONS = 10

    def __init__(
        self,
        *,
        object_guid: str,
        chat_type: str,
        client: ShadClient,
        on_created: Callable[[dict[str, Any]], None],
    ) -> None:
        self.object_guid = object_guid
        self.chat_type = chat_type
        self.client = client
        self._on_created = on_created
        self._option_rows: list[Adw.EntryRow] = []
        self._option_remove_btns: list[Gtk.Button] = []
        self._syncing_switches = False
        self._submitting = False

        super().__init__(
            title=i18n.tr("poll_create_title"),
            content_width=450,
            content_height=580,
        )
        self._build_ui()
        self._refresh_form_state()

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        cancel_btn = Gtk.Button(label=i18n.tr("cancel_btn"))
        cancel_btn.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel_btn)

        self.create_btn = Gtk.Button(label=i18n.tr("poll_create_btn"))
        self.create_btn.add_css_class("suggested-action")
        self.create_btn.connect("clicked", lambda *_: self._submit())
        header.pack_end(self.create_btn)
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp(maximum_size=460, tightening_threshold=300)
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(18)
        clamp.set_margin_start(12)
        clamp.set_margin_end(12)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        # Question group
        q_group = Adw.PreferencesGroup()
        self.question_row = Adw.EntryRow(title=i18n.tr("poll_question_title"))
        self.question_row.connect("changed", self._on_question_changed)
        q_group.add(self.question_row)
        root.append(q_group)

        # Dynamic Options group
        self.options_group = Adw.PreferencesGroup(title=i18n.tr("poll_options_group"))
        self.add_option_btn = Gtk.Button(label=i18n.tr("poll_add_option"))
        self.add_option_btn.add_css_class("flat")
        self.add_option_btn.set_icon_name("list-add-symbolic")
        self.add_option_btn.connect("clicked", lambda *_: self._add_option_row())
        self.options_group.set_header_suffix(self.add_option_btn)
        root.append(self.options_group)

        self._add_option_row()
        self._add_option_row()

        # Settings group (Anonymous hidden/forced True for Channels matching Shad Web)
        settings_group = Adw.PreferencesGroup(title=i18n.tr("poll_settings_group"))
        self.anon_switch = Adw.SwitchRow(title=i18n.tr("poll_anonymous_switch"))
        self.anon_switch.set_active(True)
        self.anon_switch.set_visible(self.chat_type != "Channel")
        settings_group.add(self.anon_switch)

        self.multi_switch = Adw.SwitchRow(title=i18n.tr("poll_multiple_switch"))
        self.multi_switch.set_active(False)
        self.multi_switch.connect("notify::active", self._on_multi_toggled)
        settings_group.add(self.multi_switch)

        self.quiz_switch = Adw.SwitchRow(
            title=i18n.tr("poll_quiz_switch"),
            subtitle=i18n.tr("poll_quiz_desc"),
        )
        self.quiz_switch.set_active(False)
        self.quiz_switch.connect("notify::active", self._on_quiz_toggled)
        settings_group.add(self.quiz_switch)
        root.append(settings_group)

        # Quiz group (Correct Answer + optional Explanation)
        self.quiz_group = Adw.PreferencesGroup(title=i18n.tr("poll_type_quiz"))
        self.quiz_group.set_visible(False)

        self.correct_row = Adw.ComboRow(title=i18n.tr("poll_correct_answer"))
        self.quiz_group.add(self.correct_row)

        self.explanation_row = Adw.EntryRow(title=i18n.tr("poll_explanation_label"))
        self.quiz_group.add(self.explanation_row)
        root.append(self.quiz_group)

        clamp.set_child(root)
        scroll.set_child(clamp)
        toolbar.set_content(scroll)
        self.toast_overlay.set_child(toolbar)
        self.set_child(self.toast_overlay)

    def _on_question_changed(self, row: Adw.EntryRow) -> None:
        txt = row.get_text()
        if len(txt) > self.MAX_QUESTION_LEN:
            row.set_text(txt[: self.MAX_QUESTION_LEN])
        self._refresh_form_state()

    def _add_option_row(self, initial_text: str = "") -> None:
        if len(self._option_rows) >= self.MAX_OPTIONS:
            return
        idx = len(self._option_rows) + 1
        row = Adw.EntryRow(title=i18n.tr("poll_option_placeholder", n=format_digits(idx)))
        if initial_text:
            row.set_text(initial_text)
        row.connect("changed", self._on_option_changed)

        rem_btn = Gtk.Button.new_from_icon_name("list-remove-symbolic")
        rem_btn.add_css_class("flat")
        rem_btn.add_css_class("circular")
        rem_btn.set_valign(Gtk.Align.CENTER)
        rem_btn.connect("clicked", lambda *_b, r=row: self._remove_option_row(r))
        row.add_suffix(rem_btn)

        self.options_group.add(row)
        self._option_rows.append(row)
        self._option_remove_btns.append(rem_btn)
        self._refresh_option_labels()
        self._refresh_form_state()

    def _remove_option_row(self, row: Adw.EntryRow) -> None:
        if len(self._option_rows) <= 2 or row not in self._option_rows:
            return
        idx = self._option_rows.index(row)
        self._option_rows.pop(idx)
        self._option_remove_btns.pop(idx)
        self.options_group.remove(row)
        self._refresh_option_labels()
        self._refresh_form_state()

    def _refresh_option_labels(self) -> None:
        can_remove = len(self._option_rows) > 2
        for i, (r, btn) in enumerate(zip(self._option_rows, self._option_remove_btns), start=1):
            r.set_title(i18n.tr("poll_option_placeholder", n=format_digits(i)))
            btn.set_visible(can_remove)
        self.add_option_btn.set_sensitive(len(self._option_rows) < self.MAX_OPTIONS)

    def _on_option_changed(self, row: Adw.EntryRow) -> None:
        txt = row.get_text()
        if len(txt) > self.MAX_OPTION_LEN:
            row.set_text(txt[: self.MAX_OPTION_LEN])
        self._refresh_form_state()

    def _on_multi_toggled(self, sw: Adw.SwitchRow, _p: Any) -> None:
        if self._syncing_switches:
            return
        if sw.get_active() and self.quiz_switch.get_active():
            self._syncing_switches = True
            self.quiz_switch.set_active(False)
            self._syncing_switches = False
            self.quiz_group.set_visible(False)
        self._refresh_form_state()

    def _on_quiz_toggled(self, sw: Adw.SwitchRow, _p: Any) -> None:
        active = sw.get_active()
        if not self._syncing_switches and active and self.multi_switch.get_active():
            self._syncing_switches = True
            self.multi_switch.set_active(False)
            self._syncing_switches = False
        self.quiz_group.set_visible(active)
        self._refresh_form_state()

    def _non_empty_options(self) -> list[str]:
        return [r.get_text().strip() for r in self._option_rows if r.get_text().strip()]

    def _refresh_form_state(self) -> None:
        if not hasattr(self, "correct_row"):
            return
        opts = self._non_empty_options()
        prev_sel = self.correct_row.get_selected()
        labels = opts if opts else [i18n.tr("poll_option_placeholder", n=format_digits(1))]
        self.correct_row.set_model(Gtk.StringList.new(labels))
        if opts and 0 <= prev_sel < len(opts):
            self.correct_row.set_selected(prev_sel)
        else:
            self.correct_row.set_selected(0)

        q_ok = bool(self.question_row.get_text().strip())
        valid = q_ok and len(opts) >= 2 and not self._submitting
        self.create_btn.set_sensitive(valid)

    def _submit(self) -> None:
        q = self.question_row.get_text().strip()
        opts = self._non_empty_options()
        if not q or len(opts) < 2:
            self.toast_overlay.add_toast(
                plain_toast(i18n.tr("poll_need_question_and_options"))
            )
            return

        is_quiz = self.quiz_switch.get_active()
        is_anon = True if self.chat_type == "Channel" else self.anon_switch.get_active()
        allows_multi = False if is_quiz else self.multi_switch.get_active()
        correct_idx = self.correct_row.get_selected() if is_quiz else None
        if is_quiz and (correct_idx is None or correct_idx >= len(opts)):
            correct_idx = 0
        explanation = self.explanation_row.get_text().strip() if is_quiz else ""

        self._submitting = True
        self._refresh_form_state()

        def worker() -> None:
            try:
                res = self.client.create_poll(
                    self.object_guid,
                    q,
                    opts,
                    poll_type="Quiz" if is_quiz else "Regular",
                    is_anonymous=is_anon,
                    allows_multiple_answers=allows_multi,
                    correct_option_index=correct_idx,
                    explanation=explanation,
                )
                GLib.idle_add(self._on_done, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_done, None, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_done(self, res: dict[str, Any] | None, err: str | None) -> bool:
        self._submitting = False
        self._refresh_form_state()
        if err:
            self.toast_overlay.add_toast(plain_toast(err))
            return False
        if self.get_parent() is not None:
            self.close()
        if isinstance(res, dict):
            self._on_created(res)
        return False
