"""Mocked integration tests for ShadClient, ShadSocketClient, SessionStore, and models."""

import base64
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
import pytest

from src import crypto
from src.client import ShadApiError, ShadClient
from src.models import (
    chat_sort_key,
    extract_message_preview,
    folder_matches_chat,
    format_event_text,
    format_last_online,
    normalize_iran_phone,
)
from src.socket_client import ShadSocketClient
from src.storage import MediaCache, SessionStore


def test_normalize_iran_phone() -> None:
    assert normalize_iran_phone("09123456789") == "989123456789"
    assert normalize_iran_phone("۰۹۱۲۳۴۵۶۷۸۹") == "989123456789"
    assert normalize_iran_phone("+98 912 345 6789") == "989123456789"
    assert normalize_iran_phone("9123456789") == "989123456789"
    with pytest.raises(ValueError):
        normalize_iran_phone("02112345678")


def test_client_auth_and_v6_signed_requests() -> None:
    client = ShadClient()
    captured_requests: list[tuple[str, dict[str, Any]]] = []
    server_priv_ref: dict[str, Any] = {}
    server_auth = "zxcvbnmlkjhgfdsaqwertyuiop123456"

    def fake_post(url: str, data=None, json=None, headers=None, timeout=None):  # type: ignore[no-untyped-def]
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = MagicMock()

        if url == "https://shgetdcmess.iranlms.ir":
            assert json["method"] == "getDCs"
            resp.json.return_value = {
                "status": "OK",
                "data": {
                    "default_api_urls": ["https://shadmessenger2.iranlms.ir"],
                    "default_sockets": ["wss://shsocket1.iranlms.ir:80"],
                    "storages": {"1": "https://shstorage1.iranlms.ir/GetFile.ashx"},
                },
            }
            return resp

        import json as stdjson

        body = stdjson.loads(data.decode("utf-8"))
        captured_requests.append((url, body))

        if "tmp_session" in body:
            inner = stdjson.loads(crypto.decrypt_aes_cbc(body["data_enc"], body["tmp_session"]))
            method = inner["method"]
            if method == "sendCode":
                out_data = {
                    "status": "OK",
                    "phone_code_hash": "hash123",
                    "code_digits_count": 5,
                    "send_type": "SMS",
                }
            elif method == "signIn":
                # Reverse Xg on public_key, decode base64, encrypt server_auth via RSA-OAEP
                # Verify client sent transformed public key
                assert inner["input"]["phone_code"] == "12345"
                # Recover PEM by generating matching public key check via inverse transform
                # Inverse Xg check: let's verify client signed with its private key later,
                # and encrypt server_auth using the PEM we obtain via inverse transform:
                enc_pub = inner["input"]["public_key"]
                inv = _inverse_xg(enc_pub)
                pub_pem = base64.b64decode(inv).decode("utf-8")
                pub_key = serialization.load_pem_public_key(pub_pem.encode("ascii"))
                server_priv_ref["pub_key"] = pub_key
                enc_auth = base64.b64encode(
                    pub_key.encrypt(
                        server_auth.encode("utf-8"),
                        asym_padding.OAEP(
                            mgf=asym_padding.MGF1(algorithm=hashes.SHA1()),
                            algorithm=hashes.SHA1(),
                            label=None,
                        ),
                    )
                ).decode("ascii")
                out_data = {
                    "status": "OK",
                    "auth": enc_auth,
                    "user": {"user_guid": "u0ABC", "first_name": "کاربر"},
                }
            else:
                raise AssertionError(f"Unexpected unauth method: {method}")

            enc_resp = crypto.encrypt_aes_cbc({"status": "OK", "data": out_data}, body["tmp_session"])
            resp.json.return_value = {"data_enc": enc_resp}
            return resp

        # Authenticated API v6 call
        assert body["api_version"] == "6"
        assert body["auth"] == crypto.transform_auth(server_auth)
        assert "sign" in body
        server_priv_ref["pub_key"].verify(
            base64.b64decode(body["sign"]),
            body["data_enc"].encode("utf-8"),
            asym_padding.PKCS1v15(),
            hashes.SHA256(),
        )
        inner = stdjson.loads(crypto.decrypt_aes_cbc(body["data_enc"], server_auth))
        if inner["method"] == "registerDevice":
            assert inner["input"]["token_type"] == "Web"
            assert inner["input"]["app_version"] == "PW_3.0.8"
            assert inner["input"]["device_hash"]
            out = {"status": "OK", "data": {}}
        elif inner["method"] == "getChats":
            if not server_priv_ref.get("registered"):
                server_priv_ref["registered"] = True
                out = {"status": "ERROR_GENERIC", "status_det": "NOT_REGISTERED"}
            else:
                out = {"status": "OK", "data": {"chats": [{"object_guid": "g01"}], "has_continue": False, "state": "s1"}}
        elif inner["method"] == "badMethod":
            out = {"status": "ERROR_ACTION", "status_det": "INVALID_AUTH"}
        else:
            out = {"status": "OK", "data": {}}
        resp.json.return_value = {"data_enc": crypto.encrypt_aes_cbc(out, server_auth)}
        return resp

    client._http.post = fake_post  # type: ignore[method-assign]

    sc = client.send_code("989123456789")
    assert sc["phone_code_hash"] == "hash123"

    si = client.sign_in("989123456789", "hash123", "12345")
    assert si["auth"] == server_auth
    assert client.my_user_guid == "u0ABC"

    chats = client.get_chats()
    assert chats["chats"][0]["object_guid"] == "g01"

    with pytest.raises(ShadApiError) as exc_info:
        client.call("badMethod", {})
    assert exc_info.value.error_code == "INVALID_AUTH"
    assert exc_info.value.is_invalid_session is True
    assert exc_info.value.is_access_denied is False

    access_err = ShadApiError("ERROR_GENERIC", status_det="INVALID_AUTH")
    assert access_err.is_invalid_session is False
    assert access_err.is_access_denied is True


