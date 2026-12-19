"""Data helpers for Shad chats, messages, objects, and media descriptors."""

from __future__ import annotations

from typing import Any

from . import i18n
from .jalali import format_chat_time, format_digits, normalize_digits


def normalize_iran_phone(phone_raw: str, country_code: str = "+98") -> str:
    """Normalize phone number to Shad's digit-only format (e.g. `989123456789`)."""
    cc_digits = normalize_digits(country_code).lstrip("+").strip()
    cc_digits = "".join(ch for ch in cc_digits if ch.isdigit()) or "98"

    raw = normalize_digits(phone_raw).strip()
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not digits:
        return ""

    if digits.startswith("00" + cc_digits):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = cc_digits + digits.lstrip("0")
    elif not digits.startswith(cc_digits):
        digits = cc_digits + digits

    if cc_digits == "98":
        local = digits[2:]
        if len(local) != 10 or not local.startswith("9"):
            raise ValueError(i18n.tr("err_invalid_phone_iran"))
    elif len(digits) < 7 or len(digits) > 15:
        raise ValueError(i18n.tr("err_invalid_phone"))

    return digits


def extract_guid(obj: dict[str, Any] | None) -> str:
    """Resolve object GUID across `abs_object`, `member`, or `user` shapes."""
    if not obj:
        return ""
    return str(
        obj.get("object_guid")
        or obj.get("member_guid")
        or obj.get("user_guid")
        or obj.get("group_guid")
        or obj.get("channel_guid")
        or obj.get("bot_guid")
        or obj.get("service_guid")
        or ""
    )


def infer_object_type(guid: str, abs_obj: dict[str, Any] | None = None) -> str:
    """Infer entity type (`User`, `Group`, `Channel`, `Bot`, `Service`)."""
    if abs_obj:
        t = abs_obj.get("type") or abs_obj.get("member_type")
        if t:
            return str(t)
    if guid.startswith("g"):
        return "Group"
    if guid.startswith("c"):
        return "Channel"
    if guid.startswith("b"):
        return "Bot"
    if guid.startswith("s"):
        return "Service"
    return "User"


def get_object_display_name(
    abs_obj: dict[str, Any] | None,
    fallback_guid: str = "",
    my_user_guid: str | None = None,
) -> str:
    """Return a clean human-readable title for a user, group, channel, or bot."""
    guid = extract_guid(abs_obj) or fallback_guid
    if my_user_guid and guid == my_user_guid:
        return i18n.tr("saved_messages")
    if not abs_obj:
        return guid or i18n.tr("unknown")
    if abs_obj.get("is_deleted") and infer_object_type(guid, abs_obj) == "User":
        return i18n.tr("deleted_account")

    title = (abs_obj.get("title") or "").strip()
    if title:
        return title
    first = (abs_obj.get("first_name") or "").strip()
    last = (abs_obj.get("last_name") or "").strip()
    full = " ".join(part for part in (first, last) if part)
    if full:
        return full
    username = (abs_obj.get("username") or "").strip()
    if username:
        return f"@{username}"
    return guid or i18n.tr("unknown")


def get_object_initials(name: str) -> str:
    """Build 1-2 character initials for fallback avatar display."""
    cleaned = (name or "").strip()
    if not cleaned:
        return "?"
    parts = cleaned.split()
    if len(parts) >= 2:
        return f"{parts[0][0]}{parts[1][0]}".upper()
    return cleaned[:2].upper()


def format_file_size(size_bytes: int | float | None) -> str:
    """Format byte size concisely in the active language."""
    if not size_bytes or size_bytes <= 0:
        return ""
    units = i18n.tr("size_units").split(",")
    size = float(size_bytes)
    for idx, unit in enumerate(units):
        if size < 1024.0 or idx == len(units) - 1:
            if idx == 0:
                return f"{format_digits(int(size))} {unit}"
            return f"{format_digits(f'{size:.1f}')} {unit}"
        size /= 1024.0
    return ""


def format_duration(seconds: int | float | None) -> str:
    """Format media duration as MM:SS."""
    if seconds is None:
        return ""
    try:
        total = max(0, int(seconds))
    except (TypeError, ValueError):
        return ""
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return format_digits(f"{hours}:{mins:02d}:{secs:02d}")
    return format_digits(f"{mins:02d}:{secs:02d}")


