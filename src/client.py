"""HTTP API & File-transfer client for Shad (my.shad.ir) messenger."""

from __future__ import annotations

import json
import os
import random
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

import requests

from . import crypto, i18n, media_meta

GET_DC_URL = "https://shgetdcmess.iranlms.ir"
DEFAULT_API_URL = "https://shadmessenger2.iranlms.ir"
DEFAULT_SOCKET_URL = "wss://shsocket1.iranlms.ir:80"

DEFAULT_CLIENT_INFO = {
    "app_name": "Main",
    "app_version": "3.0.8",
    "platform": "PWA",
    "package": "my.shad.ir",
    "lang_code": "fa",
}


class ShadApiError(Exception):
    """Raised when the Shad API returns a non-OK status or transport error."""

    def __init__(
        self,
        status: str,
        status_det: str | None = None,
        message: str | None = None,
        raw: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.status_det = status_det
        self.client_message = message
        self.raw = raw or {}
        detail = status_det or status
        if message:
            detail = f"{detail}: {message}"
        super().__init__(detail)

    @property
    def error_code(self) -> str:
        """Match `.success()` JS behavior: return `status_det` on GENERIC/ACTION errors."""
        if self.status in ("ERROR_GENERIC", "ERROR_ACTION") and self.status_det:
            return self.status_det
        return self.status

    @property
    def is_invalid_session(self) -> bool:
        """True only when Shad revokes/rejects the session (`ERROR_ACTION` + `INVALID_AUTH`)."""
        return self.status == "ERROR_ACTION" and self.status_det == "INVALID_AUTH"

    @property
    def is_access_denied(self) -> bool:
        """True when a specific chat/object denies access (`ERROR_GENERIC` + `INVALID_AUTH`)."""
        return self.status == "ERROR_GENERIC" and self.status_det == "INVALID_AUTH"


class ShadClient:
    """Thread-safe RPC and media download client for Shad messenger."""

    def __init__(
        self,
        auth: str | None = None,
        private_key_pem: str | None = None,
        user: dict[str, Any] | None = None,
        dcs: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> None:
        self._lock = threading.RLock()
        self._http = requests.Session()
        self._http.headers.update(
            {
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://my.shad.ir",
                "Referer": "https://my.shad.ir/",
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
            }
        )
        self._default_http_post = self._http.post
        self._tls = threading.local()
        self.auth = auth
        self.private_key_pem = private_key_pem
        self.user: dict[str, Any] = user or {}
        self.phone_number: str = ""
        self.device_hash: str = self._generate_device_hash()
        self.tmp_session = crypto.generate_tmp_session()
        self.timeout = timeout
        self.dcs: dict[str, Any] = {
            "default_api_urls": [DEFAULT_API_URL],
            "default_sockets": [DEFAULT_SOCKET_URL],
            "storages": {},
        }
        if dcs:
            self.dcs.update(dcs)
        self._api_index = 0

    @property
    def is_authenticated(self) -> bool:
        return bool(self.auth)

    @property
    def my_user_guid(self) -> str:
        return str(self.user.get("user_guid") or "")

    @staticmethod
    def _generate_device_hash() -> str:
        # Match React shell's numeric device_hash shape (digits string)
        return "2" + "".join(str(secrets.randbelow(10)) for _ in range(21))

    def export_session(self, phone_number: str | None = None) -> dict[str, Any]:
        with self._lock:
            return {
                "auth": self.auth,
                "private_key_pem": self.private_key_pem,
                "user": self.user,
                "dcs": self.dcs,
                "phone_number": self.phone_number if phone_number is None else phone_number,
                "device_hash": self.device_hash,
            }

    def load_session(self, data: dict[str, Any]) -> None:
        with self._lock:
            self.auth = data.get("auth")
            self.private_key_pem = data.get("private_key_pem")
            self.user = data.get("user") or {}
            self.phone_number = str(data.get("phone_number") or "")
            if data.get("device_hash"):
                self.device_hash = str(data["device_hash"])
            if isinstance(data.get("dcs"), dict):
                self.dcs.update(data["dcs"])

    def clear_session(self) -> None:
        with self._lock:
            self.auth = None
            self.private_key_pem = None
            self.user = {}
            self.phone_number = ""
            self.device_hash = self._generate_device_hash()
            self.tmp_session = crypto.generate_tmp_session()

    def _post(
        self,
        url: str,
        *,
        data: Any = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | tuple[float, float] | None = None,
    ) -> requests.Response:
        kwargs: dict[str, Any] = {"data": data, "headers": headers, "timeout": timeout}
        if json is not None:
            kwargs["json"] = json
        if self._http.post is not self._default_http_post:
            return self._http.post(url, **kwargs)
        sess = getattr(self._tls, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(self._http.headers)
            adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=16)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            self._tls.session = sess
        return sess.post(url, **kwargs)

    @staticmethod
    def _timeout_pair(read_timeout: float, connect_cap: float = 5.0) -> tuple[float, float]:
        rt = max(1.0, float(read_timeout))
        return (min(connect_cap, rt), rt)

    @staticmethod
    def _dedupe_urls(urls: Any, prefix: str, fallback: str) -> list[str]:
        out: list[str] = []
        if isinstance(urls, (list, tuple)):
            for u in urls:
                if isinstance(u, str) and u.startswith(prefix) and u not in out:
                    out.append(u)
        return out or [fallback]

    def _api_urls(self) -> list[str]:
        return self._dedupe_urls(self.dcs.get("default_api_urls"), "http", DEFAULT_API_URL)

    def socket_urls(self) -> list[str]:
        raw = self.dcs.get("default_sockets") or self.dcs.get("default_socket_urls")
        return self._dedupe_urls(raw, "ws", DEFAULT_SOCKET_URL)

    def _client_info(self) -> dict[str, str]:
        lang = i18n.get_language()
        info = dict(DEFAULT_CLIENT_INFO)
        info["lang_code"] = lang if lang in ("en", "fa") else DEFAULT_CLIENT_INFO["lang_code"]
        return info

    def refresh_dcs(self) -> dict[str, Any]:
        """Fetch active API, WebSocket, and storage DC URLs via `getDCs`."""
        payload = {
            "api_version": "4",
            "method": "getDCs",
            "data": {},
            "client": self._client_info(),
        }
        try:
            resp = self._post(
                GET_DC_URL,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=self._timeout_pair(self.timeout),
            )
            resp.raise_for_status()
            parsed = resp.json()
        except requests.RequestException as exc:
            raise ShadApiError("CONNECTION_ERROR", message=str(exc)) from exc
        except ValueError as exc:
            raise ShadApiError("INVALID_RESPONSE", message=str(exc)) from exc

        if parsed.get("status") != "OK":
            raise ShadApiError(
                str(parsed.get("status") or "ERROR"),
                parsed.get("status_det"),
                parsed.get("client_show_message"),
                parsed,
            )
        data = parsed.get("data") or {}
        with self._lock:
            for key, val in data.items():
                self.dcs[key] = val
            self._api_index = 0
        return data

    def call(
        self,
        method: str,
        model: dict[str, Any] | None = None,
        *,
        not_authorized: bool = False,
        api_version: str | None = None,
        timeout: float | None = None,
        _retry_register: bool = True,
        _retry_dcs: bool = True,
    ) -> dict[str, Any]:
        """Invoke an encrypted/signed Shad messenger RPC method and return `data`."""
        inner = {
            "method": method,
            "input": model if model is not None else {},
            "client": self._client_info(),
        }

        with self._lock:
            use_auth = (not not_authorized) and bool(self.auth)
            secret = self.auth if use_auth else self.tmp_session
            assert secret is not None
            data_enc = crypto.encrypt_aes_cbc(inner, secret)

            envelope: dict[str, Any] = {
                "api_version": api_version or "5",
                "data_enc": data_enc,
            }
            if use_auth:
                assert self.auth is not None
                if self.private_key_pem and envelope["api_version"] != "4":
                    envelope["api_version"] = "6"
                    envelope["auth"] = crypto.transform_auth(self.auth)
                    envelope["sign"] = crypto.rsa_sign_sha256(data_enc, self.private_key_pem)
                else:
                    envelope["auth"] = self.auth
            else:
                envelope["tmp_session"] = self.tmp_session

            urls = self._api_urls()
            start_idx = self._api_index % len(urls)

        body = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
        req_timeout = self._timeout_pair(timeout or self.timeout)
        last_exc: Exception | None = None

        for attempt in range(max(len(urls), 2)):
            url = urls[(start_idx + attempt) % len(urls)]
            try:
                resp = self._post(
                    url,
                    data=body.encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    timeout=req_timeout,
                )
                if resp.status_code >= 500:
                    last_exc = ShadApiError("HTTP_ERROR", message=f"HTTP {resp.status_code}")
                    continue
                resp.raise_for_status()
                raw = resp.json()
                with self._lock:
                    self._api_index = (start_idx + attempt) % len(urls)
                break
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
        else:
            if _retry_dcs:
                old_urls = list(urls)
                try:
                    self.refresh_dcs()
                    new_urls = self._api_urls()
                    if new_urls and new_urls != old_urls:
                        return self.call(
                            method,
                            model,
                            not_authorized=not_authorized,
                            api_version=api_version,
                            timeout=timeout,
                            _retry_register=_retry_register,
                            _retry_dcs=False,
                        )
                except ShadApiError:
                    pass
            raise ShadApiError("CONNECTION_ERROR", message=str(last_exc))

        if isinstance(raw, dict) and raw.get("data_enc"):
            try:
                decrypted_text = crypto.decrypt_aes_cbc(raw["data_enc"], secret)
                decrypted = json.loads(decrypted_text)
            except Exception as exc:
                raise ShadApiError("DECRYPT_ERROR", message=str(exc), raw=raw) from exc
        else:
            decrypted = raw

        if not isinstance(decrypted, dict):
            raise ShadApiError("RESPONSE_EMPTY")

        status = str(decrypted.get("status") or "ERROR")
        if status != "OK":
            err = ShadApiError(
                status=status,
                status_det=decrypted.get("status_det"),
                message=decrypted.get("client_show_message"),
                raw=decrypted,
            )
            if (
                _retry_register
                and use_auth
                and method != "registerDevice"
                and err.error_code == "NOT_REGISTERED"
            ):
                self.register_device()
                return self.call(
                    method,
                    model,
                    not_authorized=not_authorized,
                    api_version=api_version,
                    timeout=timeout,
                    _retry_register=False,
                )
            raise err

        data = decrypted.get("data")
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------
    # Authentication Flow (Phone + Optional 2FA PassKey + OTP)
    # ------------------------------------------------------------------

    def send_code(
        self,
        phone_number: str,
        send_type: str = "SMS",
        pass_key: str | None = None,
    ) -> dict[str, Any]:
        """Request an OTP code via `sendCode` (v6 unauthenticated)."""
        if not self.dcs.get("storages"):
            try:
                self.refresh_dcs()
            except ShadApiError:
                pass

        model: dict[str, Any] = {
            "phone_number": phone_number,
            "send_type": send_type,
        }
        if pass_key:
            model["pass_key"] = pass_key

        return self.call(
            "sendCode",
            model,
            not_authorized=True,
            api_version="6",
        )

    def sign_in(
        self,
        phone_number: str,
        phone_code_hash: str,
        phone_code: str,
    ) -> dict[str, Any]:
        """Verify OTP, exchange 1024-bit RSA key, and activate API v6 session."""
        public_pem, private_pem = crypto.generate_rsa_keypair(1024)
        model = {
            "phone_number": phone_number,
            "phone_code_hash": phone_code_hash,
            "phone_code": phone_code,
            "public_key": crypto.encode_public_key_for_signin(public_pem),
        }
        data = self.call(
            "signIn",
            model,
            not_authorized=True,
            api_version="6",
        )
        status = str(data.get("status") or "")
        if status != "OK":
            raise ShadApiError(status or "SIGNIN_FAILED", raw=data)

        enc_auth = data.get("auth")
        if not enc_auth:
            raise ShadApiError("AUTH_MISSING", raw=data)

        raw_auth = crypto.rsa_decrypt_oaep(enc_auth, private_pem)
        raw_auth = raw_auth.split("@", 1)[0]

        with self._lock:
            self.auth = raw_auth
            self.private_key_pem = private_pem
            self.phone_number = phone_number
            if isinstance(data.get("user"), dict):
                self.user = data["user"]

        # Required by Shad API before getChats / getMessages calls
        self.register_device()

        # Return normalized copy with decrypted auth
        result = dict(data)
        result["auth"] = raw_auth
        return result

    def register_device(self, token: str = "") -> dict[str, Any]:
        """Register this client session/device with Shad (`registerDevice`)."""
        model: dict[str, Any] = {
            "device_model": "Chrome 131",
            "system_version": "Linux",
            "app_version": f"PW_{DEFAULT_CLIENT_INFO['app_version']}",
            "lang_code": self._client_info()["lang_code"],
            "token": token,
            "token_type": "Web",
            "device_hash": self.device_hash,
        }
        return self.call("registerDevice", model, api_version="6", _retry_register=False)

    def logout(self) -> None:
        """Attempt remote logout and always clear local credentials."""
        try:
            if self.auth:
                self.call("logout", {})
        except ShadApiError:
            pass
        finally:
            self.clear_session()

    # ------------------------------------------------------------------
    # Messenger Queries & Actions
    # ------------------------------------------------------------------

    def get_chats(self, start_id: str | None = None) -> dict[str, Any]:
        model: dict[str, Any] = {}
        if start_id is not None:
            model["start_id"] = start_id
        return self.call("getChats", model)

    def get_chats_updates(self, state: str | int) -> dict[str, Any]:
        return self.call("getChatsUpdates", {"state": state})

    def get_chats_by_id(self, chats_guids: list[str]) -> dict[str, Any]:
        return self.call("getChatsByID", {"chats_guids": chats_guids})

    def get_folders(self, last_state: str = "") -> dict[str, Any]:
        return self.call("getFolders", {"last_state": last_state})

    def get_messages(
        self,
        object_guid: str,
        *,
        sort: str = "FromMax",
        max_id: int | str | None = None,
        min_id: int | str | None = None,
        limit: int | None = None,
        filter_type: str | None = None,
    ) -> dict[str, Any]:
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "sort": sort,
        }
        if max_id is not None:
            model["max_id"] = max_id
        if min_id is not None:
            model["min_id"] = min_id
        if limit is not None:
            model["limit"] = limit
        if filter_type is not None:
            model["filter_type"] = filter_type
        return self.call("getMessages", model)

    def get_messages_interval(
        self,
        object_guid: str,
        middle_message_id: int | str,
        filter_type: str | None = None,
    ) -> dict[str, Any]:
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "middle_message_id": middle_message_id,
        }
        if filter_type is not None:
            model["filter_type"] = filter_type
        return self.call("getMessagesInterval", model)

    def get_messages_updates(self, object_guid: str, state: str | int) -> dict[str, Any]:
        return self.call("getMessagesUpdates", {"object_guid": object_guid, "state": state})

    def get_messages_by_id(
        self,
        object_guid: str,
        message_ids: list[str | int],
    ) -> dict[str, Any]:
        return self.call(
            "getMessagesByID",
            {"object_guid": object_guid, "message_ids": message_ids},
        )

    def search_chat_messages(
        self,
        object_guid: str,
        search_text: str,
        search_type: str = "Text",
    ) -> dict[str, Any]:
        return self.call(
            "searchChatMessages",
            {
                "object_guid": object_guid,
                "search_text": search_text,
                "type": search_type,
            },
        )

    def get_abs_objects(self, object_guids: list[str]) -> list[dict[str, Any]]:
        """Fetch object metadata in chunks of 50 GUIDs."""
        unique = [g for g in dict.fromkeys(object_guids) if g]
        results: list[dict[str, Any]] = []
        for idx in range(0, len(unique), 50):
            batch = unique[idx : idx + 50]
            res = self.call("getAbsObjects", {"objects_guids": batch})
            objs = res.get("abs_objects") or []
            if isinstance(objs, list):
                results.extend(objs)
        return results

    def get_user_info(self, user_guid: str) -> dict[str, Any]:
        return self.call("getUserInfo", {"user_guid": user_guid})

    def get_group_info(self, group_guid: str) -> dict[str, Any]:
        return self.call("getGroupInfo", {"group_guid": group_guid})

    def get_channel_info(self, channel_guid: str) -> dict[str, Any]:
        return self.call("getChannelInfo", {"channel_guid": channel_guid})

    def update_profile(
        self,
        *,
        first_name: str | None = None,
        last_name: str | None = None,
        bio: str | None = None,
        birth_date: str | None = None,
    ) -> dict[str, Any]:
        """Update own profile fields (`first_name`, `last_name`, `bio`, `birth_date`)."""
        model: dict[str, Any] = {}
        updated: list[str] = []
        for field_name, val in (
            ("first_name", first_name),
            ("last_name", last_name),
            ("bio", bio),
            ("birth_date", birth_date),
        ):
            if val is not None:
                model[field_name] = val
                updated.append(field_name)
        model["updated_parameters"] = updated
        return self.call("updateProfile", model)

    def check_user_username(self, username: str) -> dict[str, Any]:
        return self.call("checkUserUsername", {"username": username.lstrip("@").strip()})

    def update_username(self, username: str) -> dict[str, Any]:
        return self.call("updateUsername", {"username": username.lstrip("@").strip()})

    def get_my_sessions(self) -> dict[str, Any]:
        return self.call("getMySessions", {})

    def terminate_session(self, session_key: str) -> dict[str, Any]:
        return self.call("terminateSession", {"session_key": session_key})

    def terminate_other_sessions(self) -> dict[str, Any]:
        return self.call("terminateOtherSessions", {})

    def get_privacy_setting(self) -> dict[str, Any]:
        return self.call("getPrivacySetting", {})

    def set_setting(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Update account/privacy settings (`web.shad.ir` `setSetting`)."""
        return self.call(
            "setSetting",
            {
                "settings": dict(settings),
                "update_parameters": list(settings.keys()),
            },
        )

    def get_contacts(self, start_id: str | None = None) -> dict[str, Any]:
        model: dict[str, Any] = {}
        if start_id is not None:
            model["start_id"] = start_id
        return self.call("getContacts", model)

    def add_address_book(
        self,
        first_name: str,
        last_name: str,
        phone: str,
    ) -> dict[str, Any]:
        return self.call(
            "addAddressBook",
            {
                "first_name": first_name.strip(),
                "last_name": last_name.strip(),
                "phone": phone.strip(),
            },
        )

    def delete_contact(self, user_guid: str) -> dict[str, Any]:
        return self.call("deleteContact", {"user_guid": user_guid})

    def get_avatars(self, object_guid: str) -> dict[str, Any]:
        return self.call("getAvatars", {"object_guid": object_guid})

    def upload_avatar(
        self,
        object_guid: str,
        thumbnail_file_id: str | int,
        main_file_id: str | int,
    ) -> dict[str, Any]:
        return self.call(
            "uploadAvatar",
            {
                "object_guid": object_guid,
                "thumbnail_file_id": str(thumbnail_file_id),
                "main_file_id": str(main_file_id),
            },
        )

    def upload_avatar_from_file(self, object_guid: str, file_path: str | Path) -> dict[str, Any]:
        """Upload an avatar photo + JPEG thumbnail and bind it via `uploadAvatar`."""
        p = Path(file_path)
        main_up = self._upload_file_path(p)
        thumb_bytes = self._make_jpeg_thumb_bytes(p, max_dim=160, quality=75)
        if thumb_bytes:
            thumb_up = self._upload_raw_bytes(thumb_bytes, "thumb.jpg", "jpg")
            thumb_id = thumb_up["file_id"]
        else:
            thumb_id = main_up["file_id"]
        return self.upload_avatar(object_guid, thumb_id, main_up["file_id"])

    def delete_avatar(self, object_guid: str, avatar_id: str) -> dict[str, Any]:
        return self.call(
            "deleteAvatar",
            {"object_guid": object_guid, "avatar_id": str(avatar_id)},
        )

    def get_suggested_folders(self) -> dict[str, Any]:
        return self.call("getSuggestedFolders", {})

    def add_folder(
        self,
        name: str,
        *,
        include_chat_types: list[str] | None = None,
        include_object_guids: list[str] | None = None,
        exclude_chat_types: list[str] | None = None,
        exclude_object_guids: list[str] | None = None,
        is_add_to_top: bool = True,
    ) -> dict[str, Any]:
        return self.call(
            "addFolder",
            {
                "name": name.strip(),
                "include_chat_types": list(include_chat_types or []),
                "include_object_guids": list(include_object_guids or []),
                "exclude_chat_types": list(exclude_chat_types or []),
                "exclude_object_guids": list(exclude_object_guids or []),
                "is_add_to_top": bool(is_add_to_top),
            },
        )

    def edit_folder(self, folder_id: str, **updates: Any) -> dict[str, Any]:
        model: dict[str, Any] = {
            "folder_id": folder_id,
            "updated_parameters": list(updates.keys()),
        }
        model.update(updates)
        return self.call("editFolder", model)

    def delete_folder(self, folder_id: str) -> dict[str, Any]:
        return self.call("deleteFolder", {"folder_id": folder_id})

    def get_blocked_users(self, start_id: str | None = None) -> dict[str, Any]:
        model: dict[str, Any] = {}
        if start_id is not None:
            model["start_id"] = start_id
        return self.call("getBlockedUsers", model)

    def set_block_user(self, user_guid: str, action: str = "Block") -> dict[str, Any]:
        return self.call("setBlockUser", {"user_guid": user_guid, "action": action})

    def get_common_groups(self, user_guid: str) -> dict[str, Any]:
        return self.call("getCommonGroups", {"user_guid": user_guid})

    def get_group_online_count(self, group_guid: str) -> dict[str, Any]:
        return self.call("getGroupOnlineCount", {"group_guid": group_guid})

    def get_group_all_members(
        self,
        group_guid: str,
        start_id: str | None = None,
        search_text: str = "",
    ) -> dict[str, Any]:
        model: dict[str, Any] = {"group_guid": group_guid}
        if start_id is not None:
            model["start_id"] = start_id
        if search_text.strip():
            model["search_text"] = search_text.strip()
        return self.call("getGroupAllMembers", model)

    def get_channel_all_members(
        self,
        channel_guid: str,
        start_id: str | None = None,
        search_text: str = "",
    ) -> dict[str, Any]:
        model: dict[str, Any] = {"channel_guid": channel_guid}
        if start_id is not None:
            model["start_id"] = start_id
        if search_text.strip():
            model["search_text"] = search_text.strip()
        return self.call("getChannelAllMembers", model)

    def get_group_link(self, group_guid: str) -> dict[str, Any]:
        return self.call("getGroupLink", {"group_guid": group_guid})

    def get_channel_link(self, channel_guid: str) -> dict[str, Any]:
        return self.call("getChannelLink", {"channel_guid": channel_guid})

    def get_related_objects(
        self,
        object_guid: str,
        start_id: str | None = None,
    ) -> dict[str, Any]:
        model: dict[str, Any] = {"object_guid": object_guid}
        if start_id is not None:
            model["start_id"] = start_id
        return self.call("getRelatedObjects", model)

    def seen_chats(self, seen_list: dict[str, int | str]) -> dict[str, Any]:
        return self.call("seenChats", {"seen_list": seen_list})

    def send_text_message(
        self,
        object_guid: str,
        text: str,
        reply_to_message_id: str | int | None = None,
        *,
        metadata: dict[str, Any] | None = None,
        is_mute: bool = False,
        aux_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send a text message (auto-splitting cleanly at 4096 chars)."""
        clean = text.strip()
        if not clean:
            raise ValueError("متن پیام خالی است")

        last_res: dict[str, Any] = {}
        for i in range(0, len(clean), 4096):
            chunk = clean[i : i + 4096]
            model: dict[str, Any] = {
                "object_guid": object_guid,
                "rnd": str(random.randint(100000, 999999999)),
                "text": chunk,
            }
            if reply_to_message_id is not None and i == 0:
                model["reply_to_message_id"] = str(reply_to_message_id)
            if metadata and i == 0:
                model["metadata"] = metadata
            if is_mute:
                model["is_mute"] = True
            if aux_data and i == 0:
                model["aux_data"] = aux_data
            last_res = self.call("sendMessage", model)
        return last_res

    def click_message_url(
        self,
        object_guid: str,
        message_id: str | int,
        link_url: str,
    ) -> dict[str, Any]:
        return self.call(
            "clickMessageUrl",
            {"object_guid": object_guid, "message_id": str(message_id), "link_url": link_url},
        )

    def send_message_api_call(
        self,
        object_guid: str,
        message_id: str | int,
        text: str,
        *,
        aux_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Trigger a bot inline keypad button press (`sendMessageAPICall`)."""
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "message_id": str(message_id),
            "text": text,
        }
        if aux_data:
            model["aux_data"] = aux_data
        return self.call("sendMessageAPICall", model)

    def set_action_chat(self, object_guid: str, action: str) -> dict[str, Any]:
        """Perform chat action: Pin, Unpin, Mute, Unmute, Archive, UnArchive, Block, Unblock."""
        return self.call("setActionChat", {"object_guid": object_guid, "action": action})

    def delete_chat_history(self, object_guid: str, last_message_id: str | int) -> dict[str, Any]:
        return self.call(
            "deleteChatHistory",
            {"object_guid": object_guid, "last_message_id": str(last_message_id)},
        )

    def delete_user_chat(self, user_guid: str, last_deleted_message_id: str | int = "0") -> dict[str, Any]:
        return self.call(
            "deleteUserChat",
            {"user_guid": user_guid, "last_deleted_message_id": str(last_deleted_message_id or "0")},
        )

    def leave_group(self, group_guid: str) -> dict[str, Any]:
        return self.call("leaveGroup", {"group_guid": group_guid})

    def leave_channel(self, channel_guid: str) -> dict[str, Any]:
        return self.call("joinChannelAction", {"channel_guid": channel_guid, "action": "Leave"})

    def edit_message(
        self,
        object_guid: str,
        message_id: str | int,
        text: str,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "message_id": str(message_id),
            "text": text,
        }
        if metadata:
            model["metadata"] = metadata
        return self.call("editMessage", model)

    def delete_messages(
        self,
        object_guid: str,
        message_ids: list[str | int],
        delete_type: str = "Local",
    ) -> dict[str, Any]:
        return self.call(
            "deleteMessages",
            {
                "object_guid": object_guid,
                "message_ids": [str(m) for m in message_ids],
                "type": delete_type,
            },
        )

    def forward_messages(
        self,
        from_object_guid: str,
        to_object_guid: str,
        message_ids: list[str | int],
    ) -> dict[str, Any]:
        return self.call(
            "forwardMessages",
            {
                "from_object_guid": from_object_guid,
                "to_object_guid": to_object_guid,
                "message_ids": [str(m) for m in message_ids],
                "rnd": str(random.randint(100000, 999999999)),
            },
        )

    def set_pin_message(
        self,
        object_guid: str,
        message_id: str | int,
        action: str = "Pin",
    ) -> dict[str, Any]:
        return self.call(
            "setPinMessage",
            {"object_guid": object_guid, "message_id": str(message_id), "action": action},
        )

    def get_message_share_url(self, object_guid: str, message_id: str | int) -> dict[str, Any]:
        return self.call(
            "getMessageShareUrl",
            {"object_guid": object_guid, "message_id": str(message_id)},
        )

    def get_available_reactions(self) -> list[dict[str, Any]]:
        res = self.call("getAvailableReactions", {})
        return list(res.get("reactions") or [])

    def action_on_message_reaction(
        self,
        object_guid: str,
        message_id: str | int,
        action: str,
        reaction_id: str | int | None = None,
    ) -> dict[str, Any]:
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "message_id": str(message_id),
            "action": action,
        }
        if action == "Add" and reaction_id is not None:
            model["reaction_id"] = str(reaction_id)
        return self.call("actionOnMessageReaction", model)

    def vote_poll(
        self,
        poll_id: str,
        selection: int | str | Sequence[int],
    ) -> dict[str, Any]:
        """Vote on a single-choice (int) or multiple-choice (comma-joined str) poll/quiz."""
        if isinstance(selection, str):
            sel_value: int | str = selection
        elif isinstance(selection, int):
            sel_value = selection
        else:
            indices = sorted({int(i) for i in selection})
            sel_value = ",".join(str(i) for i in indices)
        return self.call(
            "votePoll",
            {"poll_id": poll_id, "selection_index": sel_value},
        )

    def get_poll_status(self, poll_id: str) -> dict[str, Any]:
        """Fetch the latest `poll_status` for a poll or quiz."""
        return self.call("getPollStatus", {"poll_id": poll_id})

    def get_poll_option_voters(
        self,
        poll_id: str,
        selection_index: int,
        start_id: str | None = None,
    ) -> dict[str, Any]:
        """Fetch paginated voters for one option of a non-anonymous poll."""
        model: dict[str, Any] = {
            "poll_id": poll_id,
            "selection_index": int(selection_index),
        }
        if start_id is not None:
            model["start_id"] = start_id
        return self.call("getPollOptionVoters", model)

    def create_poll(
        self,
        object_guid: str,
        question: str,
        options: Sequence[str],
        *,
        poll_type: str = "Regular",
        is_anonymous: bool = True,
        allows_multiple_answers: bool = False,
        correct_option_index: int | None = None,
        explanation: str = "",
    ) -> dict[str, Any]:
        """Create a Regular poll or Quiz (`type='Quiz'`) inside a Group or Channel."""
        clean_opts = [str(o).strip() for o in options if str(o).strip()]
        is_quiz = poll_type == "Quiz"
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "rnd": str(random.randint(100000, 999999999)),
            "question": question.strip(),
            "options": clean_opts,
            "type": "Quiz" if is_quiz else "Regular",
            "is_anonymous": bool(is_anonymous),
            "allows_multiple_answers": False if is_quiz else bool(allows_multiple_answers),
        }
        if is_quiz and correct_option_index is not None:
            model["correct_option_index"] = int(correct_option_index)
            if explanation.strip():
                model["explanation"] = explanation.strip()
        return self.call("createPoll", model)

    def get_group_message_read_participants(
        self,
        group_guid: str,
        message_id: str | int,
    ) -> dict[str, Any]:
        return self.call(
            "getGroupMessageReadParticipants",
            {"group_guid": group_guid, "message_id": str(message_id)},
        )

    # ------------------------------------------------------------------
    # Stickers & GIFs (web.shad.ir 4.4.26 parity)
    # ------------------------------------------------------------------

    def get_my_sticker_sets(self) -> dict[str, Any]:
        return self.call("getMyStickerSets", {})

    def get_stickers_by_set_ids(self, sticker_set_ids: list[str]) -> dict[str, Any]:
        return self.call("getStickersBySetIDs", {"sticker_set_ids": list(sticker_set_ids)})

    def get_sticker_set_by_id(self, sticker_set_id: str) -> dict[str, Any]:
        return self.call("getStickerSetByID", {"sticker_set_id": sticker_set_id})

    def get_trend_sticker_sets(self, start_id: str | None = None) -> dict[str, Any]:
        model: dict[str, Any] = {}
        if start_id is not None:
            model["start_id"] = start_id
        return self.call("getTrendStickerSets", model)

    def search_stickers(self, search_text: str, start_id: str | None = None) -> dict[str, Any]:
        model: dict[str, Any] = {"search_text": search_text}
        if start_id is not None:
            model["start_id"] = start_id
        return self.call("searchStickers", model)

    def get_stickers_by_emoji(self, emoji_character: str) -> dict[str, Any]:
        return self.call(
            "getStickersByEmoji",
            {"emoji_character": emoji_character, "suggest_by": "All"},
        )

    def action_on_sticker_set(self, sticker_set_id: str, action: str = "Add") -> dict[str, Any]:
        return self.call(
            "actionOnStickerSet",
            {"sticker_set_id": sticker_set_id, "action": action},
        )

    def send_sticker_message(
        self,
        object_guid: str,
        sticker: dict[str, Any],
        *,
        reply_to_message_id: str | int | None = None,
        is_mute: bool = False,
    ) -> dict[str, Any]:
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "rnd": str(random.randint(100000, 999999999)),
            "sticker": sticker,
        }
        if reply_to_message_id is not None:
            model["reply_to_message_id"] = str(reply_to_message_id)
        if is_mute:
            model["is_mute"] = True
        return self.call("sendMessage", model)

    def get_my_gif_set(self) -> dict[str, Any]:
        return self.call("getMyGifSet", {})

    def add_to_my_gif_set(self, object_guid: str, message_id: str | int) -> dict[str, Any]:
        return self.call(
            "addToMyGifSet",
            {"object_guid": object_guid, "message_id": str(message_id)},
        )

    def send_gif_message(
        self,
        object_guid: str,
        file_inline: dict[str, Any],
        *,
        caption: str = "",
        reply_to_message_id: str | int | None = None,
        is_mute: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        model: dict[str, Any] = {
            "object_guid": object_guid,
            "rnd": str(random.randint(100000, 999999999)),
            "file_inline": dict(file_inline),
        }
        if caption.strip():
            model["text"] = caption.strip()
        if metadata:
            model["metadata"] = metadata
        if reply_to_message_id is not None:
            model["reply_to_message_id"] = str(reply_to_message_id)
        if is_mute:
            model["is_mute"] = True
        return self.call("sendMessage", model)

    def search_global_objects(
        self,
        search_text: str,
        filter_types: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        model: dict[str, Any] = {"search_text": search_text}
        if filter_types:
            model["filter_types"] = filter_types
        res = self.call("searchGlobalObjects", model)
        return list(res.get("objects") or [])

    def get_object_by_username(self, username: str) -> dict[str, Any]:
        clean = username.lstrip("@").strip()
        return self.call("getObjectByUsername", {"username": clean})

    def send_chat_activity(self, object_guid: str, activity: str = "Typing") -> dict[str, Any]:
        return self.call("sendChatActivity", {"object_guid": object_guid, "activity": activity})

    def request_send_file(self, file_name: str, size: int, mime: str) -> dict[str, Any]:
        return self.call(
            "requestSendFile",
            {"file_name": file_name, "size": int(size), "mime": mime},
        )

    def _upload_stream(
        self,
        file_name: str,
        size: int,
        ext: str,
        read_chunk: Callable[[int, int], bytes],
    ) -> dict[str, Any]:
        """Upload binary payload in 128 KiB chunks with per-chunk retry (`FileRequestTryCount = 3`)."""
        if not self.auth:
            raise ShadApiError("INVALID_AUTH", message="Not authenticated")

        req = self.request_send_file(file_name, size, ext)
        file_id = str(req["id"])
        dc_id = req["dc_id"]
        access_hash_send = str(req["access_hash_send"])
        upload_url = str(req["upload_url"])

        chunk_size = 131072
        total_parts = max(1, (size + chunk_size - 1) // chunk_size)
        access_hash_rec = ""

        for part_idx in range(total_parts):
            offset = part_idx * chunk_size
            chunk = read_chunk(offset, chunk_size)
            headers = {
                "access-hash-send": access_hash_send,
                "auth": self.auth,
                "file-id": file_id,
                "part-number": str(part_idx + 1),
                "total-part": str(total_parts),
                "chunk-size": str(len(chunk)),
            }
            last_exc: Exception | None = None
            rj: dict[str, Any] = {}
            for attempt in range(3):
                try:
                    resp = self._post(
                        upload_url,
                        data=chunk,
                        headers=headers,
                        timeout=self._timeout_pair(max(self.timeout, 30.0), connect_cap=8.0),
                    )
                    if resp.status_code >= 500:
                        last_exc = ShadApiError("UPLOAD_FAILED", message=f"HTTP {resp.status_code}")
                        if attempt < 2:
                            time.sleep(0.5 * (attempt + 1))
                        continue
                    resp.raise_for_status()
                    rj = resp.json()
                    break
                except (requests.RequestException, ValueError) as exc:
                    last_exc = exc
                    if attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
            else:
                raise ShadApiError("CONNECTION_ERROR", message=str(last_exc))

            if rj.get("status") != "OK" and rj.get("status_det") != "OK":
                raise ShadApiError(
                    str(rj.get("status") or "UPLOAD_FAILED"),
                    rj.get("status_det"),
                )
            if part_idx == total_parts - 1:
                access_hash_rec = str((rj.get("data") or {}).get("access_hash_rec") or "")

        return {
            "file_id": file_id,
            "dc_id": dc_id,
            "access_hash_rec": access_hash_rec,
            "file_name": file_name,
            "size": size,
            "mime": ext,
        }

    def _upload_file_path(self, path: Path) -> dict[str, Any]:
        size = path.stat().st_size
        ext = path.suffix.lstrip(".").lower() or "bin"
        with path.open("rb") as fh:
            def read_at(offset: int, length: int) -> bytes:
                fh.seek(offset)
                return fh.read(length)

            return self._upload_stream(path.name, size, ext, read_at)

    def _upload_raw_bytes(self, raw: bytes, file_name: str, ext: str) -> dict[str, Any]:
        return self._upload_stream(
            file_name,
            len(raw),
            ext,
            lambda off, length: raw[off : off + length],
        )

    @staticmethod
    def _extract_image_meta(path: Path) -> tuple[int, int, str]:
        """Return `(width, height, base64_jpeg_thumb)` for image files when GdkPixbuf is present."""
        return media_meta.extract_image_meta(path)

    @staticmethod
    def _make_jpeg_thumb_bytes(path: Path, *, max_dim: int = 160, quality: int = 75) -> bytes:
        return media_meta.make_jpeg_thumb_bytes(path, max_dim=max_dim, quality=quality)

    def _build_file_inline(
        self,
        path: Path,
        uploaded: dict[str, Any],
        *,
        file_type: str | None = None,
        duration_ms: int | None = None,
        performer: str | None = None,
    ) -> dict[str, Any]:
        """Attach validated Shad `type` and required media metadata, falling back to `File`."""
        ftype = file_type or media_meta.classify_media_kind(path)
        file_inline: dict[str, Any] = {**uploaded, "type": ftype}

        if ftype == "Image":
            w, h, thumb_b64 = self._extract_image_meta(path)
            if w > 0 and h > 0 and thumb_b64:
                file_inline["width"] = w
                file_inline["height"] = h
                file_inline["thumb_inline"] = thumb_b64
            else:
                file_inline["type"] = "File"
            return file_inline

        if ftype == "Gif":
            w, h, thumb_b64 = self._extract_image_meta(path)
            dur_ms = int(duration_ms or 0) or media_meta.extract_gif_duration_ms(path)
            if w > 0 and h > 0 and thumb_b64 and dur_ms > 0:
                file_inline["width"] = w
                file_inline["height"] = h
                file_inline["thumb_inline"] = thumb_b64
                file_inline["time"] = dur_ms
            else:
                file_inline["type"] = "File"
            return file_inline

        if ftype == "Video":
            w, h, dur_ms, thumb_b64 = media_meta.extract_video_meta(path)
            if duration_ms and duration_ms > 0:
                dur_ms = int(duration_ms)
            if w > 0 and h > 0 and thumb_b64 and dur_ms > 0:
                file_inline["width"] = w
                file_inline["height"] = h
                file_inline["thumb_inline"] = thumb_b64
                file_inline["time"] = dur_ms
            else:
                file_inline["type"] = "File"
            return file_inline

        if ftype == "Music":
            dur_ms = int(duration_ms or 0)
            artist = performer
            if dur_ms <= 0 or artist is None:
                probed_ms, probed_artist = media_meta.extract_audio_meta(path)
                if dur_ms <= 0:
                    dur_ms = probed_ms
                if artist is None:
                    artist = probed_artist
            if dur_ms > 0:
                file_inline["time"] = dur_ms
                file_inline["music_performer"] = artist or ""
            else:
                file_inline["type"] = "File"
            return file_inline

        if ftype == "Voice":
            dur_ms = int(duration_ms or 0)
            if dur_ms <= 0:
                dur_ms, _ = media_meta.extract_audio_meta(path)
            if dur_ms > 0:
                file_inline["time"] = dur_ms
            else:
                file_inline["type"] = "File"
            return file_inline

        file_inline["type"] = "File"
        return file_inline

    def send_file_message(
        self,
        object_guid: str,
        file_path: str | Path,
        *,
        caption: str = "",
        reply_to_message_id: str | int | None = None,
        is_mute: bool = False,
        metadata: dict[str, Any] | None = None,
        file_type: str | None = None,
        duration_ms: int | None = None,
        performer: str | None = None,
    ) -> dict[str, Any]:
        """Stream a local file in 128 KiB chunks with retries and send it as a Shad message."""
        if not self.auth:
            raise ShadApiError("INVALID_AUTH", message="Not authenticated")

        p = Path(file_path)
        if not p.is_file():
            raise ShadApiError("INVALID_FILE", message="File not found")
        if p.stat().st_size <= 0:
            raise ShadApiError("INVALID_FILE", message="File is empty")

        uploaded = self._upload_file_path(p)
        file_inline = self._build_file_inline(
            p,
            uploaded,
            file_type=file_type,
            duration_ms=duration_ms,
            performer=performer,
        )

        model: dict[str, Any] = {
            "object_guid": object_guid,
            "rnd": str(random.randint(100000, 999999999)),
            "file_inline": file_inline,
        }
        if caption.strip():
            model["text"] = caption.strip()
        if metadata:
            model["metadata"] = metadata
        if reply_to_message_id is not None:
            model["reply_to_message_id"] = str(reply_to_message_id)
        if is_mute:
            model["is_mute"] = True
        return self.call("sendMessage", model)

    # ------------------------------------------------------------------
    # Media / Avatar Download (`getFile`)
    # ------------------------------------------------------------------

    def get_storage_url(self, dc_id: str | int) -> str:
        key = str(dc_id)
        with self._lock:
            storages = self.dcs.get("storages") or {}
            if key in storages:
                return str(storages[key])

        self.refresh_dcs()
        with self._lock:
            storages = self.dcs.get("storages") or {}
            if key in storages:
                return str(storages[key])
        raise ShadApiError("DC_NOT_FOUND", message=f"Storage DC {key} not found")

    def download_file(
        self,
        file_inline: dict[str, Any],
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> bytes:
        """Download a file or avatar via Shad's chunked `getFile` POST protocol with retries."""
        if not self.auth:
            raise ShadApiError("INVALID_AUTH", message="Not authenticated")

        file_id = file_inline.get("file_id")
        dc_id = file_inline.get("dc_id")
        access_hash_rec = file_inline.get("access_hash_rec")
        if not file_id or dc_id is None or not access_hash_rec:
            raise ShadApiError("INVALID_FILE", message="Missing file_id, dc_id, or access_hash_rec")

        dc_url = file_inline.get("dc_url") or self.get_storage_url(dc_id)
        total_size = int(file_inline.get("size") or 0)
        chunk_size = 262144 if total_size > 1_024_000 else 131072
        dl_timeout = self._timeout_pair(max(self.timeout, 30.0), connect_cap=8.0)

        buf = bytearray()
        start = 0
        tried_dc_refresh = False

        while True:
            last = start + chunk_size
            if total_size > 0 and last >= total_size:
                last = total_size

            headers = {
                "access-hash-rec": str(access_hash_rec),
                "auth": self.auth,
                "file-id": str(file_id),
                "start-index": str(start),
                "last-index": str(last),
                "Content-Type": "text/plain",
            }
            resp = None
            last_exc: Exception | None = None
            for attempt in range(3):
                try:
                    resp = self._post(
                        dc_url,
                        data=None,
                        headers=headers,
                        timeout=dl_timeout,
                    )
                    if resp.status_code >= 500:
                        err_body = (resp.text or "").strip()
                        if resp.status_code == 500 and err_body.startswith("error3"):
                            raise ShadApiError("FAILED_GET_FILE", message=err_body)
                        last_exc = ShadApiError("FAILED_GET_FILE", message=f"HTTP {resp.status_code}")
                        if attempt < 2:
                            time.sleep(0.5 * (attempt + 1))
                        continue
                    break
                except requests.RequestException as exc:
                    last_exc = exc
                    if attempt < 2:
                        time.sleep(0.5 * (attempt + 1))
            else:
                if not tried_dc_refresh and dc_id is not None:
                    tried_dc_refresh = True
                    try:
                        self.refresh_dcs()
                        fresh_url = self.get_storage_url(dc_id)
                        if fresh_url and fresh_url != dc_url:
                            dc_url = fresh_url
                            continue
                    except ShadApiError:
                        pass
                raise ShadApiError("CONNECTION_ERROR", message=str(last_exc))

            assert resp is not None
            if resp.status_code != 200 or not resp.content:
                if len(buf) > 0 and total_size == 0 and resp.status_code == 200:
                    break
                raise ShadApiError("FAILED_GET_FILE", message=f"HTTP {resp.status_code}")

            buf.extend(resp.content)

            hdr_total = resp.headers.get("total_length")
            if hdr_total and hdr_total.isdigit():
                total_size = max(total_size, int(hdr_total))

            if progress_cb:
                progress_cb(len(buf), total_size or len(buf))

            if total_size > 0 and len(buf) >= total_size:
                break
            if len(resp.content) < chunk_size:
                break
            start = len(buf)

        return bytes(buf[:total_size] if total_size > 0 else buf)