def _inverse_xg(s: str) -> str:
    # Xg / Ee is a self-inverse involution
    return crypto.transform_auth(s)


def test_download_file_chunked() -> None:
    client = ShadClient(
        auth="abcdef0123456789abcdef0123456789",
        dcs={"storages": {"3": "https://shstorage3.iranlms.ir/GetFile.ashx"}},
    )
    payload = b"HELLO_SHAD_FILE_BYTES" * 100

    def fake_post(url: str, data=None, headers=None, timeout=None):  # type: ignore[no-untyped-def]
        assert url == "https://shstorage3.iranlms.ir/GetFile.ashx"
        assert headers["auth"] == client.auth
        assert headers["access-hash-rec"] == "rec123"
        start = int(headers["start-index"])
        last = int(headers["last-index"])
        resp = MagicMock()
        resp.status_code = 200
        resp.content = payload[start : last + 1]
        resp.headers = {"total_length": str(len(payload))}
        return resp

    client._http.post = fake_post  # type: ignore[method-assign]
    downloaded = client.download_file(
        {"file_id": "999", "dc_id": 3, "access_hash_rec": "rec123", "size": len(payload)}
    )
    assert downloaded == payload


def test_websocket_frame_decryption() -> None:
    auth = "abcdef0123456789abcdef0123456789"
    received: list[dict[str, Any]] = []
    ws = ShadSocketClient(
        auth_provider=lambda: auth,
        urls_provider=lambda: ["wss://shsocket1.iranlms.ir:80"],
        on_push=received.append,
        on_status=lambda *_: None,
    )
    push_inner = {"message_updates": [{"action": "New", "object_guid": "g01"}]}
    frame = json.dumps(
        {
            "type": "messenger",
            "data_enc": crypto.encrypt_aes_cbc(push_inner, auth),
        }
    )
    ws._handle_frame(frame, auth)
    assert received == [push_inner]