def file_inline_duration_seconds(fi: dict[str, Any] | None) -> float:
    """Return media duration in seconds from Shad `file_inline.time` (stored in milliseconds)."""
    if not isinstance(fi, dict):
        return 0.0
    raw = fi.get("time")
    if raw is None:
        return 0.0
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 0.0
    return val / 1000.0 if val > 0 else 0.0


def format_event_text(
    event_data: dict[str, Any] | None,
    abs_map: dict[str, dict[str, Any]],
) -> str:
    """Format a service/system `event_data` message in the active language."""
    if not event_data:
        return i18n.tr("system_event")
    ev_type = str(event_data.get("type") or "")
    perf = event_data.get("performer_object") or {}
    perf_guid = extract_guid(perf)
    perf_name = get_object_display_name(abs_map.get(perf_guid) or perf, perf_guid)

    peers = event_data.get("peer_objects") or []
    peer_names: list[str] = []
    for p in peers:
        pg = extract_guid(p)
        peer_names.append(get_object_display_name(abs_map.get(pg) or p, pg))
    sep = "، " if i18n.is_rtl() else ", "
    peers_str = sep.join(peer_names)

    title = (event_data.get("title") or "").strip()
    mapping = {
        "PinnedMessageUpdated": i18n.tr("ev_pinned"),
        "RemovePinnedMessage": i18n.tr("ev_unpinned"),
        "JoinedGroupByLink": i18n.tr("ev_joined_link", perf=perf_name),
        "AddedGroupMembers": (
            i18n.tr("ev_added_members", perf=perf_name, peers=peers_str)
            if peers_str
            else i18n.tr("ev_added_member_one", perf=perf_name)
        ),
        "RemoveGroupMembers": (
            i18n.tr("ev_removed_members", perf=perf_name, peers=peers_str)
            if peers_str
            else i18n.tr("ev_removed_member_one", perf=perf_name)
        ),
        "LeaveGroup": i18n.tr("ev_left", perf=perf_name),
        "CreateGroup": (
            i18n.tr("ev_create_group", title=title)
            if title
            else i18n.tr("ev_create_group_untitled")
        ),
        "CreateChannel": (
            i18n.tr("ev_create_channel", title=title)
            if title
            else i18n.tr("ev_create_channel_untitled")
        ),
        "GroupTitleUpdated": (
            i18n.tr("ev_group_title", title=title)
            if title
            else i18n.tr("ev_group_title_untitled")
        ),
        "ChannelTitleUpdated": (
            i18n.tr("ev_channel_title", title=title)
            if title
            else i18n.tr("ev_channel_title_untitled")
        ),
        "GroupPhotoUpdated": i18n.tr("ev_group_photo"),
        "ChannelPhotoUpdated": i18n.tr("ev_channel_photo"),
        "GroupVoiceChatStarted": i18n.tr("ev_vc_started"),
        "GroupVoiceChatEnded": i18n.tr("ev_vc_ended"),
    }
    if ev_type in mapping:
        return mapping[ev_type]
    if title:
        return f"{ev_type}: {title}"
    return ev_type or i18n.tr("system_event")


