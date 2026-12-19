# Peyk — Agent Guide

This document helps AI agents (and humans) understand the architecture, conventions,
and extension points of the Peyk project so they can modify and extend
it confidently and consistently.

## 1. Project Overview

Unofficial desktop messenger client for [Shad messenger](https://my.shad.ir) written in
**Python 3.11+**, **GTK4** and **Libadwaita**. It talks to the official Shad servers over
HTTPS (JSON RPC) and WebSocket, implements the v6 encryption/signature protocol, and
provides a fully localized (Persian/English, RTL/LTR) GTK4 interface.

- Entry point (unpacked): `python3 -m src`
- Entry point (installed): `peyk` (generated from `src/peyk.in`)
- App ID: `io.github.notrupin.Peyk`
- Version: `0.1.0` — keep `src/__init__.py::__version__` and `meson.build::version` in sync
- Build/test tooling: Meson + Ninja, pytest

## 2. Repository Layout

| Path | Purpose |
|---|---|
| `meson.build` | Top-level build definition; wires `data/`, `src/`, `po/`; defines pytest target |
| `src/meson.build` | Generates the `peyk` launcher, installs Python sources |
| `src/` | Runtime Python package (`peyk`) |
| `src/*.py` | Core: network, crypto, storage, models, i18n, media, notifications |
| `src/ui/` | GTK4 + Libadwaita UI components (mixins + widgets + dialogs) |
| `data/` | Desktop entry, AppStream metainfo, D-Bus service, CSS, GResource XML, icons |
| `po/` | gettext translations for desktop/metainfo metadata (Persian `fa`) |
| `tests/` | pytest suite (no GUI deps needed; headless-able via GTK Broadway) |

## 3. Core Modules (src/)

### 3.1 `client.py` — ShadClient (HTTP RPC + file transfer)
- `ShadClient` is the main API façade (~90 RPC methods, all thread-safe via `RLock`).
- `call(method, model, ...)` performs the encrypt → POST → decrypt → unwrap pipeline and
  transparently retries on HTTP errors, refreshes DCs, and re-registers on `NOT_REGISTERED`.
- Authentication flow: `send_code(phone)` → `sign_in(...)` (RSA-1024) → `register_device()`.
  After a successful `sign_in`, `self.auth` holds the decrypted 32-char session auth string.
- `export_session()` / `load_session(data)` serialize/restore credentials for `session.json`.
- File upload uses 128 KiB chunked `_upload_stream` with per-chunk retries; download uses
  chunked `download_file(file_inline, progress_cb)` with DC failover.
- Key constants: `GET_DC_URL`, `DEFAULT_API_URL`, `DEFAULT_SOCKET_URL`, `DEFAULT_CLIENT_INFO`.
- Errors: raise `ShadApiError(status, status_det, message, raw)`. Inspect:
  `.error_code` (falls back to `status_det`), `.is_invalid_session`, `.is_access_denied`.

### 3.2 `socket_client.py` — ShadSocketClient (WebSocket push)
- Background daemon thread (`shad-ws`) that connects to `socket_urls()`, sends `handShake`,
  and receives encrypted push frames.
- Ping every 25 s (`SOCKET_PING_DELAY`); reconnect with 5 s retry; auto-failover across DCs;
  after enough consecutive failures it calls `on_refresh_dcs` (via `getDCs`).
- Push frames: `{type: "messenger", data_enc: ...}` are decrypted with `crypto.decrypt_aes_cbc`.
- Callbacks: `on_push(payload)`, `on_status(connected, detail)`, `on_refresh_dcs()`.
- `notify_urls_updated()` lets callers wake reconnects after DC refresh.

### 3.3 `crypto.py` — Shad v6 crypto
- `create_secret_passphrase(auth)`: 32-byte AES-256 key from a 32-char auth by permutation
  and character shifting — matches `yd.createSecretPassphrase` in Shad's bundle.
- `encrypt_aes_cbc(...)` / `decrypt_aes_cbc(...)`: JSON → AES-256-CBC (zero IV, PKCS7) → Base64.
- `transform_auth(value)`: self-inverse substitution on the auth / base64 public key.
- `generate_rsa_keypair(1024)`: returns `(public_pem, private_pem)`; the private key is used
  for `rsa_decrypt_oaep` (SHA-1 OAEP) of the server auth and `rsa_sign_sha256` (PKCS1v15)
  of every v6 envelope `data_enc`.
- Do **not** weaken or change these algorithms without updating the online protocol docs.

### 3.4 `storage.py` — session + cache + settings + drafts
- `SessionStore`: persists `session.json` with 0600 permissions (config dir `~/.config/peyk`).
- `MediaCache`: LRU disk cache for avatars/media in `~/.cache/peyk/files`, default 250 MiB.
  `put(..., ext="avatar")` skips pruning for small avatars; `_prune_unlocked` keeps avatars.
- `DraftStore`: per-chat unsent drafts in `drafts.json`.
- `SettingsStore`: UI prefs (`language`, `color_scheme`, `auto_mark_read`, notification prefs).
  Add new prefs by extending `DEFAULT_SETTINGS` **and** the `load()` normalization whitelist.
- All classes are thread-aware; use `with self._lock:` when touching shared state.

### 3.5 `models.py` — domain helpers (pure functions)
- `normalize_iran_phone`, `extract_guid`, `infer_object_type`, `get_object_display_name`,
  `format_file_size`, `format_duration`, `extract_message_preview`, `chat_sort_key`,
  `folder_matches_chat`, `format_last_online`, event text formatting.
- These functions power the UI everywhere; keep them side-effect-free and testable.

### 3.6 `i18n.py` — localization (English + Persian)
- **Custom dictionary-based** i18n (NOT standard gettext inside Python): `STRINGS[lang][key]`.
- Language codes: `en` (default), `fa`. Preference: `auto` / `en` / `fa` → resolved at runtime.
- Global `_current_lang` set by `set_language()`; `tr(key, lang=None, **fmt)` formats placeholders
  like `{name}`, `{n}`, `{err}`. RTL detection via `is_rtl()`.
- **Rule: every user-visible string must go through `tr`. Never hardcode English/Persian text.**
- When adding a key: add it to **both** `STRINGS["en"]` and `STRINGS["fa"]` with matching
  placeholder names, otherwise the linter/test fails (`tests/test_i18n.py`).

### 3.7 `jalali.py` — calendars & timestamps
- `gregorian_to_jalali`, `parse_timestamp` (handles epoch seconds/ms), `format_message_time`,
  `format_date_separator`, `format_chat_time`, `date_key`, `normalize_digits`, `to_persian_digits`.

### 3.8 `formatting.py` — rich text
- `markdown_to_shad_metadata(text)` converts Markdown-like syntax (`**bold**`, `__italic__`,
  `` `mono` ``, ``` pre ```, `@guid(display)`) into Shad `meta_data_parts` with UTF-16 indices.
- `render_rich_text_markup(text, metadata)` renders message text + metadata into balanced Pango
  XML (bold/italic/code/links/mentions/hashtags). Sweep-line segmentation guarantees valid markup.

### 3.9 `media_meta.py` — local media inspection
- `classify_media_kind`, `extract_image_meta`, `make_jpeg_thumb_bytes`, `extract_audio_meta`,
  `extract_video_meta`, `extract_gif_duration_ms`, `_probe_*` helpers (GStreamer `GstPbutils`
  first, then `ffprobe`/`ffmpeg`). Returns `(width, height, duration_ms, thumb_b64, artist, ...)`.

### 3.10 `notifications.py` — desktop notifications
- `NotificationManager` wraps `Gio.Notification` with per-chat squashing (300 ms), watermark
  de-duplication (`_notified_mid_watermark`), muting, and fallback to the raw D-Bus
  `org.freedesktop.Notifications` API when no `.desktop` entry is registered (e.g. running
  from a source tree). `format_notification_body` builds localized bodies from message shapes.

### 3.11 `resources.py` — GResource + source fallbacks
- Loads `style.css`, the SVG logo, and icons either from the compiled GResource
  (`/io/github/notrupin/Peyk/...`) or from `data/` for unpacked runs.
- `source_data_path(...)` resolves repo paths when not installed.

### 3.12 `app.py` — application/window lifecycle
- `ShadApplication(Adw.Application)` owns the main window, settings store, session store,
  media cache, CSS, actions, and live language switching.
- Window-level actions live in `MainWindow`; app-level actions (`open-chat`, `mark-chat-read`,
  `quit`) live here for desktop notifications and shortcuts.

## 4. UI Layer (src/ui/)

### 4.1 MRO / composition
`MainWindow` (in `main_window.py`) mixes in several mixin classes; GTK instantiates all of them
in order:
```
MainWindow(ChatSyncMixin, ChatTimelineMixin, MessageActionsMixin,
           ComposerMediaMixin, Adw.ApplicationWindow)
```
- `chat_sync.py` — chat list refresh, updates from WS, avatars, offline banner, polls.
- `chat_timeline.py` — message list rendering, dividers, scroll-to-bottom, date separators.
- `message_actions.py` — long-press/menu actions (reply, forward, edit, delete, pin, reactions,
  search, seen-by, links), selection mode helpers.
- `composer_media.py` — composer entry, emoji/sticker/GIF buttons, attachments, drag & drop,
  clipboard paste, device media picker.
- `message_row.py` — `MessageBubble` renders a single message (text, media, polls, stickers,
  live cards, reactions, inline keypads); `linkify_markup` and `DEFAULT_REACTIONS`.
- `chat_row.py` — sidebar row widget.
- `media_viewer.py` — media full-view, GIF/video playback, `AudioPlaybackController`,
  `MiniAudioBar` (persistent audio player), lightbox.
- `feature_dialogs.py` — folders, contacts/global search, sticker/GIF popover.
- `poll_dialogs.py` — poll/quiz creation dialog.
- `profile_dialog.py` — own profile info/privacy/sessions/blocked users editor.
- `chat_profile_dialog.py` — chat details, shared media/files/voice/music tabs.
- `login_view.py` — phone/2FA/OTP login, resend countdown.
- `helpers.py` — shared small utilities (toasts, copy rows, avatar loading, URI launcher).
- `chat_timeline.py` `_render_messages` builds `MessageBubble` instances with all callbacks.

**Conventions:**
- UI files use `gi.require_version("Gtk","4.0")` / `("Adw","1")` at module top.
- Widgets are built in Python (no `.ui` XML files).
- All text labels call `i18n.tr(...)`; rebuild logic for `switch_language` snapshots/restores
  state via `export_ui_state()`.
- `show_toast(...)` uses `plain_toast` (markup disabled).

## 5. Data Models & State

- `MainWindow` holds in-memory state: `chats` (guid → chat dict), `abs_map` (guid → object),
  `convs` (guid → list of messages), `folders`, `available_reactions`, `drafts`.
- Stable identifier: **object GUID** (`object_guid`/`member_guid`/`user_guid`...) — resolve with
  `models.extract_guid` / `infer_object_type`.
- Message objects include: `message_id`, `text`, `metadata.meta_data_parts`, `file_inline`,
  `sticker`, `poll`, `live_data`, `location`, `contact_message`, `event_data`, `time`,
  `author_object_guid`, `forwarded_from`, `reply_to`, `is_mute`, `seen`, `edited`.
- Persistence split:
  - `session.json` (0600) — credentials + user + DCs + device_hash
  - `settings.json` — UI preferences
  - `drafts.json` — per-chat drafts (only persisted keys in `DraftStore.load` whitelist)

## 6. Networking & Protocol Notes

- All RPC envelopes use AES-256-CBC with `create_secret_passphrase(auth)`; authenticated calls
  also set `api_version: "6"`, `auth: transform_auth(auth)`, `sign: rsa_sign_sha256(...)`.
- `getDCs` provides `default_api_urls`, `default_sockets`, `storages` (dc_id → storage URL).
- Downloads POST to a storage URL with `access-hash-rec`/`auth`/`file-id`/`start-index`/`last-index`
  headers and parse `total_length` from the response.
- **Backoff/failover**: `ShadClient.call` retries across API URLs then refreshes DCs;
  `ShadSocketClient` rotates URLs and calls `on_refresh_dcs` after repeated failures.

## 7. Build, Install, Run

```bash
meson setup builddir
meson compile -C builddir
sudo meson install -C builddir
peyk                      # installed launcher
python3 -m src --check-imports   # quick import sanity
pytest                       # run tests (headless-friendly)
meson test -C builddir -v    # full validation (desktop + appstream + pytest)
```

- `src/meson.build` installs the real source files into `pkgdatadir/peyk` and generates
  `peyk` with `@PYTHON@`, `@VERSION@`, `@localedir@`, `@pkgdatadir@` substitutions.
- GResource (`peyk.gresource`) bundles metainfo.xml, `style.css`, and `peyk-logo.svg`;
  no `xml-stripblanks` preprocess (avoids xmllint dependency).
- Translations: `po/fa.po` covers desktop/metainfo metadata only via `i18n.gettext('peyk')`;
  Python UI strings use the in-code `i18n.py` dictionary (keep both in sync).

## 8. Testing

- `tests/` via pytest; `pytest.ini` sets `testpaths=tests`, `pythonpath=.`.
- Existing suites: client, crypto, i18n (key parity), jalali, notifications, packaging, UI.
- Headless UI tests use GTK Broadway:
  `gtk4-broadwayd :5 & GDK_BACKEND=broadway BROADWAY_DISPLAY=:5 G_ENABLE_DIAGNOSTIC=1 pytest`
- When you change behavior, add/adjust tests here. Keep i18n parity test green.

## 9. Extension Playbook (how agents should add features)

1. **Message/chat feature (e.g. new card type):**
   - Add RPC method on `ShadClient` (files use camelCase Shad method names).
   - Handle payload in `chat_sync.py` `_apply_message_updates` / `_apply_chat_updates`.
   - Render in `message_row.py` `MessageBubble._build_*card*` or `extract_message_preview`
     in `models.py`; add notification body in `notifications.py` if relevant.
   - Add i18n keys to `i18n.py` (both languages) and reuse existing `tr` placeholders.

2. **New UI dialog:**
   - Create `src/ui/*_dialog.py`, subclass `Adw.Window`/`Adw.Dialog`; import and launch from
     `main_window.py`; add any needed actions to `_setup_actions()` or a menu.

3. **New setting:**
   - Extend `SettingsStore.DEFAULT_SETTINGS` + `load()` normalization; read in `MainWindow.__init__`;
     add switch/combo row in `_show_preferences_dialog()`.
   - If it affects notifications/language/theme, mirror state via the app/window action handlers.

4. **New API transport flow:**
   - Always go through `ShadClient.call(...)` for encryption/signing/failover; never build
     raw envelopes elsewhere. Use `not_authorized=True` + `api_version="6"` for pre-auth calls.

5. **Style/tokens:**
   - UI CSS lives in `data/gtk/style.css` (loaded via GResource). Use Libadwaita CSS custom
     props (`var(--accent-color)`, `color-mix(...)`) — no hardcoded colors where possible.
   - Add classes used by widgets (e.g. `.bubble-incoming`) there.

## 10. Gotchas

- **Never** commit `session.json` / `settings.json` / secret material (see `.gitignore`).
- Do **not** use standard `gettext` `_()` inside `src/` Python — the in-app strings use `i18n.tr`.
- `Adw.Breakpoint` required for adaptive/collapsed layout on narrow windows; keep widths in mind
  when adding sidebar/header widgets.
- Backend ASCII/phone formats: `normalize_iran_phone` returns digits only with country code
  (e.g. `989121234567`), keep it that way when validating forms.
- Network calls must never block the GTK main loop: use `threading` + `GLib.idle_add` for UI
  updates, or the existing `ThreadPoolExecutor` for avatar downloads.
- The app intentionally targets Shad messenger-only; avoid pulling in unrelated website routes.

## 11. Quick Reference — Key Symbols

| Symbol | Location |
|---|---|
| `ShadClient.call`, `send_text_message`, `download_file`, `upload_avatar_from_file` | `src/client.py` |
| `ShadSocketClient` | `src/socket_client.py` |
| `encrypt_aes_cbc` / `decrypt_aes_cbc` / `transform_auth` | `src/crypto.py` |
| `SessionStore` / `MediaCache` / `DraftStore` / `SettingsStore` | `src/storage.py` |
| `i18n.tr`, `i18n.STRINGS`, `set_language` | `src/i18n.py` |
| `formatting.markdown_to_shad_metadata`, `render_rich_text_markup` | `src/formatting.py` |
| `models.extract_guid`, `extract_message_preview`, `chat_sort_key` | `src/models.py` |
| `jalali.gregorian_to_jalali`, `format_chat_time` | `src/jalali.py` |
| `notifications.NotificationManager` | `src/notifications.py` |
| `resources.load_css_into_provider`, `source_data_path` | `src/resources.py` |
| `app.ShadApplication` | `src/app.py` |
| `ui.main_window.MainWindow`, mixins | `src/ui/` |
| `ui.message_row.MessageBubble`, `DEFAULT_REACTIONS` | `src/ui/message_row.py` |
| `ui.media_viewer.AudioPlaybackController`, `MiniAudioBar` | `src/ui/media_viewer.py` |
| pytest suite | `tests/` |