def test_session_store_and_media_cache(tmp_path: Path) -> None:
    sess_file = tmp_path / "session.json"
    store = SessionStore(sess_file)
    store.save({"auth": "abc" * 11, "phone_number": "989123456789"})
    loaded = store.load()
    assert loaded is not None
    assert loaded["phone_number"] == "989123456789"
    if os.name != "nt":
        assert (os.stat(sess_file).st_mode & 0o777) == 0o600

    cache = MediaCache(tmp_path / "cache")
    cache.put("12345", b"imgbytes", "jpg")
    assert cache.get("12345", "jpg") == b"imgbytes"

    store.clear()
    assert store.load() is None


def test_models_helpers() -> None:
    from src import i18n

    abs_map = {"u01": {"object_guid": "u01", "first_name": "علی", "last_name": "رضایی"}}
    prev_lang = i18n.get_language()
    try:
        i18n.set_language("fa")
        assert (
            format_event_text(
                {"type": "JoinedGroupByLink", "performer_object": {"object_guid": "u01"}},
                abs_map,
            )
            == "علی رضایی از طریق لینک به گروه پیوست."
        )
        i18n.set_language("en")
        assert (
            format_event_text(
                {"type": "JoinedGroupByLink", "performer_object": {"object_guid": "u01"}},
                abs_map,
            )
            == "علی رضایی joined the group via invite link."
        )
    finally:
        i18n.set_language(prev_lang)

    assert extract_message_preview(
        {"file_inline": {"type": "File", "file_name": "lesson.pdf"}}, abs_map
    ) == "📎 lesson.pdf"

    chats = [
        {"object_guid": "u1", "time": 200, "is_pinned": False},
        {"object_guid": "u2", "time": 50, "is_pinned": True},
        {"object_guid": "u3", "time": 300, "is_pinned": False},
    ]
    ordered = [c["object_guid"] for c in sorted(chats, key=chat_sort_key, reverse=True)]
    assert ordered == ["u2", "u3", "u1"]


def test_folder_matches_chat() -> None:
    user_chat = {"object_guid": "u1"}
    group_chat = {"object_guid": "g1"}
    channel_chat = {"object_guid": "c1"}
    abs_map = {
        "u1": {"type": "User", "object_guid": "u1"},
        "g1": {"type": "Group", "object_guid": "g1"},
        "c1": {"type": "Channel", "object_guid": "c1"},
    }
    folder = {
        "folder_id": "f1",
        "name": "Groups Only",
        "include_chat_types": ["Groups"],
        "exclude_chat_types": ["Channels"],
        "include_object_guids": ["u1"],
        "exclude_object_guids": [],
    }
    assert folder_matches_chat(folder, group_chat, abs_map["g1"]) is True
    assert folder_matches_chat(folder, user_chat, abs_map["u1"]) is True
    assert folder_matches_chat(folder, channel_chat, abs_map["c1"]) is False

    folder_excl = {**folder, "exclude_object_guids": ["g1"]}
    assert folder_matches_chat(folder_excl, group_chat, abs_map["g1"]) is False


