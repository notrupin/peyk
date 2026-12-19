"""Shared modern GTK4 + Libadwaita UI helpers."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from .. import i18n

if TYPE_CHECKING:
    from ..client import ShadClient
    from ..storage import MediaCache


def plain_toast(message: str) -> Adw.Toast:
    """Return an `Adw.Toast` with Pango markup parsing disabled before setting text."""
    toast = Adw.Toast()
    toast.set_use_markup(False)
    toast.set_title(str(message))
    return toast


def plain_action_row(
    title: str,
    subtitle: str = "",
    *,
    activatable: bool = False,
) -> Adw.ActionRow:
    """Create an `Adw.ActionRow` with Pango markup parsing disabled before setting text."""
    row = Adw.ActionRow(activatable=activatable)
    row.set_use_markup(False)
    row.set_title(title)
    if subtitle:
        row.set_subtitle(subtitle)
    return row


def open_external_uri(widget: Gtk.Widget | None, uri: str) -> None:
    """Open `uri` via GTK 4.10+ `Gtk.UriLauncher` using `widget`'s toplevel window if present."""
    clean_uri = str(uri or "").strip()
    if not clean_uri:
        return
    root = widget.get_root() if widget is not None else None
    parent = root if isinstance(root, Gtk.Window) else None
    Gtk.UriLauncher(uri=clean_uri).launch(parent, None, None)


def copy_to_clipboard(text: str, on_toast: Callable[[str], None] | None = None) -> None:
    """Copy `text` to the default clipboard and optionally trigger a confirmation toast."""
    if not text:
        return
    display = Gdk.Display.get_default()
    if display is not None:
        display.get_clipboard().set(text)
        if on_toast is not None:
            on_toast(i18n.tr("prof_copied_toast"))


def make_copyable_row(
    title: str,
    value: str,
    on_toast: Callable[[str], None] | None = None,
) -> Adw.ActionRow:
    """Create a Libadwaita `.property` action row with selectable text and a copy button."""
    row = plain_action_row(title, value)
    row.add_css_class("property")
    row.set_selectable(False)
    if hasattr(row, "set_subtitle_selectable"):
        row.set_subtitle_selectable(True)

    copy_btn = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
    copy_btn.add_css_class("flat")
    copy_btn.add_css_class("circular")
    copy_btn.set_valign(Gtk.Align.CENTER)
    copy_btn.set_tooltip_text(i18n.tr("prof_copy_tooltip"))
    copy_btn.connect("clicked", lambda *_b, txt=value: copy_to_clipboard(txt, on_toast))
    row.add_suffix(copy_btn)
    return row


def apply_avatar_from_descriptor(
    avatar: Adw.Avatar,
    desc: dict[str, Any] | None,
    *,
    client: ShadClient,
    media_cache: MediaCache,
    texture_cache: dict[str, Gdk.Texture],
) -> None:
    """Populate an `Adw.Avatar` from memory cache, disk cache, or remote download."""
    if not isinstance(desc, dict) or not desc.get("file_id"):
        avatar.set_custom_image(None)
        return
    fid = str(desc["file_id"])
    if fid in texture_cache:
        avatar.set_custom_image(texture_cache[fid])
        return

    cached = media_cache.get(fid, "avatar")
    if cached:
        try:
            tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(cached))
            texture_cache[fid] = tex
            avatar.set_custom_image(tex)
            return
        except Exception:
            pass

    if not desc.get("access_hash_rec"):
        return

    def worker() -> None:
        try:
            data = client.download_file(desc)
            media_cache.put(fid, data, "avatar")

            def apply() -> bool:
                try:
                    tex = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
                    texture_cache[fid] = tex
                    avatar.set_custom_image(tex)
                except Exception:
                    pass
                return False

            GLib.idle_add(apply)
        except Exception:
            pass

    threading.Thread(target=worker, daemon=True).start()
