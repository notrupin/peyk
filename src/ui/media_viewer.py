"""In-app GTK4 media player, persistent audio controller, and lightbox viewer."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .. import i18n
from ..jalali import format_digits
from .helpers import plain_toast


def format_media_timestamp(seconds: float) -> str:
    """Format a non-negative media timestamp as MM:SS (or H:MM:SS) in active locale digits."""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    raw = f"{hours}:{mins:02d}:{secs:02d}" if hours else f"{mins:02d}:{secs:02d}"
    return format_digits(raw)


def open_file_externally(path: Path | str) -> tuple[bool, str | None]:
    """Open `path` using the OS default application; returns `(ok, error_detail)`."""
    p = Path(path)
    if not p.exists():
        return False, i18n.tr("media_file_missing")
    try:
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(str(p))
        else:
            Gio.AppInfo.launch_default_for_uri(p.resolve().as_uri(), None)
        return True, None
    except Exception as exc:
        return False, str(exc)


def infer_file_extension(fi: dict[str, Any]) -> str:
    """Resolve safe cache file extension from `file_inline` metadata."""
    ext = str(fi.get("mime") or "").strip().lower().lstrip(".")
    if not ext:
        fname = str(fi.get("file_name") or "").strip()
        if "." in fname:
            ext = fname.rsplit(".", 1)[-1].lower()
    if ext:
        return ext
    ftype = str(fi.get("type") or "")
    return {
        "Image": "jpg",
        "Gif": "mp4",
        "Video": "mp4",
        "Voice": "ogg",
        "Music": "mp3",
    }.get(ftype, "bin")


def dispose_media_stream(stream: Gtk.MediaFile | None) -> None:
    """Pause `stream` immediately and defer final drop across one idle turn for GtkGstMediaFile safety."""
    if stream is None:
        return
    try:
        stream.pause()
    except Exception:
        pass
    # Keep a reference alive until pending GtkGstMediaFile idle setup settles.
    GLib.idle_add(lambda _keep=stream: False)


class AudioPlaybackController:
    """Single shared GTK4 `Gtk.MediaFile` controller so audio survives chat re-renders."""

    def __init__(self, on_open_error: Callable[[str], None] | None = None) -> None:
        self._on_open_error = on_open_error
        self.stream: Gtk.MediaFile | None = None
        self.file_id: str | None = None
        self.file_path: Path | None = None
        self.title: str = ""
        self.subtitle: str = ""
        self.error_message: str | None = None
        self._hint_duration_sec: float = 0.0
        self._listeners: list[Callable[[], None]] = []
        self._tick_id: int | None = None

    def subscribe(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Register a UI listener callback and return an unsubscribe callable."""
        if cb not in self._listeners:
            self._listeners.append(cb)

        def unsubscribe() -> None:
            try:
                self._listeners.remove(cb)
            except ValueError:
                pass

        return unsubscribe

    def _emit(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    def _start_tick(self) -> None:
        if self._tick_id is None:
            self._tick_id = GLib.timeout_add(250, self._on_tick)

    def _stop_tick(self) -> None:
        if self._tick_id is not None:
            GLib.source_remove(self._tick_id)
            self._tick_id = None

    def _on_tick(self) -> bool:
        if self.stream is None or not self.stream.get_playing():
            self._tick_id = None
            return False
        self._emit()
        return True

    def _clear_stream(self) -> None:
        self._stop_tick()
        if self.stream is not None:
            dispose_media_stream(self.stream)
            self.stream = None

    @property
    def is_playing(self) -> bool:
        return bool(self.stream is not None and self.stream.get_playing())

    @property
    def is_muted(self) -> bool:
        return bool(self.stream is not None and self.stream.get_muted())

    @property
    def position_sec(self) -> float:
        if self.stream is None:
            return 0.0
        ts = self.stream.get_timestamp()
        return max(0.0, ts / 1_000_000.0)

    @property
    def duration_sec(self) -> float:
        if self.stream is not None:
            dur = self.stream.get_duration()
            if dur > 0:
                return dur / 1_000_000.0
        return max(0.0, self._hint_duration_sec)

    def is_active_file(self, file_id: str) -> bool:
        return bool(file_id and self.file_id == file_id and self.stream is not None)

    def play_file(
        self,
        file_id: str,
        path: Path,
        title: str,
        *,
        subtitle: str = "",
        hint_duration: float = 0.0,
    ) -> None:
        """Load and play an audio file, or toggle pause/resume if already loaded."""
        if self.file_id == file_id and self.stream is not None and self.error_message is None:
            self.toggle_play_pause()
            return

        self._clear_stream()
        self.file_id = file_id
        self.file_path = Path(path)
        self.title = title or i18n.tr("file_type_Music")
        self.subtitle = subtitle
        self.error_message = None
        self._hint_duration_sec = max(0.0, float(hint_duration or 0.0))

        try:
            stream = Gtk.MediaFile.new_for_filename(str(self.file_path))
        except Exception as exc:
            self.error_message = str(exc)
            self._emit()
            return

        self.stream = stream
        stream.connect("notify::playing", self._on_playing_changed)
        stream.connect("notify::ended", self._on_ended_changed)
        stream.connect("notify::error", self._on_stream_error)
        stream.connect("notify::duration", lambda *_: self._emit())

        err = stream.get_error()
        if err is not None:
            self.error_message = str(err)
            self._emit()
            return

        stream.play()
        self._start_tick()
        self._emit()

    def _on_playing_changed(self, *_args: Any) -> None:
        if self.is_playing:
            self._start_tick()
        else:
            self._stop_tick()
        self._emit()

    def _on_ended_changed(self, *_args: Any) -> None:
        if self.stream is not None and self.stream.get_ended():
            self._stop_tick()
            try:
                self.stream.seek(0)
            except Exception:
                pass
            self._emit()

    def _on_stream_error(self, stream: Gtk.MediaFile, *_args: Any) -> None:
        err = stream.get_error()
        self.error_message = str(err) if err is not None else i18n.tr("media_playback_failed")
        self._stop_tick()
        self._emit()

    def toggle_play_pause(self) -> None:
        if self.stream is None:
            return
        if self.stream.get_playing():
            self.stream.pause()
        else:
            if self.stream.get_ended():
                try:
                    self.stream.seek(0)
                except Exception:
                    pass
            self.stream.play()
            self._start_tick()
        self._emit()

    def seek_seconds(self, sec: float) -> None:
        if self.stream is None:
            return
        dur = self.duration_sec
        clamped = max(0.0, min(sec, dur)) if dur > 0 else max(0.0, sec)
        try:
            self.stream.seek(int(clamped * 1_000_000))
        except Exception:
            pass
        self._emit()

    def toggle_mute(self) -> None:
        if self.stream is None:
            return
        self.stream.set_muted(not self.stream.get_muted())
        self._emit()

    def open_current_external(self) -> tuple[bool, str | None]:
        """Pause internal playback and launch the current track in the OS default player."""
        if self.stream is not None and self.stream.get_playing():
            self.stream.pause()
        if self.file_path is None:
            return False, i18n.tr("media_file_missing")
        ok, err = open_file_externally(self.file_path)
        if not ok and err and self._on_open_error is not None:
            self._on_open_error(err)
        return ok, err

    def stop(self) -> None:
        self._clear_stream()
        self.file_id = None
        self.file_path = None
        self.title = ""
        self.subtitle = ""
        self.error_message = None
        self._hint_duration_sec = 0.0
        self._emit()


class MiniAudioBar(Gtk.Box):
    """Compact persistent top bar shown while an in-app voice/music track is loaded."""

    def __init__(
        self,
        controller: AudioPlaybackController,
        on_toast: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.controller = controller
        self._on_toast = on_toast
        self._updating_scale = False

        self.add_css_class("mini-audio-bar")
        self.set_visible(False)

        self.play_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        self.play_btn.add_css_class("flat")
        self.play_btn.add_css_class("circular")
        self.play_btn.set_valign(Gtk.Align.CENTER)
        self.play_btn.set_focus_on_click(False)
        self.play_btn.set_tooltip_text(i18n.tr("media_play_pause_tooltip"))
        self.play_btn.connect("clicked", lambda *_: self.controller.toggle_play_pause())
        self.append(self.play_btn)

        mid_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        mid_col.set_valign(Gtk.Align.CENTER)
        mid_col.set_hexpand(True)

        top_info = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.title_lbl = Gtk.Label(xalign=0.0)
        self.title_lbl.add_css_class("heading")
        self.title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_lbl.set_single_line_mode(True)
        self.title_lbl.set_width_chars(6)
        self.title_lbl.set_hexpand(True)
        top_info.append(self.title_lbl)

        self.time_lbl = Gtk.Label(xalign=1.0)
        self.time_lbl.add_css_class("msg-meta")
        self.time_lbl.set_single_line_mode(True)
        self.time_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        top_info.append(self.time_lbl)
        mid_col.append(top_info)

        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.1)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.connect("value-changed", self._on_scale_changed)
        mid_col.append(self.scale)
        self.append(mid_col)

        self.mute_btn = Gtk.Button.new_from_icon_name("audio-volume-high-symbolic")
        self.mute_btn.add_css_class("flat")
        self.mute_btn.add_css_class("circular")
        self.mute_btn.set_valign(Gtk.Align.CENTER)
        self.mute_btn.set_focus_on_click(False)
        self.mute_btn.set_tooltip_text(i18n.tr("media_mute_tooltip"))
        self.mute_btn.connect("clicked", lambda *_: self.controller.toggle_mute())
        self.append(self.mute_btn)

        self.ext_btn = Gtk.Button.new_from_icon_name("document-open-symbolic")
        self.ext_btn.add_css_class("flat")
        self.ext_btn.add_css_class("circular")
        self.ext_btn.set_valign(Gtk.Align.CENTER)
        self.ext_btn.set_focus_on_click(False)
        self.ext_btn.set_tooltip_text(i18n.tr("open_external_tooltip"))
        self.ext_btn.connect("clicked", lambda *_: self._open_external())
        self.append(self.ext_btn)

        self.close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        self.close_btn.add_css_class("flat")
        self.close_btn.add_css_class("circular")
        self.close_btn.set_valign(Gtk.Align.CENTER)
        self.close_btn.set_focus_on_click(False)
        self.close_btn.set_margin_end(10)
        self.close_btn.set_tooltip_text(i18n.tr("close_player_tooltip"))
        self.close_btn.connect(
            "clicked",
            lambda *_: GLib.idle_add(lambda: (self.controller.stop(), False)[1]),
        )
        self.append(self.close_btn)

        self._unsub = self.controller.subscribe(self._sync)
        self.connect("destroy", lambda *_: self._unsub())
        self._sync()

    def _on_scale_changed(self, scale: Gtk.Scale) -> None:
        if self._updating_scale:
            return
        self.controller.seek_seconds(scale.get_value())

    def _open_external(self) -> None:
        ok, err = self.controller.open_current_external()
        if not ok and self._on_toast is not None and err:
            self._on_toast(err)

    def _sync(self) -> None:
        has_track = self.controller.file_id is not None
        self.set_visible(has_track)
        if not has_track:
            return

        self.title_lbl.set_text(self.controller.title or i18n.tr("file_type_Music"))
        self.play_btn.set_icon_name(
            "media-playback-pause-symbolic"
            if self.controller.is_playing
            else "media-playback-start-symbolic"
        )
        self.mute_btn.set_icon_name(
            "audio-volume-muted-symbolic"
            if self.controller.is_muted
            else "audio-volume-high-symbolic"
        )

        if self.controller.error_message:
            self.time_lbl.set_text(i18n.tr("media_playback_failed"))
            self.scale.set_sensitive(False)
            self.play_btn.set_sensitive(False)
            return

        self.play_btn.set_sensitive(True)
        pos = self.controller.position_sec
        dur = self.controller.duration_sec
        dur_txt = format_media_timestamp(dur) if dur > 0 else "--:--"
        self.time_lbl.set_text(f"{format_media_timestamp(pos)} / {dur_txt}")

        self._updating_scale = True
        try:
            if dur > 0:
                self.scale.set_sensitive(True)
                self.scale.set_range(0.0, dur)
                self.scale.set_value(min(pos, dur))
            else:
                self.scale.set_sensitive(False)
                self.scale.set_range(0.0, 1.0)
                self.scale.set_value(0.0)
        finally:
            self._updating_scale = False


@dataclass(slots=True)
class MediaViewerItem:
    """Descriptor for one visual media entry inside `MediaViewerDialog`."""

    file_inline: dict[str, Any]
    title: str
    path: Path | None = None
    message_id: str = ""
    subtitle: str = ""


class MediaViewerDialog(Adw.Dialog):
    """In-app lightbox viewer for images, animated GIFs, and videos with external opener."""

    def __init__(
        self,
        items: list[MediaViewerItem],
        *,
        initial_index: int = 0,
        on_fetch_item: Callable[[MediaViewerItem, Callable[[Path | None, str | None], None]], None]
        | None = None,
        on_toast: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(
            title=i18n.tr("media_viewer_title"),
            content_width=860,
            content_height=640,
        )
        self.items = list(items)
        self.current_index = max(0, min(initial_index, max(0, len(self.items) - 1)))
        self._on_fetch_item = on_fetch_item
        self._on_toast = on_toast
        self._active_stream: Gtk.MediaFile | None = None
        self._current_texture: Gdk.Texture | None = None
        self._load_gen: int = 0

        self._build_ui()
        self.connect("closed", lambda *_: self._stop_stream())
        if self.items:
            self._show_index(self.current_index)

    def _show_local_toast(self, msg: str) -> None:
        self.toast_overlay.add_toast(plain_toast(msg))

    def _stop_stream(self) -> None:
        self.video_widget.set_media_stream(None)
        self.gif_picture.set_paintable(None)
        if self._active_stream is not None:
            dispose_media_stream(self._active_stream)
            self._active_stream = None

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self._win_title = Adw.WindowTitle(title=i18n.tr("media_viewer_title"), subtitle="")
        header.set_title_widget(self._win_title)

        self.prev_btn = Gtk.Button.new_from_icon_name("go-previous-symbolic")
        self.prev_btn.set_tooltip_text(i18n.tr("media_prev_tooltip"))
        self.prev_btn.connect("clicked", lambda *_: self.step_item(-1))
        header.pack_start(self.prev_btn)

        self.next_btn = Gtk.Button.new_from_icon_name("go-next-symbolic")
        self.next_btn.set_tooltip_text(i18n.tr("media_next_tooltip"))
        self.next_btn.connect("clicked", lambda *_: self.step_item(1))
        header.pack_start(self.next_btn)

        self.copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        self.copy_btn.set_tooltip_text(i18n.tr("media_copy_image_tooltip"))
        self.copy_btn.connect("clicked", lambda *_: self._copy_current_image())
        self.copy_btn.set_visible(False)
        header.pack_end(self.copy_btn)

        self.save_btn = Gtk.Button.new_from_icon_name("document-save-symbolic")
        self.save_btn.set_tooltip_text(i18n.tr("media_save_tooltip"))
        self.save_btn.connect("clicked", lambda *_: self._save_current_as())
        header.pack_end(self.save_btn)

        self.ext_header_btn = Gtk.Button.new_from_icon_name("document-open-symbolic")
        self.ext_header_btn.set_tooltip_text(i18n.tr("open_external_tooltip"))
        self.ext_header_btn.connect("clicked", lambda *_: self._open_current_externally())
        header.pack_end(self.ext_header_btn)

        toolbar.add_top_bar(header)

        self.error_banner = Adw.Banner(title=i18n.tr("media_playback_failed"))
        self.error_banner.set_button_label(i18n.tr("open_external_btn"))
        self.error_banner.connect("button-clicked", lambda *_: self._open_current_externally())
        self.error_banner.set_revealed(False)
        toolbar.add_top_bar(self.error_banner)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        self.stack.add_css_class("media-viewer-surface")

        spin_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        spin_box.set_valign(Gtk.Align.CENTER)
        spin_box.set_halign(Gtk.Align.CENTER)
        spin = Adw.Spinner()
        spin.set_size_request(36, 36)
        spin_box.append(spin)
        self.stack.add_named(spin_box, "loading")

        self.image_picture = Gtk.Picture()
        self.image_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.image_picture.set_can_shrink(True)
        self.image_picture.set_hexpand(True)
        self.image_picture.set_vexpand(True)
        self.stack.add_named(self.image_picture, "image")

        self.gif_picture = Gtk.Picture()
        self.gif_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.gif_picture.set_can_shrink(True)
        self.gif_picture.set_hexpand(True)
        self.gif_picture.set_vexpand(True)
        self.stack.add_named(self.gif_picture, "gif")

        self.video_widget = Gtk.Video()
        self.video_widget.set_autoplay(True)
        self.video_widget.set_hexpand(True)
        self.video_widget.set_vexpand(True)
        self.stack.add_named(self.video_widget, "video")

        self.fallback_page = Adw.StatusPage(
            icon_name="video-x-generic-symbolic",
            title=i18n.tr("media_playback_failed"),
            description=i18n.tr("media_fallback_desc"),
        )
        fallback_ext_btn = Gtk.Button(label=i18n.tr("open_external_btn"))
        fallback_ext_btn.add_css_class("pill")
        fallback_ext_btn.add_css_class("suggested-action")
        fallback_ext_btn.set_halign(Gtk.Align.CENTER)
        fallback_ext_btn.connect("clicked", lambda *_: self._open_current_externally())
        self.fallback_page.set_child(fallback_ext_btn)
        self.stack.add_named(self.fallback_page, "fallback")

        toolbar.set_content(self.stack)

        # Compact bottom action bar so "Open in External App" is always clear and reachable
        bottom_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom_bar.add_css_class("media-viewer-footer")
        self.footer_caption = Gtk.Label(xalign=0.0)
        self.footer_caption.add_css_class("msg-meta")
        self.footer_caption.set_ellipsize(Pango.EllipsizeMode.END)
        self.footer_caption.set_single_line_mode(True)
        self.footer_caption.set_hexpand(True)
        bottom_bar.append(self.footer_caption)

        self.ext_footer_btn = Gtk.Button()
        self.ext_footer_btn.add_css_class("flat")
        self.ext_footer_btn.set_child(
            Adw.ButtonContent(
                icon_name="document-open-symbolic",
                label=i18n.tr("open_external_btn"),
            )
        )
        self.ext_footer_btn.connect("clicked", lambda *_: self._open_current_externally())
        bottom_bar.append(self.ext_footer_btn)
        toolbar.add_bottom_bar(bottom_bar)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        toolbar.add_controller(key_ctrl)

        self.toast_overlay.set_child(toolbar)
        self.set_child(self.toast_overlay)

    def _on_key_pressed(self, _ctrl: Gtk.EventControllerKey, keyval: int, _kc: int, _state: Gdk.ModifierType) -> bool:
        if keyval == Gdk.KEY_space and self._active_stream is not None:
            if self._active_stream.get_playing():
                self._active_stream.pause()
            else:
                self._active_stream.play()
            return True
        if keyval == Gdk.KEY_Left:
            self.step_item(1 if i18n.is_rtl() else -1)
            return True
        if keyval == Gdk.KEY_Right:
            self.step_item(-1 if i18n.is_rtl() else 1)
            return True
        return False

    def _current_item(self) -> MediaViewerItem | None:
        if 0 <= self.current_index < len(self.items):
            return self.items[self.current_index]
        return None

    def step_item(self, delta: int) -> None:
        if not self.items:
            return
        nxt = self.current_index + delta
        if 0 <= nxt < len(self.items):
            self._show_index(nxt)

    def _update_nav_buttons(self) -> None:
        total = len(self.items)
        show_nav = total > 1
        self.prev_btn.set_visible(show_nav)
        self.next_btn.set_visible(show_nav)
        self.prev_btn.set_sensitive(self.current_index > 0)
        self.next_btn.set_sensitive(self.current_index + 1 < total)

    def _show_index(self, index: int) -> None:
        self._load_gen += 1
        gen = self._load_gen
        self.current_index = index
        item = self._current_item()
        self._stop_stream()
        self._current_texture = None
        self.error_banner.set_revealed(False)
        self.copy_btn.set_visible(False)
        self._update_nav_buttons()

        if item is None:
            return

        self._win_title.set_title(item.title or i18n.tr("media_viewer_title"))
        counter = (
            f"{format_digits(index + 1)} / {format_digits(len(self.items))}"
            if len(self.items) > 1
            else ""
        )
        sub_parts = [p for p in (counter, item.subtitle) if p]
        self._win_title.set_subtitle(" · ".join(sub_parts))
        self.footer_caption.set_text(item.title or "")

        has_path = item.path is not None and item.path.exists()
        self.save_btn.set_sensitive(has_path)
        self.ext_header_btn.set_sensitive(has_path)
        self.ext_footer_btn.set_sensitive(has_path)

        if has_path and item.path is not None:
            self._render_local_item(item, item.path)
            return

        if self._on_fetch_item is not None:
            self.stack.set_visible_child_name("loading")

            def on_fetched(path: Path | None, err: str | None) -> None:
                if gen != self._load_gen:
                    return
                if path is not None and path.exists():
                    item.path = path
                    self.save_btn.set_sensitive(True)
                    self.ext_header_btn.set_sensitive(True)
                    self.ext_footer_btn.set_sensitive(True)
                    self._render_local_item(item, path)
                else:
                    self.fallback_page.set_description(err or i18n.tr("media_playback_failed"))
                    self.stack.set_visible_child_name("fallback")

            self._on_fetch_item(item, on_fetched)
        else:
            self.stack.set_visible_child_name("fallback")

    def _render_local_item(self, item: MediaViewerItem, path: Path) -> None:
        ftype = str(item.file_inline.get("type") or "")
        ext = infer_file_extension(item.file_inline)
        self.footer_caption.set_text(str(path.name))

        if ftype == "Image" or ext in ("jpg", "jpeg", "png", "webp", "bmp"):
            try:
                tex = Gdk.Texture.new_from_filename(str(path))
                self._current_texture = tex
                self.image_picture.set_paintable(tex)
                self.copy_btn.set_visible(True)
                self.stack.set_visible_child_name("image")
                return
            except Exception as exc:
                self.fallback_page.set_description(str(exc))
                self.stack.set_visible_child_name("fallback")
                return

        if ftype == "Gif":
            stream = Gtk.MediaFile.new_for_filename(str(path))
            stream.set_loop(True)
            stream.set_muted(True)
            if stream.get_error() is None:
                self._active_stream = stream
                stream.connect("notify::error", self._on_viewer_stream_error)
                self.gif_picture.set_paintable(stream)
                self.stack.set_visible_child_name("gif")
                stream.play()
                return
            try:
                tex = Gdk.Texture.new_from_filename(str(path))
                self._current_texture = tex
                self.image_picture.set_paintable(tex)
                self.stack.set_visible_child_name("image")
                return
            except Exception:
                pass

        # Video (or animated fallback)
        stream = Gtk.MediaFile.new_for_filename(str(path))
        self._active_stream = stream
        stream.connect("notify::error", self._on_viewer_stream_error)
        self.video_widget.set_media_stream(stream)
        err = stream.get_error()
        if err is not None:
            self.error_banner.set_title(i18n.tr("media_playback_failed"))
            self.error_banner.set_revealed(True)
            self.fallback_page.set_description(str(err))
            self.stack.set_visible_child_name("fallback")
            return
        self.stack.set_visible_child_name("video")
        stream.play()

    def _on_viewer_stream_error(self, stream: Gtk.MediaFile, *_args: Any) -> None:
        err = stream.get_error()
        if err is not None:
            self.error_banner.set_title(i18n.tr("media_playback_failed"))
            self.error_banner.set_revealed(True)
            self.fallback_page.set_description(str(err))
            self.stack.set_visible_child_name("fallback")

    def _open_current_externally(self) -> None:
        item = self._current_item()
        if item is None or item.path is None:
            return
        if self._active_stream is not None and self._active_stream.get_playing():
            self._active_stream.pause()
        ok, err = open_file_externally(item.path)
        if not ok:
            self._show_local_toast(err or i18n.tr("media_playback_failed"))

    def _copy_current_image(self) -> None:
        if self._current_texture is None:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(self._current_texture)
            self._show_local_toast(i18n.tr("prof_copied_toast"))

    def _save_current_as(self) -> None:
        item = self._current_item()
        if item is None or item.path is None or not item.path.exists():
            return
        chooser = Gtk.FileDialog(title=i18n.tr("media_save_tooltip"))
        suggested = str(item.file_inline.get("file_name") or item.path.name)
        chooser.set_initial_name(suggested)
        src_path = item.path

        def on_saved(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                dest = dlg.save_finish(res)
                if dest is not None and dest.get_path():
                    shutil.copy2(src_path, dest.get_path())
                    self._show_local_toast(i18n.tr("file_saved_toast", path=dest.get_path()))
            except GLib.Error:
                pass
            except Exception as exc:
                self._show_local_toast(str(exc))

        parent_root = self.get_root()
        parent_win = parent_root if isinstance(parent_root, Gtk.Window) else None
        chooser.save(parent_win, None, on_saved)