def test_client_messenger_actions_and_chunked_upload(tmp_path: Path) -> None:
    auth = "abcdef0123456789abcdef0123456789"
    client = ShadClient(auth=auth, private_key_pem="dummy")
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_call(method: str, inp: dict[str, Any], *, require_auth: bool = True) -> dict[str, Any]:
        assert require_auth is True
        calls.append((method, inp))
        if method == "requestSendFile":
            return {
                "id": "file777",
                "dc_id": 2,
                "access_hash_send": "hs_tok",
                "upload_url": "https://shupload2.iranlms.ir/UploadFile.ashx",
            }
        if method == "sendMessage":
            return {"message_update": {"message_id": "m900"}}
        return {"ok": True}

    client.call = fake_call  # type: ignore[method-assign]

    client.set_action_chat("g1", "Pin")
    client.edit_message("g1", "101", "edited")
    client.delete_messages("g1", ["101"], delete_type="Global")
    client.forward_messages("g1", "u2", ["101", "102"])
    client.action_on_message_reaction("g1", "101", "Add", "1")
    client.vote_poll("p1", 0)
    client.search_global_objects("math")
    client.get_object_by_username("school_news")
    client.send_chat_activity("g1", "Typing")

    assert [c[0] for c in calls] == [
        "setActionChat",
        "editMessage",
        "deleteMessages",
        "forwardMessages",
        "actionOnMessageReaction",
        "votePoll",
        "searchGlobalObjects",
        "getObjectByUsername",
        "sendChatActivity",
    ]
    assert calls[0][1] == {"object_guid": "g1", "action": "Pin"}
    assert calls[3][1]["from_object_guid"] == "g1"
    assert calls[3][1]["to_object_guid"] == "u2"
    assert calls[4][1] == {"object_guid": "g1", "message_id": "101", "action": "Add", "reaction_id": "1"}

    # Test 2-part chunked upload (>128 KiB) + sendMessage
    calls.clear()
    upload_headers: list[dict[str, str]] = []
    payload = b"A" * (131072 + 500)
    sample_file = tmp_path / "lesson.pdf"
    sample_file.write_bytes(payload)

    def fake_post(url: str, data=None, headers=None, timeout=None):  # type: ignore[no-untyped-def]
        assert url == "https://shupload2.iranlms.ir/UploadFile.ashx"
        upload_headers.append(dict(headers or {}))
        resp = MagicMock()
        resp.status_code = 200
        if len(upload_headers) == 2:
            resp.json.return_value = {"status": "OK", "status_det": "OK", "data": {"access_hash_rec": "rec999"}}
        else:
            resp.json.return_value = {"status": "OK", "status_det": "OK", "data": {}}
        return resp

    client._http.post = fake_post  # type: ignore[method-assign]
    res = client.send_file_message("g1", sample_file, caption="فایل درس")
    assert len(upload_headers) == 2
    assert upload_headers[0]["part-number"] == "1"
    assert upload_headers[0]["total-part"] == "2"
    assert upload_headers[0]["chunk-size"] == "131072"
    assert upload_headers[1]["part-number"] == "2"
    assert upload_headers[1]["chunk-size"] == "500"
    assert calls[0][0] == "requestSendFile"
    assert calls[1][0] == "sendMessage"
    assert calls[1][1]["file_inline"]["access_hash_rec"] == "rec999"
    assert calls[1][1]["file_inline"]["type"] == "File"
    assert res["message_update"]["message_id"] == "m900"


def test_profile_rpcs_and_last_online_formatting() -> None:
    from src import i18n

    prev = i18n.get_language()
    try:
        i18n.set_language("en")
        assert format_last_online({"online_time": {"type": "Online"}}) == "Online"
        assert format_last_online({"online_time": {"type": "Recently"}}) == "Last seen recently"
        assert "Last seen" in format_last_online({"last_online": 1795636487})
        assert format_last_online({}) == ""

        i18n.set_language("fa")
        assert format_last_online({"online_time": {"type": "Online"}}) == "آنلاین"
        assert format_last_online({"online_time": {"type": "LastWeek"}}) == "آخرین بازدید در هفتهٔ گذشته"
    finally:
        i18n.set_language(prev)

    client = ShadClient(auth="abcdef0123456789abcdef0123456789", private_key_pem="dummy")
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_call(method: str, inp: dict[str, Any], *, require_auth: bool = True) -> dict[str, Any]:
        calls.append((method, inp))
        return {"ok": True}

    client.call = fake_call  # type: ignore[method-assign]
    client.update_profile(first_name="Ali", bio="Teacher")
    client.check_user_username("@ali_teacher")
    client.update_username("@ali_teacher")
    client.get_my_sessions()
    client.get_privacy_setting()
    client.get_common_groups("u2")
    client.set_block_user("u2", "Block")
    client.get_group_online_count("g1")
    client.get_group_all_members("g1", search_text="Sara")
    client.get_group_link("g1")
    client.get_channel_link("c1")
    client.get_related_objects("c1")

    assert [c[0] for c in calls] == [
        "updateProfile",
        "checkUserUsername",
        "updateUsername",
        "getMySessions",
        "getPrivacySetting",
        "getCommonGroups",
        "setBlockUser",
        "getGroupOnlineCount",
        "getGroupAllMembers",
        "getGroupLink",
        "getChannelLink",
        "getRelatedObjects",
    ]
    assert calls[0][1] == {
        "first_name": "Ali",
        "bio": "Teacher",
        "updated_parameters": ["first_name", "bio"],
    }
    assert calls[1][1] == {"username": "ali_teacher"}
    assert calls[8][1] == {"group_guid": "g1", "search_text": "Sara"}


