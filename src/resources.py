"""Resource loading helpers supporting compiled GResource bundles and source checkouts."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from .storage import get_cache_dir

RESOURCE_PREFIX = "/io/github/notrupin/Peyk"


def source_data_path(*parts: str) -> Path:
    """Return a path inside the repository's `data/` directory when running unpacked."""
    return Path(__file__).resolve().parent.parent / "data" / Path(*parts)


def has_resource(rel_path: str) -> bool:
    """Return True if `rel_path` is registered in the compiled GResource bundle."""
    try:
        Gio.resources_get_info(
            f"{RESOURCE_PREFIX}/{rel_path.lstrip('/')}",
            Gio.ResourceLookupFlags.NONE,
        )
        return True
    except GLib.Error:
        return False


def load_css_into_provider(provider: Gtk.CssProvider) -> bool:
    """Load `style.css` from GResource or source checkout into `provider`."""
    if has_resource("style.css"):
        provider.load_from_resource(f"{RESOURCE_PREFIX}/style.css")
        return True
    css_path = source_data_path("gtk", "style.css")
    if css_path.is_file():
        provider.load_from_path(str(css_path))
        return True
    return False


def load_logo_paintable() -> Gdk.Paintable | None:
    """Load the bundled Peyk SVG logo as a Gdk.Paintable, or return None."""
    try:
        if has_resource("peyk-logo.svg"):
            return Gdk.Texture.new_from_resource(f"{RESOURCE_PREFIX}/peyk-logo.svg")
        logo_path = source_data_path("icons", "scalable", "actions", "peyk-logo.svg")
        if logo_path.is_file():
            return Gdk.Texture.new_from_filename(str(logo_path))
    except Exception:
        return None
    return None


def load_logo_gicon() -> Gio.Icon | None:
    """Load the bundled Peyk SVG logo as a Gio.Icon, or return None."""
    try:
        if has_resource("peyk-logo.svg"):
            data = Gio.resources_lookup_data(
                f"{RESOURCE_PREFIX}/peyk-logo.svg",
                Gio.ResourceLookupFlags.NONE,
            )
            return Gio.BytesIcon.new(data)
        logo_path = source_data_path("icons", "scalable", "actions", "peyk-logo.svg")
        if logo_path.is_file():
            return Gio.FileIcon.new(Gio.File.new_for_path(str(logo_path)))
    except Exception:
        return None
    return None


def get_logo_file_path() -> str:
    """Return a filesystem path to the Peyk SVG logo for desktop notification fallbacks."""
    logo_path = source_data_path("icons", "scalable", "actions", "peyk-logo.svg")
    if logo_path.is_file():
        return str(logo_path)
    if has_resource("peyk-logo.svg"):
        try:
            cache_dir = get_cache_dir() / "notif-icons"
            cache_dir.mkdir(parents=True, exist_ok=True)
            cached = cache_dir / "peyk-logo.svg"
            if not cached.is_file():
                data = Gio.resources_lookup_data(
                    f"{RESOURCE_PREFIX}/peyk-logo.svg",
                    Gio.ResourceLookupFlags.NONE,
                )
                raw = data.get_data()
                if raw:
                    cached.write_bytes(raw)
            if cached.is_file():
                return str(cached)
        except Exception:
            pass
    return ""
