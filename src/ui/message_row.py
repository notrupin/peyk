"""Message bubble widget with right-click context menu, reactions, polls, and rich cards."""

from __future__ import annotations

import base64
import html
from pathlib import Path
import re
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .. import i18n
from ..formatting import render_rich_text_markup
from ..jalali import format_digits, format_message_time
from ..models import (
    extract_message_preview,
    file_inline_duration_seconds,
    format_duration,
    format_event_text,
    format_file_size,
    get_object_display_name,
)
from ..storage import MediaCache
from .helpers import open_external_uri
from .media_viewer import (
    AudioPlaybackController,
    dispose_media_stream,
    format_media_timestamp,
    infer_file_extension,
)

DEFAULT_REACTIONS = [
    {"reaction_id": "1", "emoji": "👍"},
    {"reaction_id": "2", "emoji": "❤️"},
    {"reaction_id": "3", "emoji": "😂"},
    {"reaction_id": "4", "emoji": "😭"},
    {"reaction_id": "5", "emoji": "🙏"},
    {"reaction_id": "6", "emoji": "🔥"},
    {"reaction_id": "7", "emoji": "👏"},
]


def linkify_markup(text: str) -> str:
    """Escape text for Pango markup and turn HTTP(S) URLs/mentions/hashtags into clickable links."""
    return render_rich_text_markup(text, None)