def test_poll_and_quiz_rpcs() -> None:
    client = ShadClient(auth="abcdef0123456789abcdef0123456789", private_key_pem="dummy")
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_call(method: str, inp: dict[str, Any], *, require_auth: bool = True) -> dict[str, Any]:
        calls.append((method, inp))
        return {"ok": True}

    client.call = fake_call  # type: ignore[method-assign]

    client.vote_poll("p1", 2)
    client.vote_poll("p2", [2, 0])
    client.get_poll_status("p1")
    client.get_poll_option_voters("p2", 0, start_id="st1")
    client.create_poll(
        "g1",
        "Best language?",
        ["Python", "Rust"],
        poll_type="Regular",
        is_anonymous=False,
        allows_multiple_answers=True,
    )
    client.create_poll(
        "c1",
        "2 + 2 = ?",
        ["3", "4", "5"],
        poll_type="Quiz",
        is_anonymous=True,
        allows_multiple_answers=True,  # forced False for Quiz
        correct_option_index=1,
        explanation="2 plus 2 equals 4.",
    )

    assert calls[0] == ("votePoll", {"poll_id": "p1", "selection_index": 2})
    assert calls[1] == ("votePoll", {"poll_id": "p2", "selection_index": "0,2"})
    assert calls[2] == ("getPollStatus", {"poll_id": "p1"})
    assert calls[3] == ("getPollOptionVoters", {"poll_id": "p2", "selection_index": 0, "start_id": "st1"})

    assert calls[4][0] == "createPoll"
    assert calls[4][1]["type"] == "Regular"
    assert calls[4][1]["is_anonymous"] is False
    assert calls[4][1]["allows_multiple_answers"] is True

    assert calls[5][0] == "createPoll"
    assert calls[5][1]["type"] == "Quiz"
    assert calls[5][1]["allows_multiple_answers"] is False
    assert calls[5][1]["correct_option_index"] == 1
    assert calls[5][1]["explanation"] == "2 plus 2 equals 4."


