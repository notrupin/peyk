"""Real-time WebSocket push client for Shad (my.shad.ir)."""

from __future__ import annotations

import json
import threading
from typing import Any, Callable

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from . import crypto, i18n

SOCKET_PING_DELAY = 25.0
SOCKET_RETRY_DELAY = 5.0
SOCKET_OPEN_TIMEOUT = 5.0


class ShadSocketClient:
    """Background WebSocket listener for Shad real-time chat & message pushes."""

    def __init__(
        self,
        auth_provider: Callable[[], str | None],
        urls_provider: Callable[[], list[str]],
        on_push: Callable[[dict[str, Any]], None],
        on_status: Callable[[bool, str], None],
        on_refresh_dcs: Callable[[], None] | None = None,
        *,
        open_timeout: float = SOCKET_OPEN_TIMEOUT,
        retry_delay: float = SOCKET_RETRY_DELAY,
    ) -> None:
        self._auth_provider = auth_provider
        self._urls_provider = urls_provider
        self._on_push = on_push
        self._on_status = on_status
        self._on_refresh_dcs = on_refresh_dcs
        self._open_timeout = open_timeout
        self._retry_delay = retry_delay
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._ws_lock = threading.Lock()
        self._active_ws: Any = None
        self._thread: threading.Thread | None = None
        self._url_idx = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="shad-ws",
            daemon=True,
        )
        self._thread.start()

    def notify_urls_updated(self) -> None:
        """Reset failover index and wake any pending reconnect sleep so fresh DCs apply immediately."""
        self._url_idx = 0
        self._wake_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        with self._ws_lock:
            ws = self._active_ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def _next_url(self) -> str:
        urls = self._urls_provider()
        if not urls:
            return "wss://shsocket1.iranlms.ir:80"
        url = urls[self._url_idx % len(urls)]
        self._url_idx = (self._url_idx + 1) % len(urls)
        return url

    def _run_loop(self) -> None:
        consecutive_failures = 0
        while not self._stop_event.is_set():
            self._wake_event.clear()
            auth = self._auth_provider()
            if not auth:
                self._on_status(False, i18n.tr("ws_unauthenticated"))
                self._wake_event.wait(2.0)
                continue

            urls = self._urls_provider()
            url = self._next_url()
            self._on_status(False, i18n.tr("ws_connecting"))
            connected_ack = False
            try:
                with connect(
                    url,
                    open_timeout=self._open_timeout,
                    close_timeout=3,
                    ping_interval=25,
                    ping_timeout=20,
                    additional_headers={
                        "Origin": "https://my.shad.ir",
                        "User-Agent": (
                            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                        ),
                    },
                ) as ws:
                    with self._ws_lock:
                        self._active_ws = ws
                    handshake = {
                        "api_version": "5",
                        "auth": auth,
                        "data": "",
                        "method": "handShake",
                    }
                    ws.send(json.dumps(handshake))
                    self._on_status(True, i18n.tr("ws_connected"))

                    elapsed_since_ping = 0.0
                    while not self._stop_event.is_set():
                        try:
                            raw_msg = ws.recv(timeout=1.0)
                            elapsed_since_ping = 0.0
                            if self._handle_frame(raw_msg, auth):
                                connected_ack = True
                                consecutive_failures = 0
                        except TimeoutError:
                            elapsed_since_ping += 1.0
                            if elapsed_since_ping >= SOCKET_PING_DELAY:
                                ws.send("{}")
                                elapsed_since_ping = 0.0
            except (OSError, WebSocketException, ValueError) as exc:
                self._on_status(False, i18n.tr("ws_disconnected", detail=type(exc).__name__))
            except Exception as exc:
                self._on_status(False, i18n.tr("ws_error", detail=exc))
            finally:
                with self._ws_lock:
                    self._active_ws = None

            if self._stop_event.is_set():
                break

            if not connected_ack:
                consecutive_failures += 1
            else:
                consecutive_failures = 0

            pool_len = max(1, len(urls))
            if consecutive_failures >= pool_len:
                if self._on_refresh_dcs is not None:
                    try:
                        self._on_refresh_dcs()
                    except Exception:
                        pass
                consecutive_failures = 0
                self._url_idx = 0
                self._wake_event.wait(self._retry_delay)
            elif consecutive_failures > 0:
                self._wake_event.wait(0.2)
            else:
                self._wake_event.wait(self._retry_delay)

        self._on_status(False, i18n.tr("ws_stopped"))

    def _handle_frame(self, raw_msg: str | bytes, auth: str) -> bool:
        if isinstance(raw_msg, bytes):
            raw_msg = raw_msg.decode("utf-8", errors="replace")
        if not raw_msg or raw_msg == "{}":
            return True
        try:
            frame = json.loads(raw_msg)
        except ValueError:
            return False
        if not isinstance(frame, dict):
            return False

        if frame.get("status") == "OK":
            return True
        if frame.get("status") == "ERROR_ACTION" and frame.get("status_det") == "INVALID_AUTH":
            raise WebSocketException("INVALID_AUTH")

        if frame.get("type") == "messenger" and frame.get("data_enc"):
            try:
                decrypted = crypto.decrypt_aes_cbc(frame["data_enc"], auth)
                payload = json.loads(decrypted)
            except Exception:
                return False
            if isinstance(payload, dict):
                self._on_push(payload)
            return True
        return False
