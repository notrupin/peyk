"""Main GTK4 + Libadwaita application window composing sidebar, timeline, actions & composer."""

from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import threading
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .. import i18n
from ..client import ShadApiError, ShadClient
from ..models import extract_guid
from ..notifications import NotificationManager
from ..socket_client import ShadSocketClient
from ..storage import DraftStore, MediaCache, SessionStore, SettingsStore
from .chat_profile_dialog import ChatProfileDialog
from .chat_row import ChatRow
from .chat_sync import ChatSyncMixin
from .chat_timeline import ChatTimelineMixin
from .composer_media import ComposerMediaMixin
from .feature_dialogs import ContactsDialog, FoldersDialog, StickerGifPopover
from .helpers import plain_toast
from .login_view import LoginView
from .media_viewer import AudioPlaybackController, MiniAudioBar
from .message_actions import MessageActionsMixin
from .message_row import DEFAULT_REACTIONS, MessageBubble
from .profile_dialog import OwnProfileDialog


from ..resources import load_logo_paintable


class MainWindow(
    ChatSyncMixin,
    ChatTimelineMixin,
    MessageActionsMixin,
    ComposerMediaMixin,
    Adw.ApplicationWindow,
):
    """Primary desktop window hosting login flow and split-pane messenger."""

    def __init__(
        self,
        application: Adw.Application,
        client: ShadClient | None = None,
        session_store: SessionStore | None = None,
        media_cache: MediaCache | None = None,
        settings_store: SettingsStore | None = None,
        on_language_change: Callable[[str], None] | None = None,
        initial_state: dict[str, Any] | None = None,
        draft_store: DraftStore | None = None,
    ) -> None:
        super().__init__(application=application)
        self.set_title(i18n.tr("app_title"))
        self.set_default_size(940, 620)
        self.set_size_request(360, 294)

        self.client = client or ShadClient()
        self.session_store = session_store or SessionStore()
        self.media_cache = media_cache or MediaCache()
        self.settings_store = settings_store or SettingsStore()
        self.settings = self.settings_store.load()
        if draft_store is not None:
            self.draft_store = draft_store
        elif settings_store is not None:
            self.draft_store = DraftStore(self.settings_store.path.with_name("drafts.json"))
        elif session_store is not None:
            self.draft_store = DraftStore(self.session_store.path.with_name("drafts.json"))
        else:
            self.draft_store = DraftStore()
        self._on_language_change = on_language_change
        self._avatar_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="shad-avatar")

        # In-memory messenger state (optionally restored across live language switch)
        state = initial_state or {}
        self.chats: dict[str, dict[str, Any]] = state.get("chats") or {}
        self.abs_map: dict[str, dict[str, Any]] = state.get("abs_map") or {}
        self.folders: list[dict[str, Any]] = state.get("folders") or []
        self.available_reactions: list[dict[str, Any]] = (
            state.get("available_reactions") or list(DEFAULT_REACTIONS)
        )
        self.chat_state: dict[str, Any] = state.get("chat_state") or {
            "has_continue": False,
            "start_id": None,
            "state": None,
        }
        self.convs: dict[str, dict[str, Any]] = state.get("convs") or {}
        self.drafts: dict[str, dict[str, Any]] = (
            state.get("drafts") if isinstance(state.get("drafts"), dict) else self.draft_store.load()
        )
        self.active_chat_guid: str | None = state.get("active_chat_guid")
        self.filter_category: str = state.get("filter_category") or "all"
        self.search_query: str = state.get("search_query") or ""
        self.chat_search_query: str = state.get("chat_search_query") or ""
        self.reply_to_msg: dict[str, Any] | None = None
        self.auto_mark_read: bool = bool(self.settings.get("auto_mark_read", False))
        self.notifications_enabled: bool = bool(self.settings.get("notifications_enabled", True))
        self.notification_preview: bool = bool(self.settings.get("notification_preview", True))
        self._silent_send: bool = False
        self._selection_mode: bool = False
        self._selected_message_ids: set[str] = set()
        self._restoring_draft: bool = False
        self._activity_timers: dict[str, int] = {}
        self._sidebar_typing_timers: dict[str, int] = {}
        self._poll_timer_id: int | None = None
        self._seen_timer_id: int | None = None
        self._pending_seen_guids: dict[str, str] = {}
        self._last_seen_sent_by_guid: dict[str, str] = {}
        self._last_typing_sent: float = 0.0
        self._avatar_inflight: set[str] = set()
        self._media_inflight: set[str] = set()
        self._pending_pictures_by_file: dict[str, list[Gtk.Picture]] = {}
        restored_tex = state.get("texture_cache")
        self._texture_cache: OrderedDict[str, Gdk.Texture] = (
            OrderedDict(restored_tex) if isinstance(restored_tex, dict) else OrderedDict()
        )
        self._rows_by_guid: dict[str, ChatRow] = {}
        self._ordered_row_guids: list[str] = []
        self._msg_render_limit_by_guid: dict[str, int] = {}
        self._message_widgets_by_id: dict[str, MessageBubble] = {}
        self._unread_marker_count_by_guid: dict[str, int] = {}
        self._folder_toggles: list[Adw.Toggle] = []
        self._archived_toggle: Adw.Toggle | None = None
        self._ws_has_connected_once: bool = False
        self._was_ws_disconnected: bool = False
        self._dcs_refreshed_at: float = 0.0
        self._syncing_convs: set[str] = set()
        self._inchat_match_ids: list[str] = []
        self._inchat_match_index: int = -1

        self.notifications = NotificationManager(app=application)
        self.audio_controller = AudioPlaybackController(
            on_open_error=lambda err: self.show_toast(err)
        )
        self.audio_controller.subscribe(self._on_audio_controller_changed)
        self._last_audio_error_announced: str | None = None

        self.socket_client = ShadSocketClient(
            auth_provider=lambda: self.client.auth,
            urls_provider=self.client.socket_urls,
            on_push=lambda payload: GLib.idle_add(self._on_ws_push, payload),
            on_status=lambda ok, detail: GLib.idle_add(self._on_ws_status, ok, detail),
            on_refresh_dcs=self._refresh_dcs_from_socket,
        )

        self._setup_actions()
        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_window_active_changed)

        if state.get("has_restored_session") and self.client.is_authenticated:
            self.root_stack.set_visible_child_name("messenger")
            self.socket_client.start()
            self._start_poll_timer()
            self._sync_folder_toggles()
            if self.chats:
                self.notifications.record_initial_watermarks(self.chats)
                self._rebuild_chat_list()
                self.load_more_chats_btn.set_visible(bool(self.chat_state.get("has_continue")))
            else:
                self.sidebar_stack.set_visible_child_name("loading")
                self._refresh_all()
            if self.active_chat_guid and self.active_chat_guid in self.chats:
                self.content_stack.set_visible_child_name("chat")
                self.split_view.set_show_content(True)
                self._update_active_header()
                if self.active_chat_guid in self.convs:
                    self._render_messages(scroll_to_bottom=True)
        else:
            saved = self.session_store.load()
            if saved:
                self.client.load_session(saved)
                self._enter_messenger()
            else:
                self.root_stack.set_visible_child_name("login")

    def export_ui_state(self) -> dict[str, Any]:
        """Snapshot in-memory messenger state for seamless live language switching."""
        return {
            "has_restored_session": self.client.is_authenticated,
            "chats": self.chats,
            "abs_map": self.abs_map,
            "folders": self.folders,
            "available_reactions": self.available_reactions,
            "chat_state": self.chat_state,
            "convs": self.convs,
            "drafts": self.drafts,
            "active_chat_guid": self.active_chat_guid,
            "filter_category": self.filter_category,
            "search_query": self.search_query,
            "chat_search_query": self.chat_search_query,
            "texture_cache": dict(self._texture_cache),
        }

    def _put_texture_cache(self, key: str, tex: Gdk.Texture, *, max_items: int = 300) -> None:
        if not key:
            return
        self._texture_cache[key] = tex
        if isinstance(self._texture_cache, OrderedDict):
            self._texture_cache.move_to_end(key)
            while len(self._texture_cache) > max_items:
                self._texture_cache.popitem(last=False)

    def stop_background_tasks(self) -> None:
        """Stop timers, WebSocket, and avatar pool without clearing saved session."""
        self._stop_poll_timer()
        if self._seen_timer_id is not None:
            GLib.source_remove(self._seen_timer_id)
            self._seen_timer_id = None
        for tid in list(self._activity_timers.values()):
            GLib.source_remove(tid)
        self._activity_timers.clear()
        for tid in list(self._sidebar_typing_timers.values()):
            GLib.source_remove(tid)
        self._sidebar_typing_timers.clear()
        self.audio_controller.stop()
        self.socket_client.stop()
        self._avatar_pool.shutdown(wait=False)

    # ------------------------------------------------------------------
    # Actions & UI Construction
    # ------------------------------------------------------------------

    def _setup_actions(self) -> None:
        act_refresh = Gio.SimpleAction.new("refresh", None)
        act_refresh.connect("activate", lambda *_: self._refresh_all())
        self.add_action(act_refresh)

        act_prefs = Gio.SimpleAction.new("preferences", None)
        act_prefs.connect("activate", lambda *_: self._show_preferences_dialog())
        self.add_action(act_prefs)

        act_profile = Gio.SimpleAction.new("profile", None)
        act_profile.connect("activate", lambda *_: self._show_profile_dialog())
        self.add_action(act_profile)

        act_logout = Gio.SimpleAction.new("logout", None)
        act_logout.connect("activate", lambda *_: self._confirm_logout())
        self.add_action(act_logout)

        act_auto_seen = Gio.SimpleAction.new_stateful(
            "auto-seen",
            None,
            GLib.Variant.new_boolean(self.auto_mark_read),
        )
        act_auto_seen.connect("change-state", self._on_toggle_auto_seen)
        self.add_action(act_auto_seen)

        act_notif_enabled = Gio.SimpleAction.new_stateful(
            "notifications-enabled",
            None,
            GLib.Variant.new_boolean(self.notifications_enabled),
        )
        act_notif_enabled.connect("change-state", self._on_toggle_notifications)
        self.add_action(act_notif_enabled)

        act_notif_preview = Gio.SimpleAction.new_stateful(
            "notification-preview",
            None,
            GLib.Variant.new_boolean(self.notification_preview),
        )
        act_notif_preview.connect("change-state", self._on_toggle_notification_preview)
        self.add_action(act_notif_preview)

        act_theme = Gio.SimpleAction.new_stateful(
            "color-scheme",
            GLib.VariantType.new("s"),
            GLib.Variant.new_string(str(self.settings.get("color_scheme") or "default")),
        )
        act_theme.connect("change-state", self._on_change_color_scheme)
        self.add_action(act_theme)

        act_lang = Gio.SimpleAction.new_stateful(
            "language",
            GLib.VariantType.new("s"),
            GLib.Variant.new_string(str(self.settings.get("language") or "auto")),
        )
        act_lang.connect("change-state", self._on_change_language)
        self.add_action(act_lang)

        act_search = Gio.SimpleAction.new("toggle-search", None)
        act_search.connect("activate", lambda *_: self._toggle_sidebar_search())
        self.add_action(act_search)

        act_chat_info = Gio.SimpleAction.new("chat-info", None)
        act_chat_info.connect("activate", lambda *_: self._show_chat_info_dialog())
        self.add_action(act_chat_info)

        act_reload_msgs = Gio.SimpleAction.new("reload-messages", None)
        act_reload_msgs.connect("activate", lambda *_: self._reload_active_messages())
        self.add_action(act_reload_msgs)

        act_saved = Gio.SimpleAction.new("saved-messages", None)
        act_saved.connect("activate", lambda *_: self._open_saved_messages())
        self.add_action(act_saved)

        act_contacts = Gio.SimpleAction.new("contacts", None)
        act_contacts.connect("activate", lambda *_: self._show_contacts_dialog())
        self.add_action(act_contacts)

        act_folders = Gio.SimpleAction.new("manage-folders", None)
        act_folders.connect("activate", lambda *_: self._show_folders_dialog())
        self.add_action(act_folders)

        act_select = Gio.SimpleAction.new("select-messages", None)
        act_select.connect("activate", lambda *_: self._set_selection_mode(not self._selection_mode))
        self.add_action(act_select)

        act_mark_active_read = Gio.SimpleAction.new("mark-active-read", None)
        act_mark_active_read.connect("activate", lambda *_: self._mark_active_chat_read())
        self.add_action(act_mark_active_read)

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.root_stack = Gtk.Stack()
        self.root_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.root_stack.set_hhomogeneous(False)
        self.root_stack.set_vhomogeneous(False)

        self.login_view = LoginView(self.client, self._on_login_success)
        self.root_stack.add_named(self.login_view, "login")

        self.split_view = Adw.NavigationSplitView()
        self.split_view.set_min_sidebar_width(250)
        self.split_view.set_max_sidebar_width(305)
        self.split_view.set_sidebar_width_fraction(0.28)

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 660sp"))
        bp.add_setter(self.split_view, "collapsed", True)
        self.add_breakpoint(bp)

        self._header_size_group = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL)
        self.split_view.set_sidebar(self._build_sidebar_page())
        self.split_view.set_content(self._build_content_page())
        self.split_view.connect("notify::collapsed", self._on_split_view_collapsed_changed)
        self.split_view.connect("notify::show-content", self._on_split_view_show_content_changed)
        self.root_stack.add_named(self.split_view, "messenger")

        self.toast_overlay.set_child(self.root_stack)
        self.set_content(self.toast_overlay)

    def _build_sidebar_page(self) -> Adw.NavigationPage:
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self._header_size_group.add_widget(header)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title_box.set_valign(Gtk.Align.CENTER)
        title_box.set_halign(Gtk.Align.CENTER)
        title_lbl = Gtk.Label(label=i18n.tr("chats_title"))
        title_lbl.add_css_class("heading")
        title_lbl.set_halign(Gtk.Align.CENTER)
        title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        title_box.append(title_lbl)

        self.ws_status_lbl = Gtk.Label(label=i18n.tr("ws_connecting"))
        self.ws_status_lbl.add_css_class("ws-dot-offline")
        self.ws_status_lbl.set_halign(Gtk.Align.CENTER)
        self.ws_status_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.ws_status_lbl.set_max_width_chars(22)
        title_box.append(self.ws_status_lbl)
        header.set_title_widget(title_box)

        refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_btn.set_tooltip_text(i18n.tr("refresh_chats_tooltip"))
        refresh_btn.connect("clicked", lambda *_: self._refresh_all())
        header.pack_start(refresh_btn)

        menu = Gio.Menu()
        sec_nav = Gio.Menu()
        sec_nav.append(i18n.tr("menu_saved_messages"), "win.saved-messages")
        sec_nav.append(i18n.tr("menu_contacts"), "win.contacts")
        sec_nav.append(i18n.tr("menu_folders"), "win.manage-folders")
        menu.append_section(None, sec_nav)

        sec_main = Gio.Menu()
        sec_main.append(i18n.tr("menu_preferences"), "win.preferences")
        sec_main.append(i18n.tr("menu_auto_seen"), "win.auto-seen")
        sec_main.append(i18n.tr("menu_profile"), "win.profile")
        menu.append_section(None, sec_main)

        sec_account = Gio.Menu()
        sec_account.append(i18n.tr("menu_logout"), "win.logout")
        menu.append_section(None, sec_account)

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic")
        menu_btn.set_menu_model(menu)
        header.pack_end(menu_btn)

        self.sidebar_search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic")
        self.sidebar_search_btn.set_tooltip_text(i18n.tr("toggle_search_tooltip"))
        header.pack_end(self.sidebar_search_btn)

        toolbar.add_top_bar(header)

        search_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.search_entry = Gtk.SearchEntry(placeholder_text=i18n.tr("search_chats_placeholder"))
        self.search_entry.set_hexpand(True)
        if self.search_query:
            self.search_entry.set_text(self.search_query)
        self.search_entry.connect("search-changed", self._on_search_changed)
        search_inner.append(self.search_entry)

        self.global_search_btn = Gtk.Button(label=i18n.tr("global_search_btn"))
        self.global_search_btn.add_css_class("flat")
        self.global_search_btn.set_visible(bool(self.search_query.strip()))
        self.global_search_btn.connect("clicked", lambda *_: self._run_global_search())
        search_inner.append(self.global_search_btn)

        self.sidebar_search_bar = Gtk.SearchBar()
        self.sidebar_search_bar.set_child(search_inner)
        self.sidebar_search_bar.connect_entry(self.search_entry)
        self.sidebar_search_btn.connect(
            "toggled",
            lambda b: (
                self.sidebar_search_bar.set_search_mode(b.get_active()),
                self.search_entry.grab_focus() if b.get_active() else self.search_entry.set_text(""),
            ),
        )
        self.sidebar_search_bar.connect(
            "notify::search-mode-enabled",
            lambda sb, _p: self.sidebar_search_btn.set_active(sb.get_search_mode())
            if self.sidebar_search_btn.get_active() != sb.get_search_mode()
            else None,
        )
        if self.search_query:
            self.sidebar_search_btn.set_active(True)
            self.sidebar_search_bar.set_search_mode(True)
        toolbar.add_top_bar(self.sidebar_search_bar)

        sidebar_content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.filter_group = Adw.ToggleGroup()
        self.filter_group.set_homogeneous(False)
        for name, label in (
            ("all", i18n.tr("filter_all")),
            ("unread", i18n.tr("filter_unread")),
            ("user", i18n.tr("filter_user")),
            ("group", i18n.tr("filter_group")),
            ("channel", i18n.tr("filter_channel")),
        ):
            t = Adw.Toggle(name=name, label=label)
            self.filter_group.add(t)
        self.filter_group.set_active_name(self.filter_category)
        self.filter_group.connect("notify::active-name", self._on_filter_changed)

        filter_scroll = Gtk.ScrolledWindow()
        filter_scroll.add_css_class("filter-strip")
        filter_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        filter_scroll.set_child(self.filter_group)
        sidebar_content_box.append(filter_scroll)

        self.offline_banner = Adw.Banner(
            title=i18n.tr("ws_offline_banner"),
            button_label=i18n.tr("reconnect_btn"),
        )
        self.offline_banner.set_revealed(False)
        self.offline_banner.connect("button-clicked", lambda *_: self._reconnect_now())
        sidebar_content_box.append(self.offline_banner)

        self.sidebar_stack = Gtk.Stack()
        self.sidebar_stack.set_vexpand(True)

        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        loading_box.set_valign(Gtk.Align.CENTER)
        loading_box.set_halign(Gtk.Align.CENTER)
        loading_box.append(Adw.Spinner())
        loading_box.append(Gtk.Label(label=i18n.tr("loading_chats")))
        self.sidebar_stack.add_named(loading_box, "loading")

        list_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.chat_scroll = Gtk.ScrolledWindow(vexpand=True)
        self.chat_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        list_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.chat_listbox = Gtk.ListBox()
        self.chat_listbox.set_selection_mode(
            Gtk.SelectionMode.NONE if self.split_view.get_collapsed() else Gtk.SelectionMode.SINGLE
        )
        self.chat_listbox.set_activate_on_single_click(True)
        self.chat_listbox.add_css_class("navigation-sidebar")
        self.chat_listbox.connect("row-selected", self._on_chat_row_selected)
        self.chat_listbox.connect("row-activated", self._on_chat_row_activated)
        list_inner.append(self.chat_listbox)

        self.load_more_chats_btn = Gtk.Button(label=i18n.tr("load_more_chats"))
        self.load_more_chats_btn.add_css_class("flat")
        self.load_more_chats_btn.set_margin_bottom(10)
        self.load_more_chats_btn.set_visible(False)
        self.load_more_chats_btn.connect("clicked", lambda *_: self._load_more_chats())
        list_inner.append(self.load_more_chats_btn)

        self.chat_scroll.set_child(list_inner)
        list_container.append(self.chat_scroll)
        self.sidebar_stack.add_named(list_container, "list")

        empty_chats = Adw.StatusPage(
            icon_name="system-search-symbolic",
            title=i18n.tr("no_chats_title"),
            description=i18n.tr("no_chats_desc"),
        )
        empty_chats.add_css_class("compact")
        self.sidebar_stack.add_named(empty_chats, "empty")

        sidebar_content_box.append(self.sidebar_stack)
        toolbar.set_content(sidebar_content_box)
        return Adw.NavigationPage.new(toolbar, i18n.tr("chats_title"))

    def _build_content_page(self) -> Adw.NavigationPage:
        self.content_stack = Gtk.Stack()
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        empty_toolbar = Adw.ToolbarView()
        empty_header = Adw.HeaderBar()
        empty_header.set_title_widget(Gtk.Box())
        self._header_size_group.add_widget(empty_header)
        empty_toolbar.add_top_bar(empty_header)

        empty_page = Adw.StatusPage(
            title=i18n.tr("empty_chat_title"),
            description=i18n.tr("empty_chat_desc"),
        )
        logo = load_logo_paintable()
        if logo is not None:
            empty_page.set_paintable(logo)
        else:
            empty_page.set_icon_name("chat-message-new-symbolic")
        empty_toolbar.set_content(empty_page)
        self.content_stack.add_named(empty_toolbar, "empty")

        chat_toolbar = Adw.ToolbarView()

        chat_header = Adw.HeaderBar()
        self._header_size_group.add_widget(chat_header)
        header_title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_title_box.set_valign(Gtk.Align.CENTER)
        header_title_box.set_tooltip_text(i18n.tr("chat_info_tooltip"))
        header_title_box.add_css_class("chat-header-title-btn")
        self.active_avatar = Adw.Avatar(size=28, show_initials=True)
        header_title_box.append(self.active_avatar)

        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title_col.set_valign(Gtk.Align.CENTER)
        self.active_title_lbl = Gtk.Label(xalign=0.0)
        self.active_title_lbl.add_css_class("heading")
        self.active_title_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.active_title_lbl.set_single_line_mode(True)
        self.active_title_lbl.set_max_width_chars(24)
        self.active_subtitle_lbl = Gtk.Label(xalign=0.0)
        self.active_subtitle_lbl.add_css_class("msg-meta")
        self.active_subtitle_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.active_subtitle_lbl.set_single_line_mode(True)
        self.active_subtitle_lbl.set_max_width_chars(24)
        title_col.append(self.active_title_lbl)
        title_col.append(self.active_subtitle_lbl)
        header_title_box.append(title_col)
        title_click = Gtk.GestureClick()
        title_click.connect("pressed", lambda *_: self._show_chat_info_dialog())
        header_title_box.add_controller(title_click)
        chat_header.set_title_widget(header_title_box)

        chat_menu = Gio.Menu()
        chat_menu.append(i18n.tr("chat_info_tooltip"), "win.chat-info")
        chat_menu.append(i18n.tr("mark_read_tooltip"), "win.mark-active-read")
        chat_menu.append(i18n.tr("select_mode_btn"), "win.select-messages")
        chat_menu.append(i18n.tr("refresh_msgs_tooltip"), "win.reload-messages")
        chat_menu_btn = Gtk.MenuButton(icon_name="view-more-symbolic")
        chat_menu_btn.set_menu_model(chat_menu)
        chat_header.pack_end(chat_menu_btn)

        self.inchat_search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic")
        self.inchat_search_btn.set_tooltip_text(i18n.tr("inchat_search_tooltip"))
        self.inchat_search_btn.connect("toggled", self._on_inchat_search_toggled)
        chat_header.pack_end(self.inchat_search_btn)

        self.mark_read_btn = Gtk.Button.new_from_icon_name("object-select-symbolic")
        self.mark_read_btn.set_tooltip_text(i18n.tr("mark_read_tooltip"))
        self.mark_read_btn.connect("clicked", lambda *_: self._mark_active_chat_read())
        chat_header.pack_end(self.mark_read_btn)

        bp_narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 460sp"))
        bp_narrow.add_setter(self.split_view, "collapsed", True)
        bp_narrow.add_setter(self.mark_read_btn, "visible", False)
        self.add_breakpoint(bp_narrow)

        chat_toolbar.add_top_bar(chat_header)

        self.inchat_search_bar = Gtk.SearchBar()
        inchat_search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.inchat_search_entry = Gtk.SearchEntry(
            placeholder_text=i18n.tr("inchat_search_placeholder")
        )
        self.inchat_search_entry.set_hexpand(True)
        self.inchat_search_entry.connect("search-changed", self._on_inchat_search_changed)
        self.inchat_search_entry.connect("activate", lambda *_: self._run_inchat_server_search())
        inchat_search_box.append(self.inchat_search_entry)

        self.inchat_match_lbl = Gtk.Label(label="")
        self.inchat_match_lbl.add_css_class("msg-meta")
        self.inchat_match_lbl.set_visible(False)
        inchat_search_box.append(self.inchat_match_lbl)

        self.inchat_prev_btn = Gtk.Button.new_from_icon_name("go-up-symbolic")
        self.inchat_prev_btn.add_css_class("flat")
        self.inchat_prev_btn.set_tooltip_text(i18n.tr("inchat_search_prev"))
        self.inchat_prev_btn.set_visible(False)
        self.inchat_prev_btn.connect("clicked", lambda *_: self._step_inchat_match(-1))
        inchat_search_box.append(self.inchat_prev_btn)

        self.inchat_next_btn = Gtk.Button.new_from_icon_name("go-down-symbolic")
        self.inchat_next_btn.add_css_class("flat")
        self.inchat_next_btn.set_tooltip_text(i18n.tr("inchat_search_next"))
        self.inchat_next_btn.set_visible(False)
        self.inchat_next_btn.connect("clicked", lambda *_: self._step_inchat_match(1))
        inchat_search_box.append(self.inchat_next_btn)

        self.inchat_server_btn = Gtk.Button(label=i18n.tr("inchat_search_server_btn"))
        self.inchat_server_btn.add_css_class("flat")
        self.inchat_server_btn.connect("clicked", lambda *_: self._run_inchat_server_search())
        inchat_search_box.append(self.inchat_server_btn)

        self.inchat_search_bar.set_child(inchat_search_box)
        self.inchat_search_bar.connect_entry(self.inchat_search_entry)
        chat_toolbar.add_top_bar(self.inchat_search_bar)

        self.pinned_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.pinned_bar.add_css_class("pinned-bar")
        self.pinned_bar.set_visible(False)
        self.pinned_bar.set_tooltip_text(i18n.tr("jump_pinned_tooltip"))
        self.pinned_bar.append(Gtk.Image.new_from_icon_name("view-pin-symbolic"))
        self.pinned_lbl = Gtk.Label(xalign=0.0)
        self.pinned_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.pinned_lbl.set_hexpand(True)
        self.pinned_bar.append(self.pinned_lbl)
        pin_click = Gtk.GestureClick()
        pin_click.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        pin_click.connect("pressed", lambda *_: self._jump_to_pinned_message())
        self.pinned_bar.add_controller(pin_click)
        chat_toolbar.add_top_bar(self.pinned_bar)

        self.mini_audio_bar = MiniAudioBar(self.audio_controller, on_toast=self.show_toast)
        chat_toolbar.add_top_bar(self.mini_audio_bar)

        msg_overlay = Gtk.Overlay()
        msg_overlay.set_vexpand(True)
        msg_overlay.set_hexpand(True)

        self.scroll_btn_revealer = Gtk.Revealer()
        self.scroll_btn_revealer.set_transition_type(Gtk.RevealerTransitionType.CROSSFADE)
        self.scroll_btn_revealer.set_valign(Gtk.Align.END)
        self.scroll_btn_revealer.set_halign(Gtk.Align.END)
        self.scroll_btn_revealer.set_margin_end(20)
        self.scroll_btn_revealer.set_margin_bottom(20)
        self.scroll_btn_revealer.set_visible(False)
        self.scroll_btn_revealer.connect(
            "notify::child-revealed",
            lambda r, _p: r.set_visible(False) if (not r.get_reveal_child() and not r.get_child_revealed()) else None,
        )
        scroll_btn = Gtk.Button.new_from_icon_name("go-bottom-symbolic")
        scroll_btn.add_css_class("osd")
        scroll_btn.add_css_class("circular")
        scroll_btn.set_tooltip_text(i18n.tr("scroll_bottom_tooltip"))
        scroll_btn.connect("clicked", lambda *_: self._scroll_messages_to_bottom())
        self.scroll_btn_revealer.set_child(scroll_btn)
        msg_overlay.add_overlay(self.scroll_btn_revealer)

        self.msg_scroll = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.msg_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        vadj = self.msg_scroll.get_vadjustment()
        vadj.connect("value-changed", lambda *_: self._update_scroll_bottom_btn())
        vadj.connect("notify::upper", lambda *_: self._update_scroll_bottom_btn())

        clamp = Adw.Clamp(maximum_size=760, tightening_threshold=560)
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(12)

        msg_outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        self.older_msgs_btn = Gtk.Button(label=i18n.tr("load_older_msgs"))
        self.older_msgs_btn.add_css_class("flat")
        self.older_msgs_btn.set_halign(Gtk.Align.CENTER)
        self.older_msgs_btn.set_visible(False)
        self.older_msgs_btn.connect("clicked", lambda *_: self._load_older_messages())
        msg_outer.append(self.older_msgs_btn)

        self.msg_loading_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.msg_loading_box.set_halign(Gtk.Align.CENTER)
        self.msg_loading_box.append(Adw.Spinner())
        self.msg_loading_box.append(Gtk.Label(label=i18n.tr("loading_msgs")))
        self.msg_loading_box.set_visible(False)
        msg_outer.append(self.msg_loading_box)

        self.msg_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        msg_outer.append(self.msg_list_box)

        clamp.set_child(msg_outer)
        self.msg_scroll.set_child(clamp)
        msg_overlay.set_child(self.msg_scroll)
        chat_toolbar.set_content(msg_overlay)

        composer_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.select_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.select_bar.add_css_class("select-action-bar")
        self.select_bar.set_visible(False)
        self.select_count_lbl = Gtk.Label(xalign=0.0)
        self.select_count_lbl.add_css_class("heading")
        self.select_count_lbl.set_hexpand(True)
        self.select_bar.append(self.select_count_lbl)

        sel_fwd_btn = Gtk.Button(label=i18n.tr("select_forward_btn"))
        sel_fwd_btn.add_css_class("suggested-action")
        sel_fwd_btn.connect("clicked", lambda *_: self._bulk_forward_selected())
        self.select_bar.append(sel_fwd_btn)

        sel_del_btn = Gtk.Button(label=i18n.tr("select_delete_btn"))
        sel_del_btn.add_css_class("destructive-action")
        sel_del_btn.connect("clicked", lambda *_: self._bulk_delete_selected())
        self.select_bar.append(sel_del_btn)

        sel_cancel_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        sel_cancel_btn.add_css_class("flat")
        sel_cancel_btn.add_css_class("circular")
        sel_cancel_btn.connect("clicked", lambda *_: self._set_selection_mode(False))
        self.select_bar.append(sel_cancel_btn)
        composer_container.append(self.select_bar)

        self.reply_preview_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.reply_preview_bar.add_css_class("related-event-toolbar")
        self.reply_preview_bar.set_visible(False)
        self.reply_preview_lbl = Gtk.Label(xalign=0.0)
        self.reply_preview_lbl.add_css_class("related-event-accent")
        self.reply_preview_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.reply_preview_lbl.set_hexpand(True)
        self.reply_preview_bar.append(self.reply_preview_lbl)
        cancel_reply_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        cancel_reply_btn.add_css_class("flat")
        cancel_reply_btn.add_css_class("circular")
        cancel_reply_btn.connect("clicked", lambda *_: self._set_reply_target(None))
        self.reply_preview_bar.append(cancel_reply_btn)
        composer_container.append(self.reply_preview_bar)

        self.composer_stack = Gtk.Stack()
        self.composer_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self.composer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.composer_box.add_css_class("composer-box")

        pill_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        pill_box.add_css_class("composer-pill")
        pill_box.set_hexpand(True)

        self.attach_btn = Gtk.Button.new_from_icon_name("mail-attachment-symbolic")
        self.attach_btn.add_css_class("flat")
        self.attach_btn.add_css_class("circular")
        self.attach_btn.set_tooltip_text(i18n.tr("attach_tooltip"))
        self.attach_btn.connect("clicked", lambda *_: self._on_attach_file())
        pill_box.append(self.attach_btn)

        self.emoji_btn = Gtk.MenuButton(icon_name="face-smile-symbolic")
        self.emoji_btn.add_css_class("flat")
        self.emoji_btn.add_css_class("circular")
        self.emoji_btn.set_direction(Gtk.ArrowType.UP)
        self.emoji_btn.set_create_popup_func(self._create_emoji_popover)
        self.emoji_btn.set_tooltip_text(i18n.tr("emoji_tooltip"))
        pill_box.append(self.emoji_btn)

        self.sticker_popover = StickerGifPopover(
            client=self.client,
            media_cache=self.media_cache,
            texture_cache=self._texture_cache,
            on_send_sticker=self._on_send_sticker,
            on_send_gif=self._on_send_gif,
        )
        self.sticker_btn = Gtk.MenuButton(icon_name="view-grid-symbolic")
        self.sticker_btn.add_css_class("flat")
        self.sticker_btn.add_css_class("circular")
        self.sticker_btn.set_direction(Gtk.ArrowType.UP)
        self.sticker_btn.set_popover(self.sticker_popover)
        self.sticker_btn.set_tooltip_text(i18n.tr("sticker_gif_tooltip"))
        self.sticker_popover.connect("notify::visible", lambda p, _ps: p.ensure_loaded() if p.get_visible() else None)
        pill_box.append(self.sticker_btn)

        self.format_btn = Gtk.MenuButton(icon_name="format-text-rich-symbolic")
        self.format_btn.add_css_class("flat")
        self.format_btn.add_css_class("circular")
        self.format_btn.set_direction(Gtk.ArrowType.UP)
        self.format_btn.set_tooltip_text(i18n.tr("composer_format_tooltip"))
        self.format_btn.set_popover(self._build_composer_options_popover())
        pill_box.append(self.format_btn)

        self.msg_entry = Gtk.Entry(placeholder_text=i18n.tr("composer_placeholder"))
        self.msg_entry.add_css_class("composer-entry-flat")
        self.msg_entry.set_width_chars(3)
        self.msg_entry.set_hexpand(True)
        self.msg_entry.connect("activate", lambda *_: self._on_send_message())
        self.msg_entry.connect("changed", self._on_composer_typing)
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_composer_key_pressed)
        self.msg_entry.add_controller(key_ctrl)
        pill_box.append(self.msg_entry)

        self.silent_btn = Gtk.ToggleButton(icon_name="notifications-disabled-symbolic")
        self.silent_btn.add_css_class("flat")
        self.silent_btn.add_css_class("circular")
        self.silent_btn.set_tooltip_text(i18n.tr("composer_silent_tooltip"))
        self.silent_btn.set_visible(False)
        self.silent_btn.connect("toggled", self._on_silent_btn_toggled)
        pill_box.append(self.silent_btn)

        self.composer_box.append(pill_box)

        self.send_msg_btn = Gtk.Button.new_from_icon_name("mail-send-symbolic")
        self.send_msg_btn.add_css_class("suggested-action")
        self.send_msg_btn.add_css_class("circular")
        self.send_msg_btn.set_focus_on_click(False)
        self.send_msg_btn.set_tooltip_text(i18n.tr("send_tooltip"))
        self.send_msg_btn.connect("clicked", lambda *_: self._on_send_message())
        self.composer_box.append(self.send_msg_btn)

        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.set_gtypes([Gdk.FileList, Gio.File])
        drop_target.connect("drop", self._on_chat_files_dropped)
        chat_toolbar.add_controller(drop_target)

        self.composer_stack.add_named(self.composer_box, "composer")

        readonly_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        readonly_wrap.add_css_class("composer-replacement")
        readonly_lbl = Gtk.Label(label=i18n.tr("read_only_channel"))
        readonly_lbl.add_css_class("dim-label")
        readonly_lbl.set_hexpand(True)
        readonly_lbl.set_halign(Gtk.Align.CENTER)
        readonly_lbl.set_wrap(True)
        readonly_wrap.append(readonly_lbl)
        self.composer_stack.add_named(readonly_wrap, "no-permission")

        composer_container.append(self.composer_stack)
        chat_toolbar.add_bottom_bar(composer_container)

        self.content_stack.add_named(chat_toolbar, "chat")
        self.content_stack.set_visible_child_name("empty")
        return Adw.NavigationPage.new(self.content_stack, i18n.tr("messages_page_title"))

    # ------------------------------------------------------------------
    # Lifecycle, Preferences & Dialog Launchers
    # ------------------------------------------------------------------

    def _on_close_request(self, *_args: Any) -> bool:
        self.notifications.withdraw_all()
        self.stop_background_tasks()
        return False

    def _on_window_active_changed(self, *_args: Any) -> None:
        if not self.is_active():
            return
        guid = self.active_chat_guid
        if guid:
            self.notifications.withdraw_for_chat(guid)
            if self.auto_mark_read and int((self.chats.get(guid) or {}).get("count_unseen") or 0) > 0:
                self._mark_active_chat_read()

    def _on_login_success(self, session_data: dict[str, Any], _phone: str) -> None:
        self.session_store.save(session_data)
        self._enter_messenger()
        self.show_toast(i18n.tr("login_success_toast"))

    def _enter_messenger(self) -> None:
        self.root_stack.set_visible_child_name("messenger")
        self.sidebar_stack.set_visible_child_name("loading")
        self.socket_client.start()
        self._start_poll_timer()
        self._refresh_all()

    def _start_poll_timer(self) -> None:
        self._stop_poll_timer()
        self._poll_timer_id = GLib.timeout_add_seconds(45, self._on_poll_timer)

    def _stop_poll_timer(self) -> None:
        if self._poll_timer_id is not None:
            GLib.source_remove(self._poll_timer_id)
            self._poll_timer_id = None

    def _on_poll_timer(self) -> bool:
        if not self.client.is_authenticated:
            self._poll_timer_id = None
            return False
        self._poll_updates()
        return True

    def _confirm_logout(self) -> None:
        dlg = Adw.AlertDialog(
            heading=i18n.tr("logout_heading"),
            body=i18n.tr("logout_body"),
        )
        dlg.add_response("cancel", i18n.tr("cancel_btn"))
        dlg.add_response("logout", i18n.tr("logout_btn"))
        dlg.set_response_appearance("logout", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", self._on_logout_dialog_response)
        dlg.present(self)

    def _on_logout_dialog_response(self, _dlg: Adw.AlertDialog, response: str) -> None:
        if response != "logout":
            return
        self._stop_poll_timer()
        self.socket_client.stop()

        def worker() -> None:
            self.client.logout()
            GLib.idle_add(self._finish_logout)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_logout(self) -> None:
        self.notifications.withdraw_all(clear_watermarks=True)
        self.session_store.clear()
        self.chats.clear()
        self.convs.clear()
        self.abs_map.clear()
        self.folders.clear()
        self.drafts.clear()
        self.draft_store.save({})
        self._rows_by_guid.clear()
        self._ordered_row_guids.clear()
        self._msg_render_limit_by_guid.clear()
        self._message_widgets_by_id.clear()
        self._unread_marker_count_by_guid.clear()
        self._set_selection_mode(False)
        self.active_chat_guid = None
        while child := self.chat_listbox.get_first_child():
            self.chat_listbox.remove(child)
        self.content_stack.set_visible_child_name("empty")
        self.root_stack.set_visible_child_name("login")
        self.show_toast(i18n.tr("logged_out_toast"))

    def _set_auto_seen(self, enabled: bool) -> None:
        self.auto_mark_read = bool(enabled)
        self.settings["auto_mark_read"] = self.auto_mark_read
        self.settings_store.save(self.settings)
        act = self.lookup_action("auto-seen")
        if isinstance(act, Gio.SimpleAction):
            act.set_state(GLib.Variant.new_boolean(self.auto_mark_read))

    def _set_notifications_enabled(self, enabled: bool) -> None:
        self.notifications_enabled = bool(enabled)
        self.settings["notifications_enabled"] = self.notifications_enabled
        self.settings_store.save(self.settings)
        act = self.lookup_action("notifications-enabled")
        if isinstance(act, Gio.SimpleAction):
            act.set_state(GLib.Variant.new_boolean(self.notifications_enabled))
        if not self.notifications_enabled:
            self.notifications.withdraw_all()

    def _set_notification_preview(self, enabled: bool) -> None:
        self.notification_preview = bool(enabled)
        self.settings["notification_preview"] = self.notification_preview
        self.settings_store.save(self.settings)
        act = self.lookup_action("notification-preview")
        if isinstance(act, Gio.SimpleAction):
            act.set_state(GLib.Variant.new_boolean(self.notification_preview))

    def _set_color_scheme(self, mode: str) -> None:
        valid = mode if mode in ("default", "light", "dark") else "default"
        self.settings["color_scheme"] = valid
        self.settings_store.save(self.settings)
        act = self.lookup_action("color-scheme")
        if isinstance(act, Gio.SimpleAction):
            act.set_state(GLib.Variant.new_string(valid))
        mgr = Adw.StyleManager.get_default()
        if valid == "light":
            mgr.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        elif valid == "dark":
            mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        else:
            mgr.set_color_scheme(Adw.ColorScheme.DEFAULT)

    def _set_language_pref(self, pref: str) -> None:
        valid = pref if pref in ("auto", "en", "fa") else "auto"
        act = self.lookup_action("language")
        if isinstance(act, Gio.SimpleAction):
            act.set_state(GLib.Variant.new_string(valid))
        if self._on_language_change is not None:
            self._on_language_change(valid)
        else:
            self.settings["language"] = valid
            self.settings_store.save(self.settings)
            lang = i18n.resolve_language(valid)
            i18n.set_language(lang)
            Gtk.Widget.set_default_direction(
                Gtk.TextDirection.RTL if lang == "fa" else Gtk.TextDirection.LTR
            )

    def _on_toggle_auto_seen(self, _action: Gio.SimpleAction, value: GLib.Variant) -> None:
        self._set_auto_seen(value.get_boolean())

    def _on_toggle_notifications(self, _action: Gio.SimpleAction, value: GLib.Variant) -> None:
        self._set_notifications_enabled(value.get_boolean())

    def _on_toggle_notification_preview(self, _action: Gio.SimpleAction, value: GLib.Variant) -> None:
        self._set_notification_preview(value.get_boolean())

    def _toggle_sidebar_search(self) -> None:
        enabled = not self.sidebar_search_bar.get_search_mode()
        self.sidebar_search_bar.set_search_mode(enabled)
        if enabled:
            self.search_entry.grab_focus()
        else:
            self.search_entry.set_text("")

    def _reconnect_now(self) -> None:
        self.offline_banner.set_revealed(False)
        self.socket_client.stop()
        if self.client.is_authenticated:
            self.socket_client.start()
            self._refresh_all()

    def _show_preferences_dialog(self) -> None:
        dlg = Adw.PreferencesDialog()
        dlg.set_title(i18n.tr("prefs_title"))

        page = Adw.PreferencesPage()

        notif_group = Adw.PreferencesGroup(title=i18n.tr("prefs_notifications_group"))

        sw_notif = Adw.SwitchRow(
            title=i18n.tr("prefs_notifications_enabled"),
            subtitle=i18n.tr("prefs_notifications_enabled_sub"),
        )
        sw_notif.set_active(self.notifications_enabled)
        notif_group.add(sw_notif)

        sw_preview = Adw.SwitchRow(title=i18n.tr("prefs_notification_preview"))
        sw_preview.set_active(self.notification_preview)
        sw_preview.set_sensitive(self.notifications_enabled)
        sw_notif.connect(
            "notify::active",
            lambda r, _p: (
                self._set_notifications_enabled(r.get_active()),
                sw_preview.set_sensitive(r.get_active()),
            ),
        )
        sw_preview.connect(
            "notify::active",
            lambda r, _p: self._set_notification_preview(r.get_active()),
        )
        notif_group.add(sw_preview)
        page.add(notif_group)

        beh_group = Adw.PreferencesGroup(title=i18n.tr("prefs_behavior_group"))
        sw_seen = Adw.SwitchRow(title=i18n.tr("menu_auto_seen"))
        sw_seen.set_active(self.auto_mark_read)
        sw_seen.connect(
            "notify::active",
            lambda r, _p: self._set_auto_seen(r.get_active()),
        )
        beh_group.add(sw_seen)
        page.add(beh_group)

        app_group = Adw.PreferencesGroup(
            title=GLib.markup_escape_text(i18n.tr("prefs_appearance_group"), -1)
        )
        scheme_keys = ["default", "light", "dark"]
        scheme_row = Adw.ComboRow(
            title=i18n.tr("menu_theme"),
            model=Gtk.StringList.new(
                [
                    i18n.tr("menu_theme_system"),
                    i18n.tr("menu_theme_light"),
                    i18n.tr("menu_theme_dark"),
                ]
            ),
        )
        cur_scheme = str(self.settings.get("color_scheme") or "default")
        scheme_row.set_selected(scheme_keys.index(cur_scheme) if cur_scheme in scheme_keys else 0)
        scheme_row.connect(
            "notify::selected",
            lambda r, _p: self._set_color_scheme(scheme_keys[r.get_selected()])
            if 0 <= r.get_selected() < len(scheme_keys)
            else None,
        )
        app_group.add(scheme_row)

        lang_keys = ["auto", "en", "fa"]
        lang_row = Adw.ComboRow(
            title=i18n.tr("menu_language"),
            model=Gtk.StringList.new(
                [
                    i18n.tr("menu_lang_auto"),
                    i18n.tr("menu_lang_en"),
                    i18n.tr("menu_lang_fa"),
                ]
            ),
        )
        cur_lang = str(self.settings.get("language") or "auto")
        lang_row.set_selected(lang_keys.index(cur_lang) if cur_lang in lang_keys else 0)
        lang_row.connect(
            "notify::selected",
            lambda r, _p: (
                dlg.close(),
                GLib.idle_add(lambda pref=lang_keys[r.get_selected()]: (self._set_language_pref(pref), False)[1]),
            )
            if 0 <= r.get_selected() < len(lang_keys)
            and lang_keys[r.get_selected()] != str(self.settings.get("language") or "auto")
            else None,
        )
        app_group.add(lang_row)
        page.add(app_group)

        dlg.add(page)
        dlg.present(self)

    def _on_change_color_scheme(self, _action: Gio.SimpleAction, value: GLib.Variant) -> None:
        self._set_color_scheme(value.get_string())

    def _on_change_language(self, _action: Gio.SimpleAction, value: GLib.Variant) -> None:
        self._set_language_pref(value.get_string())

    def show_toast(self, message: str) -> None:
        self.toast_overlay.add_toast(plain_toast(str(message)))

    def _open_saved_messages(self) -> None:
        my_guid = self.client.my_user_guid
        if not my_guid:
            return
        if my_guid not in self.chats:
            self.chats[my_guid] = {
                "object_guid": my_guid,
                "abs_object": dict(self.client.user or {"user_guid": my_guid, "type": "User"}),
            }
            if isinstance(self.client.user, dict):
                self.abs_map[my_guid] = dict(self.client.user)
            self._rebuild_chat_list()
        self._open_chat(my_guid)

    def _show_contacts_dialog(self) -> None:
        def on_open_obj(obj: dict[str, Any]) -> None:
            g = extract_guid(obj)
            if not g:
                return
            self.abs_map[g] = obj
            self.chats.setdefault(g, {"object_guid": g, "abs_object": obj})
            self._rebuild_chat_list()
            self._open_chat(g)

        dlg = ContactsDialog(
            client=self.client,
            media_cache=self.media_cache,
            texture_cache=self._texture_cache,
            on_open_chat=on_open_obj,
        )
        dlg.present(self)

    def _show_folders_dialog(self) -> None:
        def on_changed(new_folders: list[dict[str, Any]]) -> None:
            self.folders = new_folders
            self._sync_folder_toggles()
            self._rebuild_chat_list()

        dlg = FoldersDialog(
            client=self.client,
            folders=self.folders,
            on_folders_changed=on_changed,
        )
        dlg.present(self)

    def _on_own_profile_updated(self) -> None:
        my_guid = self.client.my_user_guid
        if my_guid and isinstance(self.client.user, dict):
            self.abs_map[my_guid] = dict(self.client.user)
            if my_guid in self.chats:
                self.chats[my_guid]["abs_object"] = dict(self.client.user)
        self._rebuild_chat_list()
        self._update_active_header()

    def _show_profile_dialog(self) -> None:
        dlg = OwnProfileDialog(
            client=self.client,
            session_store=self.session_store,
            media_cache=self.media_cache,
            texture_cache=self._texture_cache,
            on_profile_updated=self._on_own_profile_updated,
        )
        dlg.present(self)

    def _present_chat_profile(self, guid: str, *, allow_send_message: bool) -> None:
        dlg = ChatProfileDialog(
            guid=guid,
            chat=self.chats.get(guid),
            abs_map=self.abs_map,
            client=self.client,
            media_cache=self.media_cache,
            texture_cache=self._texture_cache,
            on_download_media=self._on_download_media,
            on_open_external=self._on_open_external_media,
            on_chat_action=self._on_chat_context_action,
            on_open_chat=lambda target: (
                self.chats.setdefault(
                    target,
                    {"object_guid": target, "abs_object": self.abs_map.get(target, {"object_guid": target})},
                ),
                self._rebuild_chat_list(),
                self._open_chat(target),
            ),
            allow_send_message=allow_send_message,
        )
        dlg.present(self)

    def _open_user_profile(self, user_guid: str) -> None:
        if not user_guid:
            return
        if user_guid == self.client.my_user_guid:
            self._show_profile_dialog()
            return
        self._present_chat_profile(user_guid, allow_send_message=True)

    def _show_chat_info_dialog(self) -> None:
        guid = self.active_chat_guid
        if guid:
            self._present_chat_profile(guid, allow_send_message=False)

    def _handle_api_error(self, exc: ShadApiError) -> None:
        if exc.is_invalid_session:
            self.show_toast(i18n.tr("session_expired_toast"))
            self._finish_logout()
        elif exc.is_access_denied:
            self.show_toast(i18n.tr("access_denied_toast"))
            self.composer_stack.set_visible_child_name("no-permission")
        else:
            self.show_toast(i18n.tr("server_error_toast", err=exc))
