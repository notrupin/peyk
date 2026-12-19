"""Composer input, attachments, stickers/GIFs, uploads & media playback mixin."""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from .. import i18n
from ..client import ShadApiError
from ..formatting import markdown_to_shad_metadata
from ..models import (
    extract_message_preview,
    file_inline_duration_seconds,
    infer_object_type,
)
from .helpers import plain_toast
from .media_viewer import (
    MediaViewerDialog,
    MediaViewerItem,
    infer_file_extension,
    open_file_externally,
)
from .poll_dialogs import CreatePollDialog


class ComposerMediaMixin:
    """Handles message composing, uploads, typing notifications, media download, and viewer."""

    def _build_composer_options_popover(self) -> Gtk.Popover:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        for icon_name, tr_key, marker in (
            ("format-text-bold-symbolic", "fmt_bold", "**"),
            ("format-text-italic-symbolic", "fmt_italic", "__"),
            ("format-text-rich-symbolic", "fmt_mono", "`"),
            ("format-text-rich-symbolic", "fmt_pre", "```"),
        ):
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.add_css_class("ctx-menu-btn")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.append(Gtk.Image.new_from_icon_name(icon_name))
            row.append(Gtk.Label(label=i18n.tr(tr_key), xalign=0.0))
            btn.set_child(row)
            btn.connect(
                "clicked",
                lambda *_b, m=marker, p=pop: (p.popdown(), self._wrap_composer_markdown(m)),
            )
            box.append(btn)

        pop.set_child(box)
        return pop

    def _wrap_composer_markdown(self, marker: str) -> None:
        bounds = self.msg_entry.get_selection_bounds()
        text = self.msg_entry.get_text()
        if bounds and len(bounds) == 2 and bounds[1] > bounds[0]:
            start, end = bounds
            selected = text[start:end]
            new_text = f"{text[:start]}{marker}{selected}{marker}{text[end:]}"
            self.msg_entry.set_text(new_text)
            self.msg_entry.set_position(start + len(marker) + len(selected) + len(marker))
        else:
            pos = self.msg_entry.get_position()
            ins = f"{marker}{marker}"
            self.msg_entry.get_buffer().insert_text(pos, ins, -1)
            self.msg_entry.set_position(pos + len(marker))
        self.msg_entry.grab_focus()

    def _on_silent_btn_toggled(self, btn: Gtk.ToggleButton) -> None:
        active = btn.get_active()
        self._silent_send = active
        if active:
            btn.add_css_class("composer-silent-active")
        else:
            btn.remove_css_class("composer-silent-active")
        if btn.get_visible():
            self.show_toast(
                i18n.tr("composer_silent_on_toast" if active else "composer_silent_off_toast")
            )

    def _on_composer_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        guid = self.active_chat_guid
        if keyval == Gdk.KEY_Up and not self.msg_entry.get_text().strip() and guid:
            conv = self.convs.get(guid) or {}
            msgs = sorted(
                (conv.get("messages") or {}).values(),
                key=lambda m: int(m["message_id"]) if str(m.get("message_id", "")).lstrip("-").isdigit() else 0,
                reverse=True,
            )
            chat = self.chats.get(guid) or {}
            abs_obj = chat.get("abs_object") or self.abs_map.get(guid)
            perms = self._chat_permissions(chat, infer_object_type(guid, abs_obj))
            for m in msgs:
                is_mine = str(m.get("author_object_guid") or "") == self.client.my_user_guid
                can_edit = perms["edit_all"] or (perms["edit_my"] and is_mine)
                if can_edit and (m.get("text") or "").strip() and not m.get("forwarded_from"):
                    self._open_edit_message_dialog(guid, m)
                    return True
            return False

        is_ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if is_ctrl and keyval in (Gdk.KEY_v, Gdk.KEY_V) and guid:
            display = Gdk.Display.get_default()
            if display is not None:
                cb = display.get_clipboard()
                formats = cb.get_formats()
                if not formats.contain_gtype(str) and formats.contain_gtype(Gdk.Texture):
                    cb.read_texture_async(None, lambda c, r, g=guid: self._on_clipboard_texture_ready(c, r, g))
                    return True
        return False

    def _on_clipboard_texture_ready(
        self,
        clipboard: Gdk.Clipboard,
        res: Gio.AsyncResult,
        guid: str,
    ) -> None:
        try:
            tex = clipboard.read_texture_finish(res)
        except Exception:
            return
        if tex is None:
            return
        tmp_path = Path(tempfile.gettempdir()) / f"peyk-paste-{int(time.time() * 1000)}.png"
        try:
            tex.save_to_png(str(tmp_path))
        except Exception:
            return
        self._upload_local_file_path(guid, str(tmp_path), cleanup=True)

    def _materialize_gio_file(self, gfile: Gio.File) -> tuple[str, bool] | None:
        """Resolve `gfile` to a local filesystem path, materializing virtual URIs cleanly."""
        local_path = gfile.get_path()
        if local_path:
            return local_path, False
        ok, data, _etag = gfile.load_contents(None)
        if not ok or data is None:
            return None
        raw_name = Path(gfile.get_basename() or "attachment.bin").name
        safe_name = raw_name if raw_name not in ("", ".", "..") else "attachment.bin"
        tmp_dir = Path(tempfile.mkdtemp(prefix="peyk-up-"))
        tmp_path = tmp_dir / safe_name
        tmp_path.write_bytes(data)
        return str(tmp_path), True

    def _on_chat_files_dropped(self, _target: Gtk.DropTarget, value: Any, _x: float, _y: float) -> bool:
        guid = self.active_chat_guid
        if not guid or self.composer_stack.get_visible_child_name() != "composer":
            return False
        if isinstance(value, Gdk.FileList):
            files = value.get_files()
        elif isinstance(value, Gio.File):
            files = [value]
        else:
            return False
        if not files:
            return False
        sent_any = False
        for gf in files[:5]:
            try:
                resolved = self._materialize_gio_file(gf)
            except Exception as exc:
                self.show_toast(i18n.tr("upload_err_toast", err=exc))
                continue
            if resolved is not None and Path(resolved[0]).is_file():
                self._upload_local_file_path(guid, resolved[0], cleanup=resolved[1])
                sent_any = True
        return sent_any

    def _create_emoji_popover(self, btn: Gtk.MenuButton) -> None:
        """Lazily build `Gtk.EmojiChooser` on first click instead of spinning ~1900 startup idles."""
        if btn.get_popover() is None:
            chooser = Gtk.EmojiChooser()
            chooser.connect("emoji-picked", self._on_composer_emoji_picked)
            btn.set_popover(chooser)

    def _on_composer_emoji_picked(self, _chooser: Gtk.EmojiChooser, emoji: str) -> None:
        pos = self.msg_entry.get_position()
        buf = self.msg_entry.get_buffer()
        buf.insert_text(pos, emoji, -1)
        self.msg_entry.set_position(pos + len(emoji))
        self.msg_entry.grab_focus()

    def _on_composer_typing(self, entry: Gtk.Entry) -> None:
        guid = self.active_chat_guid
        if not guid or self._restoring_draft or not entry.get_text().strip():
            return
        now = time.monotonic()
        if now - self._last_typing_sent < 4.5:
            return
        self._last_typing_sent = now
        threading.Thread(
            target=lambda: self._safe_send_activity(guid),
            daemon=True,
        ).start()

    def _safe_send_activity(self, guid: str) -> None:
        try:
            self.client.send_chat_activity(guid, "Typing")
        except Exception:
            pass

    def _on_attach_file(self) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        chat = self.chats.get(guid) or {}
        abs_obj = chat.get("abs_object") or self.abs_map.get(guid)
        obj_type = infer_object_type(guid, abs_obj)

        # In Groups and Channels, match Shad Web's attach menu with Create Poll/Quiz option
        if obj_type in ("Group", "Channel"):
            pop = Gtk.Popover()
            pop.set_parent(self.attach_btn)
            pop.connect(
                "closed",
                lambda p: GLib.idle_add(
                    lambda w=p: (w.unparent(), False)[1] if w.get_parent() is not None else False
                ),
            )
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            box.set_margin_top(6)
            box.set_margin_bottom(6)
            box.set_margin_start(6)
            box.set_margin_end(6)

            for icon_name, label_key, cb in (
                ("mail-attachment-symbolic", "attach_send_file", lambda: self._open_file_chooser(guid)),
                ("view-list-symbolic", "attach_create_poll", lambda: self._open_create_poll_dialog(guid, obj_type)),
            ):
                btn = Gtk.Button()
                btn.add_css_class("flat")
                btn.add_css_class("ctx-menu-btn")
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                row.append(Gtk.Image.new_from_icon_name(icon_name))
                row.append(Gtk.Label(label=i18n.tr(label_key), xalign=0.0))
                btn.set_child(row)
                btn.connect(
                    "clicked",
                    lambda *_b, fn=cb, p=pop: (
                        p.popdown(),
                        GLib.idle_add(lambda f=fn: (f(), False)[1]),
                    ),
                )
                box.append(btn)

            pop.set_child(box)
            pop.popup()
            return

        self._open_file_chooser(guid)

    def _open_file_chooser(self, guid: str) -> None:
        fd = Gtk.FileDialog()
        self._active_file_dialog = fd
        fd.open(self, None, lambda d, res, g=guid: self._on_file_picked(d, res, g))

    def _open_create_poll_dialog(self, guid: str, chat_type: str) -> None:
        def on_created(res: dict[str, Any]) -> None:
            self._on_message_sent(guid, res)
            self.show_toast(i18n.tr("poll_created_toast"))

        dlg = CreatePollDialog(
            object_guid=guid,
            chat_type=chat_type,
            client=self.client,
            on_created=on_created,
        )
        dlg.present(self)

    def _on_file_picked(self, dialog: Gtk.FileDialog, res: Gio.AsyncResult, guid: str) -> None:
        self._active_file_dialog = None
        try:
            gfile = dialog.open_finish(res)
        except GLib.Error as exc:
            if exc.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED) or exc.matches(
                Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED
            ):
                return
            self.show_toast(i18n.tr("upload_err_toast", err=exc.message or exc))
            return
        except Exception as exc:
            self.show_toast(i18n.tr("upload_err_toast", err=exc))
            return
        if gfile is None:
            return
        try:
            resolved = self._materialize_gio_file(gfile)
        except Exception as exc:
            self.show_toast(i18n.tr("upload_err_toast", err=exc))
            return
        if resolved is None:
            self.show_toast(i18n.tr("upload_err_toast", err=i18n.tr("media_file_missing")))
            return
        path, cleanup = resolved
        self._upload_local_file_path(guid, path, cleanup=cleanup)

    def _upload_local_file_path(self, guid: str, path: str, *, cleanup: bool = False) -> None:
        p = Path(path)

        def cleanup_tmp() -> None:
            if cleanup:
                try:
                    p.unlink(missing_ok=True)
                    if p.parent.name.startswith("peyk-up-"):
                        p.parent.rmdir()
                except OSError:
                    pass

        if not p.is_file():
            cleanup_tmp()
            self.show_toast(i18n.tr("upload_err_toast", err=i18n.tr("media_file_missing")))
            return
        try:
            fsize = p.stat().st_size
        except OSError as exc:
            cleanup_tmp()
            self.show_toast(i18n.tr("upload_err_toast", err=exc))
            return
        if fsize <= 0:
            cleanup_tmp()
            self.show_toast(i18n.tr("upload_empty_file"))
            return

        raw_caption = self.msg_entry.get_text().strip()
        caption, metadata = markdown_to_shad_metadata(raw_caption) if raw_caption else ("", None)
        reply_mid = self.reply_to_msg.get("message_id") if self.reply_to_msg else None
        is_mute = self._silent_send
        self.show_toast(i18n.tr("uploading_toast"))

        def worker() -> None:
            try:
                out = self.client.send_file_message(
                    guid,
                    p,
                    caption=caption,
                    reply_to_message_id=reply_mid,
                    is_mute=is_mute,
                    metadata=metadata,
                )
                fi = ((out.get("message_update") or {}).get("message") or {}).get("file_inline")
                if isinstance(fi, dict) and fi.get("file_id") and fsize <= 25 * 1024 * 1024:
                    try:
                        self.media_cache.put(
                            str(fi["file_id"]),
                            p.read_bytes(),
                            infer_file_extension(fi),
                        )
                    except OSError:
                        pass
                GLib.idle_add(self._on_message_sent, guid, out)
                GLib.idle_add(self.show_toast, i18n.tr("upload_done_toast"))
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)
            except Exception as exc:
                GLib.idle_add(self.show_toast, i18n.tr("upload_err_toast", err=exc))
            finally:
                cleanup_tmp()

        threading.Thread(target=worker, daemon=True).start()

    def _on_send_sticker(self, sticker: dict[str, Any]) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        reply_mid = self.reply_to_msg.get("message_id") if self.reply_to_msg else None
        is_mute = self._silent_send

        def worker() -> None:
            try:
                res = self.client.send_sticker_message(
                    guid, sticker, reply_to_message_id=reply_mid, is_mute=is_mute
                )
                GLib.idle_add(self._on_message_sent, guid, res, False)
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_send_gif(self, gif_obj: dict[str, Any]) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        reply_mid = self.reply_to_msg.get("message_id") if self.reply_to_msg else None
        is_mute = self._silent_send

        def worker() -> None:
            try:
                res = self.client.send_gif_message(
                    guid, gif_obj, reply_to_message_id=reply_mid, is_mute=is_mute
                )
                GLib.idle_add(self._on_message_sent, guid, res, False)
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _set_reply_target(self, msg: dict[str, Any] | None) -> None:
        self.reply_to_msg = msg
        if msg:
            prev = extract_message_preview(msg, self.abs_map)
            self.reply_preview_lbl.set_text(i18n.tr("reply_to_prefix", preview=prev))
            self.reply_preview_bar.set_visible(True)
            self.msg_entry.grab_focus()
        else:
            self.reply_preview_bar.set_visible(False)

    def _on_send_message(self) -> None:
        guid = self.active_chat_guid
        if not guid:
            return
        raw_text = self.msg_entry.get_text().strip()
        if not raw_text:
            return
        text, metadata = markdown_to_shad_metadata(raw_text)
        reply_mid = self.reply_to_msg.get("message_id") if self.reply_to_msg else None
        is_mute = self._silent_send
        self.send_msg_btn.set_sensitive(False)

        def worker() -> None:
            try:
                res = self.client.send_text_message(
                    guid,
                    text,
                    reply_to_message_id=reply_mid,
                    metadata=metadata,
                    is_mute=is_mute,
                )
                GLib.idle_add(self._on_message_sent, guid, res)
            except ShadApiError as exc:
                GLib.idle_add(self._handle_api_error, exc)
            except Exception as exc:
                GLib.idle_add(self.show_toast, i18n.tr("send_msg_error", err=exc))
            finally:
                GLib.idle_add(self._reset_composer_controls)

        threading.Thread(target=worker, daemon=True).start()

    def _reset_composer_controls(self) -> None:
        self.send_msg_btn.set_sensitive(True)

    def _on_message_sent(
        self,
        guid: str,
        res: dict[str, Any],
        clear_entry: bool = True,
    ) -> None:
        if clear_entry:
            self._restoring_draft = True
            try:
                self.msg_entry.set_text("")
            finally:
                self._restoring_draft = False
            self.drafts.pop(guid, None)
            self.draft_store.save(self.drafts)
            row = self._rows_by_guid.get(guid)
            chat = self.chats.get(guid)
            if row is not None and chat is not None:
                row.update_data(
                    chat,
                    self.abs_map,
                    my_user_guid=self.client.my_user_guid,
                    draft_text="",
                )
        self._set_reply_target(None)
        mu = res.get("message_update")
        if isinstance(mu, dict):
            self._apply_message_updates(guid, [mu], None)
        cu = res.get("chat_update")
        if isinstance(cu, dict):
            self._apply_chat_updates([cu])

    def _mark_active_chat_read(self) -> None:
        if self.active_chat_guid:
            self._send_mark_chat_read(self.active_chat_guid)

    def _on_chat_marked_read(self, guid: str, mid: str) -> None:
        self._unread_marker_count_by_guid.pop(guid, None)
        self.notifications.withdraw_for_chat(guid)
        chat = self.chats.get(guid)
        if chat:
            chat["count_unseen"] = 0
            chat["last_seen_my_mid"] = mid
            row = self._rows_by_guid.get(guid)
            if row:
                row.update_data(
                    chat,
                    self.abs_map,
                    my_user_guid=self.client.my_user_guid,
                    draft_text=self._chat_draft_preview(guid),
                )

    def _on_audio_controller_changed(self) -> None:
        err = self.audio_controller.error_message
        if not err:
            self._last_audio_error_announced = None
            return
        key = f"{self.audio_controller.file_id}:{err}"
        if key == self._last_audio_error_announced:
            return
        self._last_audio_error_announced = key
        toast = plain_toast(i18n.tr("media_playback_failed"))
        toast.set_button_label(i18n.tr("open_external_btn"))
        toast.connect("button-clicked", lambda *_: self.audio_controller.open_current_external())
        self.toast_overlay.add_toast(toast)

    def _refresh_bubbles_for_file(self, file_id: str) -> set[int]:
        refreshed: set[int] = set()
        if not file_id:
            return refreshed
        for bubble in self._message_widgets_by_id.values():
            fi = bubble.msg.get("file_inline")
            st = bubble.msg.get("sticker")
            sfile = st.get("file") if isinstance(st, dict) else None
            if (isinstance(fi, dict) and str(fi.get("file_id") or "") == file_id) or (
                isinstance(sfile, dict) and str(sfile.get("file_id") or "") == file_id
            ):
                bubble.refresh_media_state()
                refreshed.add(id(bubble))
        return refreshed

    def _on_download_media(
        self,
        fi: dict[str, Any],
        btn: Gtk.Button | None,
        picture: Gtk.Picture | None,
    ) -> None:
        file_id = str(fi.get("file_id") or "")
        ext = infer_file_extension(fi)
        cached = self.media_cache.get(file_id, ext)
        if cached:
            self._present_downloaded_media(fi, cached, btn, picture)
            return

        if file_id and btn is None and file_id in self._media_inflight:
            if picture is not None:
                self._pending_pictures_by_file.setdefault(file_id, []).append(picture)
            return
        if file_id:
            self._media_inflight.add(file_id)
            if picture is not None:
                self._pending_pictures_by_file.setdefault(file_id, []).append(picture)

        if btn is not None:
            btn.set_sensitive(False)
            btn.set_label(i18n.tr("downloading"))

        def worker() -> None:
            try:
                data = self.client.download_file(fi)
                self.media_cache.put(file_id, data, ext)
                GLib.idle_add(self._present_downloaded_media, fi, data, btn, picture)
            except Exception as exc:
                GLib.idle_add(self._on_media_download_failed, btn, str(exc), file_id)
            finally:
                if file_id:
                    self._media_inflight.discard(file_id)

        threading.Thread(target=worker, daemon=True).start()

    def _present_downloaded_media(
        self,
        fi: dict[str, Any],
        data: bytes,
        btn: Gtk.Button | None,
        picture: Gtk.Picture | None,
    ) -> None:
        if btn is not None:
            btn.set_sensitive(True)
        ftype = str(fi.get("type") or "File")
        file_id = str(fi.get("file_id") or "")
        ext = infer_file_extension(fi)
        path = self.media_cache.path_for(file_id, ext)
        pending_pics = self._pending_pictures_by_file.pop(file_id, []) if file_id else []
        if picture is not None and picture not in pending_pics:
            pending_pics.append(picture)

        tex: Gdk.Texture | None = None
        if ftype == "Image":
            tex = self._bytes_to_texture(data)
            if tex is not None and file_id:
                self._put_texture_cache(f"img:{file_id}", tex)

        refreshed = self._refresh_bubbles_for_file(file_id)

        if ftype in ("Voice", "Music"):
            title = (fi.get("file_name") or "").strip() or (
                fi.get("music_performer") if ftype == "Music" else None
            ) or i18n.tr(f"file_type_{ftype}")
            self.audio_controller.play_file(
                file_id,
                path,
                title,
                hint_duration=file_inline_duration_seconds(fi),
            )
            return

        if ftype in ("Image", "Gif", "Video"):
            if ftype == "Image" and tex is not None:
                for pic in pending_pics:
                    pic.set_paintable(tex)
                    pic.set_visible(True)
                    parent = pic.get_parent()
                    while parent is not None:
                        if hasattr(parent, "refresh_media_state"):
                            pid = id(parent)
                            if pid not in refreshed:
                                refreshed.add(pid)
                                parent.refresh_media_state()
                            break
                        parent = parent.get_parent()
            if btn is not None:
                btn.set_label(i18n.tr("open_viewer_btn"))
                self._open_media_viewer(fi, path)
            return

        if btn is not None:
            btn.set_label(i18n.tr("open_external_btn"))
            ok, _err = open_file_externally(path)
            if not ok:
                self.show_toast(i18n.tr("file_saved_toast", path=path))

    def _on_open_media_msg(self, _msg: dict[str, Any], fi: dict[str, Any]) -> None:
        file_id = str(fi.get("file_id") or "")
        ext = infer_file_extension(fi)
        path = self.media_cache.path_for(file_id, ext)
        ftype = str(fi.get("type") or "")
        if ftype in ("Voice", "Music") and path.exists():
            title = (fi.get("file_name") or "").strip() or i18n.tr(f"file_type_{ftype}")
            self.audio_controller.play_file(
                file_id,
                path,
                title,
                hint_duration=file_inline_duration_seconds(fi),
            )
            return
        if path.exists():
            self._open_media_viewer(fi, path)

    def _on_open_external_media(self, fi: dict[str, Any], btn: Gtk.Button | None = None) -> None:
        file_id = str(fi.get("file_id") or "")
        ext = infer_file_extension(fi)
        path = self.media_cache.path_for(file_id, ext)
        if path.exists():
            ok, _err = open_file_externally(path)
            if not ok:
                self.show_toast(i18n.tr("file_saved_toast", path=path))
            return

        if btn is not None:
            btn.set_sensitive(False)

        def worker() -> None:
            try:
                data = self.client.download_file(fi)
                saved = self.media_cache.put(file_id, data, ext)

                def finish() -> bool:
                    if btn is not None:
                        btn.set_sensitive(True)
                    self._refresh_bubbles_for_file(file_id)
                    ok, _err = open_file_externally(saved)
                    if not ok:
                        self.show_toast(i18n.tr("file_saved_toast", path=saved))
                    return False

                GLib.idle_add(finish)
            except Exception as exc:

                def on_err() -> bool:
                    if btn is not None:
                        btn.set_sensitive(True)
                    self.show_toast(i18n.tr("file_dl_error", err=str(exc)))
                    return False

                GLib.idle_add(on_err)

        threading.Thread(target=worker, daemon=True).start()

    def _open_media_viewer(self, target_fi: dict[str, Any], target_path: Path) -> None:
        target_fid = str(target_fi.get("file_id") or "")
        items: list[MediaViewerItem] = []
        initial_index = 0

        conv = self.convs.get(self.active_chat_guid or "")
        if conv is not None:
            msgs = list(conv["messages"].values())
            msgs.sort(key=lambda m: (int(m.get("time") or 0), str(m.get("message_id") or "")))
            for m in msgs:
                fi = m.get("file_inline")
                if not isinstance(fi, dict):
                    continue
                ftype = str(fi.get("type") or "")
                if ftype not in ("Image", "Gif", "Video"):
                    continue
                fid = str(fi.get("file_id") or "")
                ext = infer_file_extension(fi)
                p = self.media_cache.path_for(fid, ext) if fid else None
                if fid == target_fid and target_path.exists():
                    p = target_path
                    initial_index = len(items)
                title = (fi.get("file_name") or "").strip() or i18n.tr(f"file_type_{ftype}")
                items.append(
                    MediaViewerItem(
                        file_inline=fi,
                        title=title,
                        path=p if (p is not None and p.exists()) else None,
                        message_id=str(m.get("message_id") or ""),
                        subtitle=(m.get("text") or "").strip()[:80],
                    )
                )

        if not items or all(it.file_inline.get("file_id") != target_fid for it in items):
            ftype = str(target_fi.get("type") or "Video")
            title = (target_fi.get("file_name") or "").strip() or i18n.tr(f"file_type_{ftype}")
            items = [MediaViewerItem(file_inline=target_fi, title=title, path=target_path)]
            initial_index = 0

        def fetch_item(item: MediaViewerItem, done: Callable[[Path | None, str | None], None]) -> None:
            fid = str(item.file_inline.get("file_id") or "")
            ext = infer_file_extension(item.file_inline)
            p = self.media_cache.path_for(fid, ext)
            if p.exists():
                done(p, None)
                return

            def worker() -> None:
                try:
                    raw = self.client.download_file(item.file_inline)
                    saved = self.media_cache.put(fid, raw, ext)
                    GLib.idle_add(lambda: (self._refresh_bubbles_for_file(fid), done(saved, None), False)[2])
                except Exception as exc:
                    GLib.idle_add(lambda err=str(exc): (done(None, err), False)[1])

            threading.Thread(target=worker, daemon=True).start()

        dlg = MediaViewerDialog(
            items,
            initial_index=initial_index,
            on_fetch_item=fetch_item,
            on_toast=self.show_toast,
        )
        dlg.present(self)

    def _on_media_download_failed(
        self,
        btn: Gtk.Button | None,
        err: str,
        file_id: str = "",
    ) -> None:
        if file_id:
            self._pending_pictures_by_file.pop(file_id, None)
        if btn is not None:
            btn.set_sensitive(True)
            btn.set_label(i18n.tr("retry"))
            self.show_toast(i18n.tr("file_dl_error", err=err))
