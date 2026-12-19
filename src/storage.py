"""Local session persistence and file/avatar disk cache."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any


def get_config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "peyk"


def get_cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "peyk"


class SessionStore:
    """Stores Shad authentication material with user-only permissions (0600)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (get_config_dir() / "session.json")

    def load(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get("auth"):
                return data
        except (OSError, ValueError):
            return None
        return None

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        tmp_path = self.path.with_suffix(".tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def clear(self) -> None:
        try:
            if self.path.exists():
                self.path.unlink()
        except OSError:
            pass


class MediaCache:
    """Disk cache for downloaded avatars and media attachments with bounded LRU size."""

    DEFAULT_MAX_BYTES = 250 * 1024 * 1024  # 250 MiB

    def __init__(self, root: Path | None = None, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.root = root or (get_cache_dir() / "files")
        self.max_bytes = max(1024 * 1024, int(max_bytes))
        self._lock = threading.Lock()

    @staticmethod
    def _safe_key(file_id: str | int, suffix: str = "") -> str:
        safe_id = re.sub(r"[^a-zA-Z0-9._-]", "_", str(file_id))
        safe_suffix = re.sub(r"[^a-zA-Z0-9._-]", "", suffix)
        return f"{safe_id}{safe_suffix}"

    def path_for(self, file_id: str | int, ext: str = "") -> Path:
        clean_ext = ext.split("/")[-1].strip() if ext else ""
        suffix = f".{clean_ext.lstrip('.')}" if clean_ext else ""
        return self.root / self._safe_key(file_id, suffix)

    def get(self, file_id: str | int, ext: str = "") -> bytes | None:
        p = self.path_for(file_id, ext)
        with self._lock:
            if p.is_file():
                try:
                    os.utime(p, None)
                    return p.read_bytes()
                except OSError:
                    return None
            return None

    def put(self, file_id: str | int, data: bytes, ext: str = "") -> Path:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            p = self.path_for(file_id, ext)
            tmp = p.with_suffix(p.suffix + ".part")
            tmp.write_bytes(data)
            os.replace(tmp, p)
            if ext != "avatar":
                self._prune_unlocked()
            return p

    def prune(self, max_bytes: int | None = None) -> int:
        """Evict oldest cached files when total disk cache exceeds `max_bytes`."""
        with self._lock:
            return self._prune_unlocked(max_bytes)

    def _prune_unlocked(self, max_bytes: int | None = None) -> int:
        """Evict oldest cached files when total disk cache exceeds `max_bytes`. Must be called with _lock held."""
        limit = self.max_bytes if max_bytes is None else max(0, int(max_bytes))
        if not self.root.is_dir():
            return 0
        entries: list[tuple[float, int, Path]] = []
        total = 0
        try:
            for item in self.root.iterdir():
                if not item.is_file() or item.name.endswith(".part"):
                    continue
                try:
                    st = item.stat()
                except OSError:
                    continue
                entries.append((st.st_mtime, st.st_size, item))
                total += st.st_size
        except OSError:
            return 0

        if total <= limit:
            return 0

        # Prefer keeping small avatars over huge media blobs when evicting oldest entries
        entries.sort(key=lambda e: (1 if e[2].suffix == ".avatar" else 0, e[0]))
        removed = 0
        for _mtime, fsize, item in entries:
            if total <= limit:
                break
            try:
                item.unlink()
                total -= fsize
                removed += 1
            except OSError:
                continue
        return removed


class DraftStore:
    """Persists per-chat unsent message drafts across restarts (web.shad.ir parity)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (get_config_dir() / "drafts.json")

    def load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                out: dict[str, dict[str, Any]] = {}
                for k, v in raw.items():
                    if isinstance(k, str) and isinstance(v, dict) and (v.get("text") or v.get("reply_to")):
                        out[k] = dict(v)
                return out
        except (OSError, ValueError):
            pass
        return {}

    def save(self, drafts: dict[str, dict[str, Any]]) -> None:
        clean = {
            k: v
            for k, v in drafts.items()
            if isinstance(v, dict) and (str(v.get("text") or "").strip() or v.get("reply_to"))
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(".tmp")
            with tmp_path.open("w", encoding="utf-8") as fh:
                json.dump(clean, fh, ensure_ascii=False)
            os.replace(tmp_path, self.path)
        except OSError:
            pass


class SettingsStore:
    """Persists UI preferences such as language, color scheme, auto-seen, and notifications."""

    DEFAULT_SETTINGS: dict[str, Any] = {
        "language": "auto",  # "auto" | "en" | "fa"
        "color_scheme": "default",  # "default" | "light" | "dark"
        "auto_mark_read": False,
        "notifications_enabled": True,
        "notification_preview": True,
    }

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (get_config_dir() / "settings.json")

    def load(self) -> dict[str, Any]:
        settings = dict(self.DEFAULT_SETTINGS)
        if not self.path.exists():
            return settings
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                for key in self.DEFAULT_SETTINGS:
                    if key in raw:
                        settings[key] = raw[key]
        except (OSError, ValueError):
            pass
        if settings.get("language") not in ("auto", "en", "fa"):
            settings["language"] = "auto"
        if settings.get("color_scheme") not in ("default", "light", "dark"):
            settings["color_scheme"] = "default"
        settings["auto_mark_read"] = bool(settings.get("auto_mark_read", False))
        settings["notifications_enabled"] = bool(settings.get("notifications_enabled", True))
        settings["notification_preview"] = bool(settings.get("notification_preview", True))
        return settings

    def save(self, settings: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(settings, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.path)