class MessageBubble(Gtk.Box):
    """Visual representation of one Shad message inside the conversation pane."""

    def __init__(
        self,
        msg: dict[str, Any],
        *,
        chat_type: str,
        my_user_guid: str,
        abs_map: dict[str, dict[str, Any]],
        messages_by_id: dict[str, dict[str, Any]],
        on_download_media: Callable[[dict[str, Any], Gtk.Button | None, Gtk.Picture | None], None],
        on_reply_clicked: Callable[[dict[str, Any]], None] | None = None,
        on_context_action: Callable[[dict[str, Any], str, Any], None] | None = None,
        on_sender_clicked: Callable[[str], None] | None = None,
        media_cache: MediaCache | None = None,
        texture_cache: dict[str, Gdk.Texture] | None = None,
        audio_controller: AudioPlaybackController | None = None,
        on_open_media: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
        on_open_external: Callable[[dict[str, Any], Gtk.Button | None], None] | None = None,
        available_reactions: list[dict[str, Any]] | None = None,
        can_reply: bool = True,
        can_edit: bool = False,
        can_pin: bool = False,
        is_pinned: bool = False,
        grouped_with_prev: bool = False,
        is_read: bool | None = None,
        on_jump_to_message: Callable[[str], None] | None = None,
        on_link_activated: Callable[[str, dict[str, Any]], bool] | None = None,
        selection_mode: bool = False,
        is_selected: bool = False,
        on_selection_toggled: Callable[[str, bool], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.msg = msg
        self.chat_type = chat_type
        self.my_user_guid = my_user_guid
        self.message_id = str(msg.get("message_id") or "")
        self._on_context_action = on_context_action
        self._available_reactions = available_reactions or DEFAULT_REACTIONS
        self._can_reply = can_reply
        self._can_edit = can_edit
        self._can_pin = can_pin
        self._is_pinned = is_pinned
        self._grouped_with_prev = grouped_with_prev
        self._media_cache = media_cache
        self._texture_cache = texture_cache
        self._audio_controller = audio_controller
        self._on_open_media = on_open_media
        self._on_open_external = on_open_external
        self._on_jump_to_message = on_jump_to_message
        self._on_link_activated = on_link_activated
        self._on_selection_toggled = on_selection_toggled
        self._dl_btn: Gtk.Button | None = None
        self._dl_picture: Gtk.Picture | None = None
        self._sticker_picture: Gtk.Picture | None = None
        self._sticker_fallback: Gtk.Label | None = None
        self._media_refresh_cb: Callable[[], None] | None = None
        self._gif_stream: Gtk.MediaFile | None = None
        self._on_download_media = on_download_media
        self._poll_widget: Gtk.Widget | None = None
        self._reactions_widget: Gtk.Widget | None = None
        self._receipt_lbl: Gtk.Label | None = None
        self._select_updating = False
        self._select_check: Gtk.CheckButton | None = None
        self._highlight_timer: int | None = None

        self.set_margin_top(1 if grouped_with_prev else 8)
        self.set_margin_bottom(2)
        self.set_margin_start(8)
        self.set_margin_end(8)

        if msg.get("event_data"):
            self.set_halign(Gtk.Align.CENTER)
            pill = Gtk.Label(label=format_event_text(msg.get("event_data"), abs_map))
            pill.set_wrap(True)
            pill.set_justify(Gtk.Justification.CENTER)
            pill.add_css_class("event-pill")
            self.append(pill)
            return

        author_guid = str(msg.get("author_object_guid") or "")
        self._is_outgoing = bool(
            my_user_guid and author_guid == my_user_guid and chat_type != "Channel"
        )

        self.set_halign(Gtk.Align.END if self._is_outgoing else Gtk.Align.START)

        if self.message_id:
            chk = Gtk.CheckButton()
            chk.set_valign(Gtk.Align.CENTER)
            chk.set_active(bool(is_selected))
            chk.set_visible(bool(selection_mode))
            chk.connect("toggled", self._on_select_check_toggled)
            self._select_check = chk
            self.append(chk)

        author_obj = abs_map.get(author_guid)
        author_name = (msg.get("author_title") or "").strip() or get_object_display_name(
            author_obj, author_guid, my_user_guid=my_user_guid
        )

        if not self._is_outgoing and chat_type == "Group":
            if grouped_with_prev:
                self.avatar = None
                spacer = Gtk.Box()
                spacer.set_size_request(30, 1)
                self.append(spacer)
            else:
                self.avatar = Adw.Avatar(size=30, text=author_name, show_initials=True)
                self.avatar.set_valign(Gtk.Align.END)
                if on_sender_clicked is not None and author_guid:
                    av_click = Gtk.GestureClick()
                    av_click.connect("pressed", lambda *_a, g=author_guid: on_sender_clicked(g))
                    self.avatar.add_controller(av_click)
                self.append(self.avatar)
        else:
            self.avatar = None

        bubble = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bubble.add_css_class("bubble-outgoing" if self._is_outgoing else "bubble-incoming")

        # Sender header in groups (omitted on consecutive messages from same speaker)
        if not self._is_outgoing and chat_type == "Group" and author_name and not grouped_with_prev:
            sender_lbl = Gtk.Label(label=author_name, xalign=0.0)
            sender_lbl.add_css_class("sender-name")
            sender_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            if on_sender_clicked is not None and author_guid:
                s_click = Gtk.GestureClick()
                s_click.connect("pressed", lambda *_a, g=author_guid: on_sender_clicked(g))
                sender_lbl.add_controller(s_click)
            bubble.append(sender_lbl)

        # Forwarded attribution
        fwd = msg.get("forwarded_from")
        if isinstance(fwd, dict):
            fwd_guid = str(fwd.get("object_guid") or "")
            fwd_name = (
                fwd.get("object_title")
                or get_object_display_name(abs_map.get(fwd_guid), fwd_guid)
            )
            fwd_lbl = Gtk.Label(
                label=i18n.tr("forwarded_from", name=fwd_name),
                xalign=0.0,
            )
            fwd_lbl.add_css_class("forward-label")
            fwd_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            bubble.append(fwd_lbl)

        # Reply quote
        reply_mid = msg.get("reply_to_message_id")
        if reply_mid:
            reply_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            reply_box.add_css_class("reply-box")
            ref_msg = messages_by_id.get(str(reply_mid))
            if ref_msg:
                ref_author_guid = str(ref_msg.get("author_object_guid") or "")
                ref_author = (ref_msg.get("author_title") or "").strip() or get_object_display_name(
                    abs_map.get(ref_author_guid),
                    ref_author_guid,
                    my_user_guid=my_user_guid,
                )
                ref_preview = extract_message_preview(ref_msg, abs_map)
            else:
                ref_author = i18n.tr("reply_to_msg")
                ref_preview = i18n.tr("msg_id_label", id=format_digits(reply_mid))
            r_author_lbl = Gtk.Label(label=ref_author, xalign=0.0)
            r_author_lbl.add_css_class("sender-name")
            r_author_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            r_prev_lbl = Gtk.Label(label=ref_preview, xalign=0.0)
            r_prev_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            r_prev_lbl.add_css_class("dim-label")
            reply_box.append(r_author_lbl)
            reply_box.append(r_prev_lbl)
            if self._on_jump_to_message is not None:
                reply_box.add_css_class("reply-box-clickable")
                r_click = Gtk.GestureClick()
                r_click.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
                r_click.connect("pressed", lambda *_a, target=str(reply_mid): self._on_jump_to_message(target))  # type: ignore[misc]
                reply_box.add_controller(r_click)
            bubble.append(reply_box)

        # File / Image / Voice / Video attachment
        fi = msg.get("file_inline")
        if isinstance(fi, dict):
            bubble.append(self._build_file_card(fi, on_download_media))

        # Sticker (real image + aspect ratio when file descriptor is present, emoji fallback)
        sticker = msg.get("sticker")
        if isinstance(sticker, dict):
            bubble.append(self._build_sticker_card(sticker))

        # Poll
        poll = msg.get("poll")
        if isinstance(poll, dict):
            self._poll_widget = self._build_poll_card(poll)
            bubble.append(self._poll_widget)

        # Live broadcast card
        live_data = msg.get("live_data")
        if isinstance(live_data, dict):
            bubble.append(self._build_live_card(live_data))

        # Contact / Location
        if isinstance(msg.get("contact_message"), dict):
            cm = msg["contact_message"]
            cname = f"{cm.get('first_name', '')} {cm.get('last_name', '')}".strip()
            cphone = cm.get("phone_number") or ""
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            card.add_css_class("media-card")
            cname_lbl = Gtk.Label(label=f"👤 {cname or i18n.tr('contact_default')}", xalign=0.0)
            cname_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            cname_lbl.set_max_width_chars(28)
            card.append(cname_lbl)
            if cphone:
                cphone_lbl = Gtk.Label(label=cphone, xalign=0.0)
                cphone_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                cphone_lbl.set_max_width_chars(28)
                card.append(cphone_lbl)
            bubble.append(card)

        if isinstance(msg.get("location"), dict):
            loc = msg["location"]
            lat = loc.get("latitude")
            lon = loc.get("longitude")
            loc_lbl = Gtk.Label(xalign=0.0)
            loc_lbl.set_wrap(True)
            loc_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            loc_lbl.set_use_markup(True)
            url = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=15/{lat}/{lon}"
            loc_lbl.set_markup(
                f'📍 <a href="{html.escape(url, quote=True)}">'
                f"{html.escape(i18n.tr('location_label', lat=lat, lon=lon))}</a>"
            )
            bubble.append(loc_lbl)

        # Main text body (with Shad meta_data_parts rich formatting & clickable mentions/tags/links)
        text = (msg.get("text") or "").strip()
        if text:
            body_lbl = Gtk.Label(xalign=0.0)
            body_lbl.set_wrap(True)
            body_lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            body_lbl.set_selectable(True)
            body_lbl.set_max_width_chars(46)
            body_lbl.add_css_class("msg-body-text")
            body_lbl.set_use_markup(True)
            body_lbl.set_markup(render_rich_text_markup(msg.get("text") or "", msg.get("metadata")))
            if self._on_link_activated is not None:
                body_lbl.connect(
                    "activate-link",
                    lambda _lbl, uri: self._on_link_activated(uri, self.msg),  # type: ignore[misc]
                )
            bubble.append(body_lbl)

        # Reactions (interactive clickable toggle pills)
        reactions_box = self._build_reactions_box(msg.get("reactions"))
        if reactions_box is not None:
            self._reactions_widget = reactions_box
            bubble.append(reactions_box)

        # Footer (time, edited, signature, views, outgoing read checkmarks)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        footer.set_halign(Gtk.Align.END)
        self._footer_widget = footer

        if msg.get("author_signature"):
            sig_lbl = Gtk.Label(label=str(msg["author_signature"]))
            sig_lbl.add_css_class("msg-meta")
            sig_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            sig_lbl.set_max_width_chars(20)
            footer.append(sig_lbl)

        count_seen = msg.get("count_seen")
        if isinstance(count_seen, int) and count_seen > 0 and chat_type == "Channel":
            seen_lbl = Gtk.Label(label=f"👁 {format_digits(count_seen)}")
            seen_lbl.add_css_class("msg-meta")
            footer.append(seen_lbl)

        if msg.get("is_edited"):
            ed_lbl = Gtk.Label(label=i18n.tr("edited"))
            ed_lbl.add_css_class("msg-meta")
            footer.append(ed_lbl)

        time_lbl = Gtk.Label(label=format_message_time(msg.get("time")))
        time_lbl.add_css_class("msg-meta")
        footer.append(time_lbl)

        receipt_lbl = Gtk.Label()
        self._receipt_lbl = receipt_lbl
        footer.append(receipt_lbl)
        self.set_read_receipt(is_read)

        bubble.append(footer)

        # Bot inline keypad buttons (Simple & Link buttons)
        inline_kp = msg.get("inline_keypad")
        if isinstance(inline_kp, dict) and isinstance(inline_kp.get("rows"), list):
            kp_widget = self._build_inline_keypad(inline_kp["rows"])
            if kp_widget is not None:
                bubble.append(kp_widget)

        self.append(bubble)

        if self._on_context_action is not None:
            gesture = Gtk.GestureClick(button=3)
            gesture.connect("pressed", lambda g, n, x, y: self._on_right_click(bubble, x, y))
            bubble.add_controller(gesture)
        self._bubble_widget = bubble

    def _on_select_check_toggled(self, btn: Gtk.CheckButton) -> None:
        if self._select_updating or self._on_selection_toggled is None or not self.message_id:
            return
        self._on_selection_toggled(self.message_id, btn.get_active())

    def set_selection_mode(self, active: bool, selected: bool = False) -> None:
        if self._select_check is None:
            return
        self._select_updating = True
        try:
            self._select_check.set_active(bool(selected))
            self._select_check.set_visible(bool(active))
        finally:
            self._select_updating = False

    def set_read_receipt(self, is_read: bool | None) -> None:
        """Show ✓ (sent) or ✓✓ (read) on outgoing messages cleanly without full rebuild."""
        if self._receipt_lbl is None:
            return
        self._receipt_lbl.remove_css_class("msg-read-check")
        self._receipt_lbl.remove_css_class("msg-sent-check")
        if is_read is None or not self._is_outgoing:
            self._receipt_lbl.set_visible(False)
            return
        self._receipt_lbl.set_visible(True)
        if is_read:
            self._receipt_lbl.set_text("✓✓")
            self._receipt_lbl.add_css_class("msg-read-check")
        else:
            self._receipt_lbl.set_text("✓")
            self._receipt_lbl.add_css_class("msg-sent-check")

    def highlight(self, duration_ms: int = 1400) -> None:
        """Briefly highlight this bubble when jumped to via reply, pin, or search."""
        if self._highlight_timer is not None:
            GLib.source_remove(self._highlight_timer)
            self._highlight_timer = None
        self.add_css_class("jump-highlight")

        def clear() -> bool:
            self._highlight_timer = None
            self.remove_css_class("jump-highlight")
            return False

        self._highlight_timer = GLib.timeout_add(duration_ms, clear)

    def _build_reactions_box(self, reactions: Any) -> Gtk.Widget | None:
        if not isinstance(reactions, list) or not reactions:
            return None
        emoji_by_id = {
            str(a.get("reaction_id") or ""): str(a.get("emoji") or a.get("title") or "")
            for a in self._available_reactions
            if isinstance(a, dict)
        }
        r_box = Gtk.FlowBox()
        r_box.set_selection_mode(Gtk.SelectionMode.NONE)
        r_box.set_column_spacing(4)
        r_box.set_row_spacing(4)
        r_box.set_max_children_per_line(8)
        for r in reactions:
            count = r.get("count") or 0
            if count <= 0:
                continue
            rid = str(r.get("reaction_id") or "")
            emoji = r.get("emoji") or r.get("title") or emoji_by_id.get(rid) or f"#{rid}"
            is_mine = bool(r.get("is_mine") or r.get("is_chosen"))
            chip = Gtk.ToggleButton(label=f"{emoji} {format_digits(count)}")
            chip.add_css_class("pill")
            chip.add_css_class("reaction-pill")
            chip.set_active(is_mine)
            if self._on_context_action is not None and rid:
                chip.connect(
                    "toggled",
                    lambda _b, r_id=rid, mine=is_mine: self._on_context_action(
                        self.msg,
                        "react",
                        {"reaction_id": r_id, "action": "Remove" if mine else "Add"},
                    ),
                )
            else:
                chip.set_sensitive(False)
            r_box.append(chip)
        return r_box if r_box.get_first_child() is not None else None

    def update_reactions(self, reactions: list[dict[str, Any]]) -> None:
        """Replace reaction chips in-place without rebuilding the whole conversation."""
        self.msg["reactions"] = reactions
        new_box = self._build_reactions_box(reactions)
        if self._reactions_widget is not None and self._reactions_widget.get_parent() is self._bubble_widget:
            self._bubble_widget.remove(self._reactions_widget)
        self._reactions_widget = new_box
        if new_box is not None:
            # Place right before footer
            prev = self._footer_widget.get_prev_sibling()
            if prev is not None:
                self._bubble_widget.insert_child_after(new_box, prev)
            else:
                self._bubble_widget.prepend(new_box)

    def update_poll_status(self, poll_status: dict[str, Any]) -> None:
        """Update poll widget in-place after voting or refreshing."""
        poll = self.msg.get("poll")
        if not isinstance(poll, dict):
            return
        poll["poll_status"] = poll_status
        new_card = self._build_poll_card(poll)
        old_card = self._poll_widget
        if old_card is not None and old_card.get_parent() is self._bubble_widget:
            prev = old_card.get_prev_sibling()
            self._bubble_widget.remove(old_card)
            self._bubble_widget.insert_child_after(new_card, prev)
        self._poll_widget = new_card

    def _build_inline_keypad(self, rows: list[Any]) -> Gtk.Widget | None:
        kp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for row_obj in rows:
            btns = row_obj.get("buttons") if isinstance(row_obj, dict) else None
            if not isinstance(btns, list) or not btns:
                continue
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            row_box.set_homogeneous(True)
            for b in btns:
                if not isinstance(b, dict):
                    continue
                btype = str(b.get("type") or "Simple")
                label = str(b.get("button_text") or "").strip()
                if not label:
                    continue
                btn = Gtk.Button()
                btn_lbl = Gtk.Label(label=label)
                btn_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                btn_lbl.set_max_width_chars(18)
                btn.set_child(btn_lbl)
                btn.set_tooltip_text(label)
                btn.add_css_class("inline-keypad-btn")
                if btype == "Link":
                    url = str(((b.get("button_link") or {}).get("url")) or b.get("url") or "")
                    if url:
                        btn.connect(
                            "clicked",
                            lambda b, u=url: open_external_uri(b, u),
                        )
                elif btype == "Simple" and self._on_context_action is not None:
                    btn.connect(
                        "clicked",
                        lambda *_b, data=b: self._on_context_action(self.msg, "bot_button", data),  # type: ignore[misc]
                    )
                else:
                    btn.set_sensitive(False)
                row_box.append(btn)
            if row_box.get_first_child() is not None:
                kp_box.append(row_box)
        return kp_box if kp_box.get_first_child() is not None else None

    def _resolve_sticker_cache(
        self,
        sticker: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], Path | None] | None:
        sfile = sticker.get("file") if isinstance(sticker, dict) and isinstance(sticker.get("file"), dict) else None
        if not sfile or not sfile.get("file_id"):
            return None
        sfile_desc = {**sfile, "type": "Image"}
        sfid = str(sfile.get("file_id") or "")
        cached_path: Path | None = None
        if self._media_cache is not None and sfid:
            ext = infer_file_extension(sfile_desc)
            cand = self._media_cache.path_for(sfid, ext)
            if cand.exists():
                cached_path = cand
        return sfile_desc, cached_path

    def _build_sticker_card(self, sticker: dict[str, Any]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        emoji = str(sticker.get("emoji_character") or "🧩")
        resolved = self._resolve_sticker_cache(sticker)
        if resolved is not None:
            sfile_desc, cached_path = resolved
            try:
                ratio = float(sticker.get("w_h_ratio") or 1.0)
            except (TypeError, ValueError):
                ratio = 1.0
            ratio = max(0.4, min(2.5, ratio))
            w = 148
            h = max(64, min(180, int(round(w / ratio))))
            pic = Gtk.Picture()
            pic.add_css_class("sticker-picture")
            pic.set_content_fit(Gtk.ContentFit.CONTAIN)
            pic.set_size_request(w, h)
            pic.set_visible(False)
            self._sticker_picture = pic

            fallback = Gtk.Label(label=f"{emoji}  [{i18n.tr('sticker_label')}]", xalign=0.0)
            fallback.add_css_class("title-3")
            fallback.set_wrap(True)
            self._sticker_fallback = fallback

            box.append(pic)
            box.append(fallback)

            sfid = str(sfile_desc.get("file_id") or "")
            tex = (
                self._texture_cache.get(f"img:{sfid}")
                if (self._texture_cache is not None and sfid)
                else None
            )
            if tex is not None:
                self._apply_image_texture(pic, tex, sfid)
            elif cached_path is not None:
                self._attach_cached_visual(pic, sfile_desc, cached_path)
            elif sfile_desc.get("dc_id") is not None and sfile_desc.get("access_hash_rec"):
                # Auto-fetch small sticker image asynchronously via parent download callback
                self._on_download_media(sfile_desc, None, pic)
            return box

        st_lbl = Gtk.Label(
            label=f"{emoji}  [{i18n.tr('sticker_label')}]",
            xalign=0.0,
        )
        st_lbl.add_css_class("title-3")
        st_lbl.set_wrap(True)
        box.append(st_lbl)
        return box

    def _on_right_click(self, anchor: Gtk.Widget, x: float, y: float) -> None:
        popover = self.build_context_popover(anchor, x, y)
        if popover is not None and anchor.get_root() is not None:
            popover.popup()

    def build_context_popover(
        self,
        anchor: Gtk.Widget | None = None,
        x: float = 0.0,
        y: float = 0.0,
    ) -> Gtk.Popover | None:
        """Build the right-click context menu popover (reactions + message actions)."""
        if not self._on_context_action:
            return None
        target = anchor or self._bubble_widget
        popover = Gtk.Popover()
        popover.set_has_arrow(False)
        popover.set_parent(target)
        popover.connect(
            "closed",
            lambda p: GLib.idle_add(
                lambda pop=p: (pop.unparent(), False)[1] if pop.get_parent() is not None else False
            ),
        )

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        # Quick reaction bar
        react_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        existing_reactions = {
            str(r.get("reaction_id")): bool(r.get("is_mine") or r.get("is_chosen"))
            for r in (self.msg.get("reactions") or [])
            if isinstance(r, dict)
        }
        for r_item in self._available_reactions[:8]:
            rid = str(r_item.get("reaction_id") or "")
            emoji = str(r_item.get("emoji") or r_item.get("title") or "")
            if not rid or not emoji:
                continue
            rbtn = Gtk.Button(label=emoji)
            rbtn.add_css_class("flat")
            rbtn.add_css_class("ctx-reaction-btn")
            is_mine = existing_reactions.get(rid, False)
            if is_mine:
                rbtn.add_css_class("suggested-action")
            rbtn.connect(
                "clicked",
                lambda *_b, r_id=rid, mine=is_mine: (
                    popover.popdown(),
                    self._on_context_action(
                        self.msg,
                        "react",
                        {"reaction_id": r_id, "action": "Remove" if mine else "Add"},
                    ),
                ),
            )
            react_row.append(rbtn)
        if react_row.get_first_child() is not None:
            box.append(react_row)
            box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        def add_item(label: str, icon_name: str, action: str, payload: Any = None, destructive: bool = False) -> None:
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
            btn.connect(
                "clicked",
                lambda *_: (
                    popover.popdown(),
                    self._on_context_action(self.msg, action, payload),
                ),
            )
            box.append(btn)

        if self._can_reply:
            add_item(i18n.tr("reply_tooltip"), "mail-reply-sender-symbolic", "reply")
        if (self.msg.get("text") or "").strip():
            add_item(i18n.tr("msg_copy"), "edit-copy-symbolic", "copy")
        if self.chat_type in ("Channel", "Group"):
            add_item(i18n.tr("msg_copy_link"), "mail-forward-symbolic", "copy_link")
        add_item(i18n.tr("msg_forward"), "mail-forward-symbolic", "forward")
        if self._can_edit and (self.msg.get("text") or "").strip() and not self.msg.get("forwarded_from"):
            add_item(i18n.tr("msg_edit"), "document-edit-symbolic", "edit")
        if self._can_pin:
            add_item(
                i18n.tr("msg_unpin") if self._is_pinned else i18n.tr("msg_pin"),
                "view-pin-symbolic",
                "unpin" if self._is_pinned else "pin",
            )
        if isinstance(self.msg.get("file_inline"), dict):
            if self._dl_btn is not None:
                add_item(
                    i18n.tr("download"),
                    "mail-attachment-symbolic",
                    "download",
                    (self._dl_btn, self._dl_picture),
                )
            if self._on_open_external is not None:
                add_item(
                    i18n.tr("open_external_btn"),
                    "document-open-symbolic",
                    "open_external",
                )
            if str((self.msg.get("file_inline") or {}).get("type") or "") == "Gif":
                add_item(
                    i18n.tr("gif_save_action"),
                    "document-save-symbolic",
                    "save_gif",
                )
        if self.message_id:
            add_item(i18n.tr("msg_select"), "selection-mode-symbolic", "select")
        if self.chat_type == "Group" and self._is_outgoing:
            add_item(i18n.tr("msg_seen_by"), "system-users-symbolic", "seen_by")
        add_item(i18n.tr("msg_delete"), "user-trash-symbolic", "delete", destructive=True)

        popover.set_child(box)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        popover.set_pointing_to(rect)
        return popover

    def refresh_media_state(self) -> None:
        """Refresh inline preview/playback widgets after media download or cache change."""
        if self._media_refresh_cb is not None:
            self._media_refresh_cb()
        if self._sticker_picture is not None:
            resolved = self._resolve_sticker_cache(self.msg.get("sticker"))
            if resolved is not None:
                sfile_desc, cand = resolved
                sfid = str(sfile_desc.get("file_id") or "")
                tex = (
                    self._texture_cache.get(f"img:{sfid}")
                    if (self._texture_cache is not None and sfid)
                    else None
                )
                if tex is not None:
                    self._apply_image_texture(self._sticker_picture, tex, sfid)
                elif cand is not None:
                    self._attach_cached_visual(self._sticker_picture, sfile_desc, cand)

    def _cached_media_path(self, fi: dict[str, Any]) -> Path | None:
        file_id = str(fi.get("file_id") or "")
        if self._media_cache is None or not file_id:
            return None
        path = self._media_cache.path_for(file_id, infer_file_extension(fi))
        return path if path.exists() else None

    def _clear_gif_stream(self) -> None:
        if self._gif_stream is not None:
            dispose_media_stream(self._gif_stream)
            self._gif_stream = None

    def _apply_image_texture(
        self,
        picture: Gtk.Picture,
        tex: Gdk.Texture,
        file_id: str = "",
    ) -> None:
        if file_id and self._texture_cache is not None:
            self._texture_cache[f"img:{file_id}"] = tex
        picture.set_paintable(tex)
        picture.set_visible(True)
        if picture is self._sticker_picture and self._sticker_fallback is not None:
            self._sticker_fallback.set_visible(False)

    def _attach_cached_visual(
        self,
        picture: Gtk.Picture,
        fi: dict[str, Any],
        path: Path,
        *,
        play_gif_now: bool = False,
    ) -> None:
        ftype = str(fi.get("type") or "")
        file_id = str(fi.get("file_id") or "")
        if ftype == "Gif":
            if play_gif_now:
                self._clear_gif_stream()
                stream = Gtk.MediaFile.new_for_filename(str(path))
                stream.set_loop(True)
                stream.set_muted(True)
                if stream.get_error() is None:
                    self._gif_stream = stream
                    picture.set_paintable(stream)
                    picture.set_visible(True)
                    stream.play()
                    return
            # Defer creating GStreamer MediaFile until mapped onto the screen
            picture.set_visible(True)
            return

        cache_key = f"img:{file_id}" if file_id else ""
        if cache_key and self._texture_cache is not None and cache_key in self._texture_cache:
            self._apply_image_texture(picture, self._texture_cache[cache_key], file_id)
            return
        try:
            raw = path.read_bytes()
            try:
                tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(raw))
            except Exception:
                tex = Gdk.Texture.new_from_filename(str(path))
            self._apply_image_texture(picture, tex, file_id)
        except Exception:
            pass

    def _build_file_card(
        self,
        fi: dict[str, Any],
        on_download_media: Callable[[dict[str, Any], Gtk.Button, Gtk.Picture | None], None],
    ) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.add_css_class("media-card")

        picture: Gtk.Picture | None = None
        ftype = str(fi.get("type") or "File")
        file_id = str(fi.get("file_id") or "")
        dur_sec = file_inline_duration_seconds(fi)
        dur_str = format_duration(dur_sec) if dur_sec > 0 else ""
        cached_path = self._cached_media_path(fi)

        if ftype in ("Image", "Gif", "Video") or (
            isinstance(fi.get("thumb_inline"), str) and fi.get("thumb_inline")
        ):
            thumb_overlay = Gtk.Overlay()
            picture = Gtk.Picture()
            picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            picture.set_size_request(190, 135)
            picture.set_visible(False)

            thumb_b64 = fi.get("thumb_inline")
            if isinstance(thumb_b64, str) and thumb_b64:
                tkey = f"thumb:{file_id}" if file_id else ""
                tex = self._texture_cache.get(tkey) if (tkey and self._texture_cache is not None) else None
                if tex is None:
                    try:
                        raw_b64 = thumb_b64.split(",", 1)[-1]
                        thumb_bytes = base64.b64decode(raw_b64)
                        tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(thumb_bytes))
                        if tkey and self._texture_cache is not None:
                            self._texture_cache[tkey] = tex
                    except Exception:
                        tex = None
                if tex is not None:
                    picture.set_paintable(tex)
                    picture.set_visible(True)

            thumb_overlay.set_child(picture)

            if ftype == "Video":
                play_badge = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
                play_badge.add_css_class("osd")
                play_badge.add_css_class("circular")
                play_badge.add_css_class("media-thumb-overlay-badge")
                play_badge.set_halign(Gtk.Align.CENTER)
                play_badge.set_valign(Gtk.Align.CENTER)
                thumb_overlay.add_overlay(play_badge)
                if dur_str:
                    dur_pill = Gtk.Label(label=dur_str)
                    dur_pill.add_css_class("media-duration-badge")
                    dur_pill.set_halign(Gtk.Align.START)
                    dur_pill.set_valign(Gtk.Align.END)
                    dur_pill.set_margin_start(6)
                    dur_pill.set_margin_bottom(6)
                    thumb_overlay.add_overlay(dur_pill)
            elif ftype == "Gif":
                gif_pill = Gtk.Label(label=i18n.tr("file_type_Gif"))
                gif_pill.add_css_class("media-duration-badge")
                gif_pill.set_halign(Gtk.Align.START)
                gif_pill.set_valign(Gtk.Align.START)
                gif_pill.set_margin_start(6)
                gif_pill.set_margin_top(6)
                thumb_overlay.add_overlay(gif_pill)

                def on_gif_mapped(*_a: Any) -> None:
                    p = self._cached_media_path(fi)
                    if p is None:
                        return
                    if self._gif_stream is None:
                        self._attach_cached_visual(picture, fi, p, play_gif_now=True)  # type: ignore[arg-type]
                    elif self._gif_stream.get_error() is None:
                        self._gif_stream.play()

                picture.connect("map", on_gif_mapped)
                picture.connect(
                    "unmap",
                    lambda *_: self._gif_stream.pause() if self._gif_stream is not None else None,
                )
                picture.connect("destroy", lambda *_: self._clear_gif_stream())

            if cached_path is not None and ftype in ("Image", "Gif"):
                self._attach_cached_visual(picture, fi, cached_path, play_gif_now=False)

            if picture.get_visible() or ftype == "Video":
                thumb_click = Gtk.GestureClick()

                def on_thumb_pressed(*_a: Any) -> None:
                    cur_path = self._cached_media_path(fi)
                    if cur_path is not None and self._on_open_media is not None:
                        self._on_open_media(self.msg, fi)
                    elif self._dl_btn is not None:
                        on_download_media(fi, self._dl_btn, picture)

                thumb_click.connect("pressed", on_thumb_pressed)
                thumb_overlay.add_controller(thumb_click)
                box.append(thumb_overlay)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon_name = {
            "Image": "image-x-generic-symbolic",
            "Gif": "image-x-generic-symbolic",
            "Video": "video-x-generic-symbolic",
            "Voice": "audio-input-microphone-symbolic",
            "Music": "audio-x-generic-symbolic",
        }.get(ftype, "text-x-generic-symbolic")

        row.append(Gtk.Image.new_from_icon_name(icon_name))

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        info.set_hexpand(True)

        name = (fi.get("file_name") or "").strip() or (
            fi.get("music_performer") if ftype == "Music" else None
        ) or (
            i18n.tr(f"file_type_{ftype}")
            if ftype in ("Image", "Gif", "Video", "Voice", "Music")
            else i18n.tr("file_type_File")
        )

        name_lbl = Gtk.Label(label=name, xalign=0.0)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        name_lbl.set_max_width_chars(30)
        info.append(name_lbl)

        meta_parts: list[str] = []
        size_str = format_file_size(fi.get("size"))
        if size_str:
            meta_parts.append(size_str)
        if dur_str and ftype in ("Voice", "Video", "Music"):
            meta_parts.append(dur_str)
        meta_lbl = Gtk.Label(label=" · ".join(meta_parts), xalign=0.0)
        meta_lbl.add_css_class("msg-meta")
        meta_lbl.set_visible(bool(meta_parts))
        info.append(meta_lbl)

        row.append(info)

        def primary_btn_label() -> str:
            if ftype in ("Voice", "Music") and self._cached_media_path(fi) is not None:
                return (
                    i18n.tr("media_pause_tooltip")
                    if (
                        self._audio_controller is not None
                        and self._audio_controller.is_active_file(file_id)
                        and self._audio_controller.is_playing
                    )
                    else i18n.tr("media_play_tooltip")
                )
            if ftype in ("Image", "Gif", "Video") and self._cached_media_path(fi) is not None:
                return i18n.tr("open_viewer_btn")
            return i18n.tr("show_download") if ftype in ("Image", "Gif") else i18n.tr("download")

        dl_btn = Gtk.Button(label=primary_btn_label())
        dl_btn.add_css_class("flat")
        if ftype in ("Voice", "Music"):
            dl_btn.set_icon_name(
                "media-playback-pause-symbolic"
                if (
                    self._cached_media_path(fi) is not None
                    and self._audio_controller is not None
                    and self._audio_controller.is_active_file(file_id)
                    and self._audio_controller.is_playing
                )
                else (
                    "media-playback-start-symbolic"
                    if self._cached_media_path(fi) is not None
                    else ""
                )
            )
            if self._cached_media_path(fi) is None:
                dl_btn.set_label(i18n.tr("download"))
        dl_btn.connect("clicked", lambda b: on_download_media(fi, b, picture))
        self._dl_btn = dl_btn
        self._dl_picture = picture
        row.append(dl_btn)

        if self._on_open_external is not None:
            ext_btn = Gtk.Button.new_from_icon_name("document-open-symbolic")
            ext_btn.add_css_class("flat")
            ext_btn.add_css_class("circular")
            ext_btn.set_valign(Gtk.Align.CENTER)
            ext_btn.set_tooltip_text(i18n.tr("open_external_tooltip"))
            ext_btn.connect("clicked", lambda b: self._on_open_external(fi, b))  # type: ignore[misc]
            row.append(ext_btn)

        box.append(row)

        # Inline audio progress scrubber synced with shared AudioPlaybackController
        if ftype in ("Voice", "Music") and self._audio_controller is not None:
            box.add_css_class("media-audio-card")
            scrubber = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.1)
            scrubber.set_draw_value(False)
            scrubber.set_hexpand(True)
            scrubber.set_visible(self._cached_media_path(fi) is not None)
            updating = [False]

            def on_scrub(s: Gtk.Scale) -> None:
                if updating[0] or self._audio_controller is None:
                    return
                if self._audio_controller.is_active_file(file_id):
                    self._audio_controller.seek_seconds(s.get_value())

            scrubber.connect("value-changed", on_scrub)
            box.append(scrubber)

            hint_sec = file_inline_duration_seconds(fi)

            def sync_audio_state() -> None:
                assert self._audio_controller is not None
                cur_cached = self._cached_media_path(fi) is not None
                scrubber.set_visible(cur_cached)
                is_mine = self._audio_controller.is_active_file(file_id)
                playing_mine = is_mine and self._audio_controller.is_playing
                if cur_cached:
                    dl_btn.set_icon_name(
                        "media-playback-pause-symbolic"
                        if playing_mine
                        else "media-playback-start-symbolic"
                    )
                    dl_btn.set_tooltip_text(
                        i18n.tr("media_pause_tooltip")
                        if playing_mine
                        else i18n.tr("media_play_tooltip")
                    )
                else:
                    dl_btn.set_label(i18n.tr("download"))

                updating[0] = True
                try:
                    if is_mine and self._audio_controller.error_message is None:
                        dur = self._audio_controller.duration_sec or hint_sec
                        pos = self._audio_controller.position_sec
                        if dur > 0:
                            scrubber.set_sensitive(True)
                            scrubber.set_range(0.0, dur)
                            scrubber.set_value(min(pos, dur))
                            meta_lbl.set_text(
                                f"{format_media_timestamp(pos)} / {format_media_timestamp(dur)}"
                            )
                            meta_lbl.set_visible(True)
                        else:
                            scrubber.set_sensitive(False)
                    else:
                        scrubber.set_sensitive(False)
                        scrubber.set_range(0.0, 1.0)
                        scrubber.set_value(0.0)
                finally:
                    updating[0] = False

            unsub = self._audio_controller.subscribe(sync_audio_state)
            self.connect("destroy", lambda *_: unsub())
            self._media_refresh_cb = sync_audio_state
            sync_audio_state()
        else:

            def refresh_non_audio() -> None:
                cur_path = self._cached_media_path(fi)
                if cur_path is not None and picture is not None and ftype in ("Image", "Gif"):
                    self._attach_cached_visual(picture, fi, cur_path)
                dl_btn.set_label(primary_btn_label())

            self._media_refresh_cb = refresh_non_audio

        return box

    def _build_poll_card(self, poll: dict[str, Any]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.add_css_class("media-card")

        q = poll.get("question") or i18n.tr("poll_default")
        poll_type = str(poll.get("type") or "Regular")
        is_quiz = poll_type == "Quiz"
        is_anonymous = bool(poll.get("is_anonymous", True))
        allows_multiple = bool(poll.get("allows_multiple_answers", False)) and not is_quiz

        q_lbl = Gtk.Label(label=f"📊 {q}", xalign=0.0)
        q_lbl.set_wrap(True)
        q_lbl.add_css_class("heading")
        box.append(q_lbl)

        status = poll.get("poll_status") or {}
        is_closed = bool(poll.get("is_closed") or status.get("state") == "Closed")

        sub_parts: list[str] = [
            i18n.tr("poll_type_quiz")
            if is_quiz
            else (i18n.tr("poll_type_anonymous") if is_anonymous else i18n.tr("poll_type_public"))
        ]
        if allows_multiple:
            sub_parts.append(i18n.tr("poll_type_multiple"))
        if is_closed:
            sub_parts.append(i18n.tr("poll_closed_label"))
        sub_lbl = Gtk.Label(label=" · ".join(sub_parts), xalign=0.0)
        sub_lbl.add_css_class("msg-meta")
        box.append(sub_lbl)

        # Parse chosen indices from real Shad fields (`selection_index` / `multiple_selections`)
        chosen_indices: set[int] = set()
        raw_multi = status.get("multiple_selections")
        if isinstance(raw_multi, list):
            for x in raw_multi:
                if str(x).lstrip("-").isdigit():
                    chosen_indices.add(int(x))
        raw_sel = status.get("selection_index")
        if raw_sel is not None and str(raw_sel).lstrip("-").isdigit():
            sel_i = int(raw_sel)
            if sel_i >= 0:
                chosen_indices.add(sel_i)

        is_answered = len(chosen_indices) > 0
        show_results = is_answered or is_closed

        # Compute percentages: prefer real `percent_vote_options`, fallback to `selection_index_count_list`
        options = list(poll.get("options") or [])
        percents_raw = status.get("percent_vote_options")
        legacy_counts = status.get("selection_index_count_list")
        percents: list[int] = []
        total_votes = int(status["total_vote"]) if status.get("total_vote") is not None else 0

        if isinstance(percents_raw, list) and len(percents_raw) > 0:
            percents = [int(p) for p in percents_raw]
        elif isinstance(legacy_counts, list) and len(legacy_counts) > 0:
            cnts = [int(v) for v in legacy_counts]
            legacy_sum = sum(cnts)
            if total_votes == 0:
                total_votes = legacy_sum
            percents = [
                int(round((cnt / legacy_sum) * 100)) if legacy_sum > 0 else 0
                for cnt in cnts
            ]

        correct_idx: int | None = None
        raw_correct = status.get("correct_option_index")
        if raw_correct is None:
            raw_correct = poll.get("correct_option_index")
        if raw_correct is not None and str(raw_correct).lstrip("-").isdigit():
            ci = int(raw_correct)
            if ci >= 0:
                correct_idx = ci

        explanation = str(status.get("explanation") or poll.get("explanation") or "").strip()
        pct_sym = "٪" if i18n.is_rtl() else "%"
        can_vote = bool(self._on_context_action and not is_closed and not is_answered and poll.get("poll_id"))

        pending_multi: set[int] = set()
        submit_btn: Gtk.Button | None = None

        for idx, opt in enumerate(options):
            opt_text = str(opt)
            if show_results:
                pct = percents[idx] if idx < len(percents) else 0
                is_chosen = idx in chosen_indices
                is_correct = is_quiz and correct_idx == idx
                is_wrong = is_quiz and is_chosen and correct_idx is not None and correct_idx != idx

                res_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                res_box.add_css_class("poll-result-row")
                if is_correct:
                    res_box.add_css_class("poll-correct")
                elif is_wrong:
                    res_box.add_css_class("poll-wrong")
                elif is_chosen:
                    res_box.add_css_class("poll-chosen")

                top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                if is_correct or (not is_quiz and is_chosen):
                    ic = Gtk.Image.new_from_icon_name("object-select-symbolic")
                    ic.set_pixel_size(14)
                    top_row.append(ic)
                elif is_wrong:
                    ic = Gtk.Image.new_from_icon_name("window-close-symbolic")
                    ic.set_pixel_size(14)
                    top_row.append(ic)

                lbl = Gtk.Label(label=opt_text, xalign=0.0)
                lbl.set_wrap(True)
                lbl.set_hexpand(True)
                top_row.append(lbl)

                pct_lbl = Gtk.Label(label=f"{format_digits(pct)}{pct_sym}", xalign=1.0)
                pct_lbl.add_css_class("heading")
                top_row.append(pct_lbl)
                res_box.append(top_row)

                bar = Gtk.ProgressBar()
                bar.add_css_class("poll-progress")
                bar.set_fraction(max(0.0, min(1.0, pct / 100.0)))
                res_box.append(bar)
                box.append(res_box)
            elif can_vote and allows_multiple:
                chk = Gtk.CheckButton(label=opt_text)
                chk.add_css_class("poll-option-btn")
                chk_child = chk.get_child()
                if isinstance(chk_child, Gtk.Label):
                    chk_child.set_wrap(True)
                    chk_child.set_xalign(0.0)

                def on_chk_toggled(b: Gtk.CheckButton, i: int = idx) -> None:
                    if b.get_active():
                        pending_multi.add(i)
                    else:
                        pending_multi.discard(i)
                    if submit_btn is not None:
                        submit_btn.set_sensitive(len(pending_multi) > 0)

                chk.connect("toggled", on_chk_toggled)
                box.append(chk)
            elif can_vote:
                btn = Gtk.Button(label=f"○  {opt_text}")
                btn.add_css_class("flat")
                btn.add_css_class("poll-option-btn")
                btn.set_halign(Gtk.Align.FILL)
                btn_child = btn.get_child()
                if isinstance(btn_child, Gtk.Label):
                    btn_child.set_xalign(0.0)
                    btn_child.set_wrap(True)
                btn.connect(
                    "clicked",
                    lambda *_b, sel=idx: self._on_context_action(self.msg, "vote_poll", sel),  # type: ignore[misc]
                )
                box.append(btn)
            else:
                opt_lbl = Gtk.Label(label=f"• {opt_text}", xalign=0.0)
                opt_lbl.set_wrap(True)
                box.append(opt_lbl)

        # Collapsible Quiz Explanation container (toggled when user clicks "Explanation")
        expl_box: Gtk.Box | None = None
        if is_quiz and show_results and explanation:
            expl_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            expl_box.add_css_class("poll-explanation-box")
            expl_box.set_visible(False)
            expl_ic = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
            expl_ic.set_valign(Gtk.Align.START)
            expl_box.append(expl_ic)
            expl_lbl = Gtk.Label(label=explanation, xalign=0.0)
            expl_lbl.set_wrap(True)
            expl_lbl.set_hexpand(True)
            expl_box.append(expl_lbl)
            box.append(expl_box)

        # Footer: total votes + Submit (multi) / Explanation / View Results / Refresh
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        footer.set_margin_top(2)

        top_footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        votes_txt = (
            i18n.tr("poll_votes_count", n=format_digits(total_votes))
            if total_votes > 0
            else i18n.tr("poll_no_votes")
        )
        votes_lbl = Gtk.Label(label=votes_txt, xalign=0.0)
        votes_lbl.add_css_class("msg-meta")
        votes_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        votes_lbl.set_hexpand(True)
        top_footer.append(votes_lbl)

        if poll.get("poll_id") and self._on_context_action:
            ref_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
            ref_btn.add_css_class("flat")
            ref_btn.add_css_class("circular")
            ref_btn.set_tooltip_text(i18n.tr("poll_refresh_tooltip"))
            ref_btn.connect(
                "clicked",
                lambda *_b: self._on_context_action(self.msg, "refresh_poll", None),  # type: ignore[misc]
            )
            top_footer.append(ref_btn)

        footer.append(top_footer)

        actions_flow = Gtk.FlowBox()
        actions_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        actions_flow.set_column_spacing(6)
        actions_flow.set_row_spacing(4)
        actions_flow.set_max_children_per_line(4)

        if can_vote and allows_multiple:
            submit_btn = Gtk.Button(label=i18n.tr("poll_submit_btn"))
            submit_btn.add_css_class("suggested-action")
            submit_btn.add_css_class("pill")
            submit_btn.set_sensitive(False)
            submit_btn.connect(
                "clicked",
                lambda *_b: self._on_context_action(self.msg, "vote_poll", sorted(pending_multi))  # type: ignore[misc]
                if pending_multi
                else None,
            )
            actions_flow.append(submit_btn)

        if expl_box is not None:
            expl_btn = Gtk.Button()
            expl_btn.add_css_class("flat")
            expl_btn.set_child(
                Adw.ButtonContent(
                    icon_name="dialog-information-symbolic",
                    label=i18n.tr("poll_explanation_btn"),
                )
            )
            expl_btn.connect("clicked", lambda *_b, eb=expl_box: eb.set_visible(not eb.get_visible()))
            actions_flow.append(expl_btn)

        if show_results and not is_anonymous and poll.get("poll_id") and self._on_context_action:
            voters_btn = Gtk.Button()
            voters_btn.add_css_class("flat")
            voters_btn.set_child(
                Adw.ButtonContent(
                    icon_name="system-users-symbolic",
                    label=i18n.tr("poll_voters_btn"),
                )
            )
            voters_btn.connect(
                "clicked",
                lambda *_b: self._on_context_action(self.msg, "poll_voters", None),  # type: ignore[misc]
            )
            actions_flow.append(voters_btn)

        if actions_flow.get_first_child() is not None:
            footer.append(actions_flow)

        box.append(footer)
        return box

    def _build_live_card(self, live: dict[str, Any]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.add_css_class("media-card")
        title = live.get("title") or i18n.tr("live_default")
        status = live.get("status") or ""
        lbl = Gtk.Label(label=f"📡 {title}", xalign=0.0)
        lbl.set_wrap(True)
        lbl.add_css_class("heading")
        box.append(lbl)
        if status:
            st = Gtk.Label(label=i18n.tr("live_status", status=status), xalign=0.0)
            st.add_css_class("msg-meta")
            box.append(st)
        return box
