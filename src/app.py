"""GTK4 + Libadwaita application entrypoint for peyk."""

from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import __version__, i18n
from .resources import load_css_into_provider
from .storage import MediaCache, SessionStore, SettingsStore
from .ui.main_window import MainWindow

APP_ID = "io.github.notrupin.Peyk"


class ShadApplication(Adw.Application):
    """Main Libadwaita application managing window lifecycle, CSS, and localization."""

    def __init__(
        self,
        settings_store: SettingsStore | None = None,
        application_id: str = APP_ID,
        flags: Gio.ApplicationFlags = Gio.ApplicationFlags.DEFAULT_FLAGS,
        version: str | None = None,
    ) -> None:
        super().__init__(
            application_id=application_id,
            flags=flags,
        )
        self.version = version or __version__
        self._window: MainWindow | None = None
        self.settings_store = settings_store or SettingsStore()
        self.session_store = SessionStore()
        self.media_cache = MediaCache()

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self._setup_app_actions()
        self._apply_saved_preferences()
        self._load_css()

    def _setup_app_actions(self) -> None:
        act_open_chat = Gio.SimpleAction.new("open-chat", GLib.VariantType.new("s"))
        act_open_chat.connect("activate", self._on_app_open_chat)
        self.add_action(act_open_chat)

        act_mark_read = Gio.SimpleAction.new("mark-chat-read", GLib.VariantType.new("s"))
        act_mark_read.connect("activate", self._on_app_mark_chat_read)
        self.add_action(act_mark_read)

        act_quit = Gio.SimpleAction.new("quit", None)
        act_quit.connect("activate", lambda *_: self.quit())
        self.add_action(act_quit)
        self.set_accels_for_action("app.quit", ["<Control>q"])

    def _on_app_open_chat(self, _action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        if param is None:
            return
        guid = param.get_string()
        self.do_activate()
        if self._window is not None and guid:
            self._window.open_chat_from_notification(guid)

    def _on_app_mark_chat_read(self, _action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        if param is None or self._window is None:
            return
        guid = param.get_string()
        if guid:
            self._window.mark_chat_read_from_notification(guid)

    def _apply_saved_preferences(self) -> None:
        settings = self.settings_store.load()
        lang = i18n.resolve_language(settings.get("language"))
        i18n.set_language(lang)
        Gtk.Widget.set_default_direction(
            Gtk.TextDirection.RTL if lang == "fa" else Gtk.TextDirection.LTR
        )

        scheme = settings.get("color_scheme")
        mgr = Adw.StyleManager.get_default()
        if scheme == "light":
            mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        elif scheme == "dark":
            mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        else:
            mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)

    def _load_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        if not load_css_into_provider(provider):
            return
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def switch_language(self, pref: str) -> None:
        """Persist language preference, update LTR/RTL direction, and rebuild the window."""
        settings = self.settings_store.load()
        settings["language"] = pref if pref in ("auto", "en", "fa") else "auto"
        self.settings_store.save(settings)

        lang = i18n.resolve_language(settings["language"])
        i18n.set_language(lang)
        Gtk.Widget.set_default_direction(
            Gtk.TextDirection.RTL if lang == "fa" else Gtk.TextDirection.LTR
        )

        old_win = self._window
        if old_win is None:
            return

        state = old_win.export_ui_state()
        client = old_win.client
        old_win.stop_background_tasks()

        new_win = MainWindow(
            self,
            client=client,
            session_store=old_win.session_store,
            media_cache=old_win.media_cache,
            settings_store=self.settings_store,
            on_language_change=self.switch_language,
            initial_state=state,
        )
        self._window = new_win
        new_win.present()
        old_win.destroy()

    def do_activate(self) -> None:
        if self._window is None:
            self._window = MainWindow(
                self,
                session_store=self.session_store,
                media_cache=self.media_cache,
                settings_store=self.settings_store,
                on_language_change=self.switch_language,
            )
        self._window.present()


def main(argv: list[str] | None = None, version: str | None = None) -> int:
    args = argv if argv is not None else sys.argv
    if "--check-imports" in args:
        return 0
    app = ShadApplication(version=version)
    return app.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