def test_web_shad_rpcs_formatting_drafts_and_cache(tmp_path: Path) -> None:
    import time

    from src.formatting import markdown_to_shad_metadata, render_rich_text_markup
    from src.storage import DraftStore

    # 1. Markdown -> UTF-16 Shad meta_data_parts (including emoji surrogate pair 😀 = 2 UTF-16 units)
    clean_text, meta = markdown_to_shad_metadata("سلام 😀 **مهم** __کج__ `کد` @u012(علی)")
    assert clean_text == "سلام 😀 مهم کج کد علی"
    assert meta is not None
    parts = meta["meta_data_parts"]
    assert [p["type"] for p in parts] == ["Bold", "Italic", "Mono", "MentionText"]
    # "سلام " (5) + "😀" (2 UTF-16) + " " (1) = 8
    assert parts[0]["from_index"] == 8
    assert parts[0]["length"] == 3  # "مهم"
    assert parts[3]["mention_text_object_guid"] == "u012"

    # Overlapping + Link + Hashtag + <angle> XML-safe Pango rendering
    rendered = render_rich_text_markup(
        "متن 😀 <x&y> #تست @alice",
        {
            "meta_data_parts": [
                {"type": "Bold", "from_index": 0, "length": 3},
                {
                    "type": "Link",
                    "from_index": 4,
                    "length": 2,
                    "link": {"type": "hyperlink", "hyperlink_data": {"url": "https://web.shad.ir"}},
                },
            ]
        },
    )
    assert "<b>متن</b>" in rendered
    assert '<a href="https://web.shad.ir">😀</a>' in rendered
    assert "&lt;x&amp;y&gt;" in rendered
    assert 'href="shad-tag:تست"' in rendered
    assert 'href="shad-mention:@alice"' in rendered

    # 2. DraftStore save/load & MediaCache bounded LRU pruning
    ds = DraftStore(tmp_path / "drafts.json")
    ds.save({"g1": {"text": "پیش‌نویس", "reply_to": "5"}, "g_empty": {"text": "   "}})
    loaded = ds.load()
    assert set(loaded.keys()) == {"g1"}
    assert loaded["g1"]["text"] == "پیش‌نویس"

    mc = MediaCache(tmp_path / "mc", max_bytes=1024 * 1024)
    p_av = mc.put("av1", b"a" * 300, "avatar")
    p_old = mc.put("f_old", b"b" * 700, "bin")
    time.sleep(0.02)
    p_new = mc.put("f_new", b"c" * 700, "bin")
    mc.prune(max_bytes=1200)
    assert p_av.exists()  # Avatars preserved first during eviction
    assert not p_old.exists()
    assert p_new.exists()

    # 3. Newly added Shad Web 4.4.26 client RPCs
    client = ShadClient(auth="abcdef0123456789abcdef0123456789", private_key_pem="dummy")
    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_call(method: str, inp: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        rpc_calls.append((method, inp))
        return {"ok": True}

    client.call = fake_call  # type: ignore[method-assign]
    client.terminate_session("sk1")
    client.terminate_other_sessions()
    client.set_setting({"show_my_last_online": "MyContacts"})
    client.get_contacts(start_id="c1")
    client.add_address_book("Ali", "Rezaei", "989121112233")
    client.delete_contact("u2")
    client.get_avatars("u1")
    client.upload_avatar("u1", "t1", "m1")
    client.delete_avatar("u1", "av9")
    client.get_suggested_folders()
    client.add_folder("کار", include_chat_types=["Groups"])
    client.edit_folder("f1", name="دوستان")
    client.delete_folder("f1")
    client.get_my_sticker_sets()
    client.get_stickers_by_set_ids(["s1"])
    client.get_sticker_set_by_id("s1")
    client.get_trend_sticker_sets()
    client.search_stickers("سلام")
    client.get_stickers_by_emoji("😀")
    client.action_on_sticker_set("s1", "Add")
    client.send_sticker_message("g1", {"sticker_id": "st1"}, is_mute=True)
    client.get_my_gif_set()
    client.add_to_my_gif_set("g1", "45")
    client.send_gif_message("g1", {"file_id": "gf1", "access_hash_rec": "hr"}, caption="هی", is_mute=True)
    client.click_message_url("g1", "46", "https://web.shad.ir")
    client.send_message_api_call("b1", "47", "Start", aux_data={"button_id": "b"})

    assert ("getAvatars", {"object_guid": "u1"}) in rpc_calls
    assert ("terminateSession", {"session_key": "sk1"}) in rpc_calls
    assert ("terminateOtherSessions", {}) in rpc_calls
    assert ("setSetting", {"settings": {"show_my_last_online": "MyContacts"}, "update_parameters": ["show_my_last_online"]}) in rpc_calls
    assert ("addToMyGifSet", {"object_guid": "g1", "message_id": "45"}) in rpc_calls
    assert any(m == "sendMessage" and d.get("is_mute") is True and "sticker" in d for m, d in rpc_calls)


def test_file_inline_media_meta_and_fallbacks(tmp_path: Path, monkeypatch) -> None:
    import struct
    import wave

    from src import media_meta
    from src.models import file_inline_duration_seconds

    assert file_inline_duration_seconds({"time": 2500}) == 2.5
    assert file_inline_duration_seconds({"time": 0}) == 0.0
    assert file_inline_duration_seconds(None) == 0.0

    # Pure-Python OGG/Opus header + final granule page (2000 ms @ 48 kHz + 312 pre-skip)
    opus_head = b"OpusHead" + b"\x01\x01" + struct.pack("<HIh", 312, 48000, 0) + b"\x00"
    page1 = b"OggS\x00\x02" + struct.pack("<qIIIB", 0, 1, 0, 0, 1) + bytes([len(opus_head)]) + opus_head
    granule_2s = 312 + 96000
    page2 = b"OggS\x00\x04" + struct.pack("<qIIIB", granule_2s, 1, 1, 0, 1) + b"\x04\x00\x00\x00\x00"
    ogg_path = tmp_path / "voice.ogg"
    ogg_path.write_bytes(page1 + page2)
    assert media_meta._probe_ogg_duration_ms(ogg_path) == 2000

    wav_path = tmp_path / "clip.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 16000)  # 2 seconds
    assert media_meta._probe_wav_duration_ms(wav_path) == 2000

    # Minimal 2-frame animated GIF89a with 15cs (150ms) + 25cs (250ms) delays = 400ms
    gif_bytes = (
        b"GIF89a"
        + struct.pack("<HHBBB", 2, 2, 0x00, 0, 0)
        + b"\x21\xF9\x04\x04" + struct.pack("<HB", 15, 0) + b"\x00"
        + b"\x2C\x00\x00\x00\x00\x02\x00\x02\x00\x00\x02\x01\x01\x00"
        + b"\x21\xF9\x04\x04" + struct.pack("<HB", 25, 0) + b"\x00"
        + b"\x2C\x00\x00\x00\x00\x02\x00\x02\x00\x00\x02\x01\x01\x00"
        + b"\x3B"
    )
    gif_path = tmp_path / "anim.gif"
    gif_path.write_bytes(gif_bytes)
    assert media_meta._probe_gif_duration_ms(gif_path) == 400

    # Test ShadClient.send_file_message attaches Music time+music_performer & falls back cleanly
    client = ShadClient(auth="abcdef0123456789abcdef0123456789", private_key_pem="dummy")
    sent_models: list[dict[str, Any]] = []

    def fake_call(method: str, inp: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        if method == "sendMessage":
            sent_models.append(inp)
            return {"message_update": {"message_id": str(len(sent_models)), "message": {"file_inline": inp["file_inline"]}}}
        return {"ok": True}

    client.call = fake_call  # type: ignore[method-assign]
    client._upload_file_path = lambda p: {  # type: ignore[method-assign]
        "file_id": "f1",
        "dc_id": "1",
        "access_hash_rec": "rec1",
        "file_name": p.name,
        "size": p.stat().st_size,
        "mime": p.suffix.lstrip(".").lower() or "bin",
    }

    # Force pure-Python fallback cleanly for test determinism
    monkeypatch.setattr(media_meta, "_probe_gst", lambda _p: None)
    monkeypatch.setattr(media_meta, "_probe_ffprobe", lambda _p: None)

    client.send_file_message("u1", ogg_path)
    fi_ogg = sent_models[-1]["file_inline"]
    assert fi_ogg["type"] == "Music"
    assert fi_ogg["time"] == 2000
    assert fi_ogg["music_performer"] == ""

    client.send_file_message("u1", ogg_path, file_type="Voice")
    fi_voice = sent_models[-1]["file_inline"]
    assert fi_voice["type"] == "Voice"
    assert fi_voice["time"] == 2000
    assert "music_performer" not in fi_voice

    # Corrupt audio/video/gif/image files must downgrade to File rather than triggering INVALID_INPUT
    for bad_name in ("broken.ogg", "broken.mp4", "broken.gif", "broken.png"):
        bad_file = tmp_path / bad_name
        bad_file.write_bytes(b"corrupt-payload-bytes")
        client.send_file_message("u1", bad_file)
        assert sent_models[-1]["file_inline"]["type"] == "File"

    # Empty 0-byte file raises ShadApiError("INVALID_FILE") before upload
    empty_file = tmp_path / "empty.ogg"
    empty_file.write_bytes(b"")
    try:
        client.send_file_message("u1", empty_file)
        assert False, "Expected ShadApiError for empty file"
    except ShadApiError as exc:
        assert exc.status == "INVALID_FILE"


def test_dc_failover_refresh_and_socket_reconnect() -> None:
    import json as stdjson
    import requests as req_lib

    auth = "abcdef0123456789abcdef0123456789"
    client = ShadClient(
        auth=auth,
        dcs={
            "default_api_urls": ["https://dead1.shad.invalid", "https://dead2.shad.invalid"],
            "default_sockets": ["wss://dead-ws1.invalid:80", "wss://dead-ws2.invalid:80"],
            "storages": {"3": "https://dead-storage.invalid/GetFile.ashx"},
        },
    )

    attempted_urls: list[str] = []

    def fake_post(url: str, data=None, json=None, headers=None, timeout=None):  # type: ignore[no-untyped-def]
        attempted_urls.append(url)
        if "dead" in url:
            raise req_lib.ConnectTimeout("dead endpoint")
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = MagicMock()
        if url == "https://shgetdcmess.iranlms.ir":
            resp.json.return_value = {
                "status": "OK",
                "data": {
                    "default_api_urls": ["https://fresh-api.shad.test"],
                    "default_sockets": ["wss://fresh-ws.shad.test:80"],
                    "storages": {"3": "https://fresh-storage.shad.test/GetFile.ashx"},
                },
            }
            return resp
        if url == "https://fresh-api.shad.test":
            resp.json.return_value = {"data_enc": crypto.encrypt_aes_cbc({"status": "OK", "data": {"ok": True}}, auth)}
            return resp
        if url == "https://fresh-storage.shad.test/GetFile.ashx":
            resp.content = b"OK_BYTES"
            resp.headers = {"total_length": "8"}
            return resp
        raise AssertionError(f"Unexpected URL {url}")

    client._http.post = fake_post  # type: ignore[method-assign]
    out = client.call("getChats", {})
    assert out == {"ok": True}
    assert "https://shgetdcmess.iranlms.ir" in attempted_urls
    assert client.socket_urls() == ["wss://fresh-ws.shad.test:80"]

    dl = client.download_file(
        {
            "file_id": "1",
            "dc_id": 3,
            "access_hash_rec": "rec",
            "dc_url": "https://dead-inline-storage.invalid/GetFile.ashx",
            "size": 8,
        }
    )
    assert dl == b"OK_BYTES"

    # Socket frame handling: OK handshake and INVALID_AUTH rejection
    ws = ShadSocketClient(
        auth_provider=lambda: auth,
        urls_provider=client.socket_urls,
        on_push=lambda _p: None,
        on_status=lambda *_a: None,
    )
    assert ws._handle_frame(stdjson.dumps({"status": "OK", "status_det": "OK"}), auth) is True
    with pytest.raises(Exception):
        ws._handle_frame(stdjson.dumps({"status": "ERROR_ACTION", "status_det": "INVALID_AUTH"}), auth)


def test_download_file_fast_fails_on_dead_file_error3() -> None:
    auth = "abcdef0123456789abcdef0123456789"
    client = ShadClient(
        auth=auth,
        dcs={"storages": {"10001": "https://shadpubup1.iranlms.ir/GetFile.ashx"}},
    )
    calls: list[str] = []

    def fake_post(url: str, data=None, json=None, headers=None, timeout=None):  # type: ignore[no-untyped-def]
        calls.append(url)
        resp = MagicMock()
        resp.status_code = 500
        resp.text = "error3FalseFalse"
        return resp

    client._http.post = fake_post  # type: ignore[method-assign]
    with pytest.raises(ShadApiError) as exc_info:
        client.download_file({"file_id": "182387750", "dc_id": 10001, "access_hash_rec": "rec"})
    assert exc_info.value.status == "FAILED_GET_FILE"
    assert len(calls) == 1  # No redundant retries or getDCs refresh storm for dead files