def extract_message_preview(
    msg: dict[str, Any] | None,
    abs_map: dict[str, dict[str, Any]],
) -> str:
    """Create a one-line preview string for the sidebar chat list."""
    if not msg:
        return ""
    if msg.get("event_data"):
        return format_event_text(msg.get("event_data"), abs_map)

    text = (msg.get("text") or "").strip().replace("\n", " ")
    fi = msg.get("file_inline")
    if fi:
        ftype = str(fi.get("type") or "File")
        label = {
            "Image": i18n.tr("preview_image"),
            "Gif": i18n.tr("preview_gif"),
            "Video": i18n.tr("preview_video"),
            "Voice": i18n.tr("preview_voice"),
            "Music": i18n.tr("preview_music"),
            "File": i18n.tr("preview_file", name=fi.get("file_name") or i18n.tr("preview_file_default")),
        }.get(ftype, i18n.tr("preview_file", name=fi.get("file_name") or i18n.tr("preview_file_default")))
        return f"{label}: {text}" if text else label
    if msg.get("sticker"):
        emoji = msg["sticker"].get("emoji_character") or ""
        return f"{i18n.tr('preview_sticker')} {emoji}".strip()
    if msg.get("poll"):
        q = msg["poll"].get("question") or ""
        return i18n.tr("preview_poll", q=q).strip()
    if msg.get("live_data"):
        return i18n.tr("preview_live", title=msg["live_data"].get("title") or "").strip()
    if msg.get("location"):
        return i18n.tr("preview_location")
    if msg.get("contact_message"):
        cm = msg["contact_message"]
        name = f"{cm.get('first_name', '')} {cm.get('last_name', '')}".strip()
        base = i18n.tr("preview_contact")
        return f"{base}: {name}" if name else base
    return text or i18n.tr("preview_message")


def chat_sort_key(chat: dict[str, Any]) -> tuple[int, int]:
    """Return sort key placing pinned chats first, then newest message time descending."""
    is_pinned = 1 if chat.get("is_pinned") else 0
    time_val = 0
    for cand in (
        chat.get("time"),
        (chat.get("last_message") or {}).get("time"),
        chat.get("last_message_id"),
    ):
        if cand is not None:
            try:
                time_val = int(float(cand))
                break
            except (TypeError, ValueError):
                continue
    return (is_pinned, time_val)


def _match_folder_chat_type(
    chat_types: list[str] | None,
    chat: dict[str, Any],
    abs_obj: dict[str, Any] | None,
) -> bool:
    if not chat_types:
        return False
    guid = str(chat.get("object_guid") or "")
    obj_type = infer_object_type(guid, abs_obj)
    if ("Groups" in chat_types or "Group" in chat_types) and obj_type == "Group":
        return True
    if ("Channels" in chat_types or "Channel" in chat_types) and obj_type == "Channel":
        return True
    if ("Bots" in chat_types or "Bot" in chat_types) and obj_type == "Bot":
        return True
    if ("Services" in chat_types or "Service" in chat_types) and obj_type == "Service":
        return True
    if obj_type == "User" and (
        "User" in chat_types
        or "Contacts" in chat_types
        or "NonContacts" in chat_types
    ):
        return True
    if "Mute" in chat_types and chat.get("is_mute"):
        return True
    if "Read" in chat_types and int(chat.get("count_unseen") or 0) == 0:
        return True
    return False


def folder_matches_chat(
    folder: dict[str, Any],
    chat: dict[str, Any],
    abs_obj: dict[str, Any] | None,
) -> bool:
    """Match Shad server folder rules (`include_chat_types`, `exclude_chat_types`, GUID lists)."""
    guid = str(chat.get("object_guid") or "")
    inc_guids = set(folder.get("include_object_guids") or [])
    exc_guids = set(folder.get("exclude_object_guids") or [])
    inc_types = folder.get("include_chat_types") or []
    exc_types = folder.get("exclude_chat_types") or []

    if guid in exc_guids or _match_folder_chat_type(exc_types, chat, abs_obj):
        return False
    if guid in inc_guids or _match_folder_chat_type(inc_types, chat, abs_obj):
        return True
    return False


def format_last_online(obj: dict[str, Any] | None) -> str:
    """Format `online_time` / `last_online` metadata from `getUserInfo` or member objects."""
    if not obj:
        return ""
    ot = obj.get("online_time")
    if isinstance(ot, dict):
        otype = str(ot.get("type") or "")
        if otype == "Online":
            return i18n.tr("status_online")
        if otype in ("Exact", "Approximate") and ot.get("approximate_period"):
            ts = ot.get("approximate_period")
            if otype == "Exact":
                return i18n.tr("status_last_seen", time=format_chat_time(ts))
        if otype in ("Recently", "LastWeek", "LastMonth", "LongTimeAgo"):
            key = f"status_{otype}"
            return i18n.tr(key)

    last_online = obj.get("last_online")
    if isinstance(last_online, (int, float)) and last_online > 0:
        return i18n.tr("status_last_seen", time=format_chat_time(last_online))
    return ""
