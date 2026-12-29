from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import sys
import threading
import unittest
from pathlib import Path

from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.cookie_extractor import (
    CookieExtractLaunchError,
    _WS_GUID,
    _extract_netease_cookies_from_cdp,
    _wait_for_cdp_ws_url,
    extract_cookie_via_browser,
    extract_cookies_from_text,
    find_chromium_browsers,
)


def _ws_recv_client_text(sock: socket.socket) -> str:
    def _recv_exact(n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("closed")
            buf.extend(chunk)
        return bytes(buf)

    _b0, b1 = _recv_exact(2)
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if length == 126:
        (length,) = struct.unpack(">H", _recv_exact(2))
    elif length == 127:
        (length,) = struct.unpack(">Q", _recv_exact(8))
    mask_key = _recv_exact(4) if masked else b""
    payload = _recv_exact(length)
    if masked:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return payload.decode("utf-8")


def _ws_send_server_text(sock: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    header = bytearray([0x81])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack(">H", length))
    else:
        header.append(127)
        header.extend(struct.pack(">Q", length))
    sock.sendall(bytes(header) + payload)


class _FakeCdpServer:
    """Minimal local loopback HTTP `/json/version` + RFC 6455 CDP server."""

    def __init__(
        self,
        cookies: list[dict[str, str]],
        *,
        fail_storage_get_cookies: bool = False,
        serve_page_target: bool = False,
    ) -> None:
        self.cookies = cookies
        self.fail_storage_get_cookies = fail_storage_get_cookies
        self.serve_page_target = serve_page_target
        self.closed_via_cdp = False
        self.page_fallback_called = False
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self.port = int(self._sock.getsockname()[1])
        self._sock.listen(4)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except Exception:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            raw = bytearray()
            while b"\r\n\r\n" not in raw:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                raw.extend(chunk)
            header_part = raw[: raw.index(b"\r\n\r\n")].decode("latin1")
            lines = header_part.split("\r\n")
            req_line = lines[0]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if req_line.startswith("GET /json/version"):
                body = json.dumps(
                    {"webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/browser/fake"}
                ).encode("utf-8")
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
                conn.sendall(resp)
                return

            if req_line.startswith("GET /json/list"):
                targets = (
                    [
                        {
                            "type": "page",
                            "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/fake",
                        }
                    ]
                    if self.serve_page_target
                    else []
                )
                body = json.dumps(targets).encode("utf-8")
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
                conn.sendall(resp)
                return

            if headers.get("upgrade", "").lower() == "websocket":
                is_page = "/devtools/page/" in req_line
                key = headers["sec-websocket-key"]
                accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                while not self._stop.is_set():
                    msg = json.loads(_ws_recv_client_text(conn))
                    call_id = msg.get("id")
                    method = msg.get("method")
                    if method == "Storage.getCookies":
                        if self.fail_storage_get_cookies and not is_page:
                            _ws_send_server_text(
                                conn,
                                json.dumps({"id": call_id, "error": {"code": -32601, "message": "not found"}}),
                            )
                        else:
                            _ws_send_server_text(
                                conn,
                                json.dumps({"id": call_id, "result": {"cookies": self.cookies}}),
                            )
                    elif method == "Network.getAllCookies":
                        self.page_fallback_called = True
                        _ws_send_server_text(
                            conn,
                            json.dumps({"id": call_id, "result": {"cookies": self.cookies}}),
                        )
                    elif method == "Browser.close":
                        self.closed_via_cdp = True
                        _ws_send_server_text(conn, json.dumps({"id": call_id, "result": {}}))
                        return
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass


class TestExtractCookiesFromText(unittest.TestCase):
    def test_raw_cookie_header(self) -> None:
        u, c = extract_cookies_from_text("foo=1; MUSIC_U=token_abc_123; __csrf=csrf_xyz; bar=2")
        self.assertEqual((u, c), ("token_abc_123", "csrf_xyz"))

    def test_unix_curl_format(self) -> None:
        curl = (
            "curl 'https://music.163.com/weapi/w/nuser/account/get' "
            "-H 'cookie: _iuqxldmzr_=32; MUSIC_U=unix_u_val; __csrf=unix_csrf;' "
            "--compressed"
        )
        self.assertEqual(extract_cookies_from_text(curl), ("unix_u_val", "unix_csrf"))

    def test_windows_cmd_curl_format(self) -> None:
        curl = (
            'curl ^"https://music.163.com/^" '
            '-H ^"cookie: MUSIC_U=win_u_val^; __csrf=win_csrf^;^"'
        )
        self.assertEqual(extract_cookies_from_text(curl), ("win_u_val", "win_csrf"))

    def test_fetch_format(self) -> None:
        js = '''fetch("https://music.163.com/", {
  "headers": {
    "cookie": "NMTID=xxx; MUSIC_U=fetch_u_val; __csrf=fetch_csrf"
  },
  "method": "GET"
});'''
        self.assertEqual(extract_cookies_from_text(js), ("fetch_u_val", "fetch_csrf"))

    def test_cookie_editor_json_array(self) -> None:
        data = json.dumps(
            [
                {"name": "NMTID", "value": "ignore"},
                {"name": "MUSIC_U", "value": "json_u_val"},
                {"name": "__csrf", "value": "json_csrf"},
            ]
        )
        self.assertEqual(extract_cookies_from_text(data), ("json_u_val", "json_csrf"))

    def test_bare_music_u_token(self) -> None:
        bare = "a" * 96
        self.assertEqual(extract_cookies_from_text(bare), (bare, ""))

    def test_empty_or_unrelated_returns_empty(self) -> None:
        self.assertEqual(extract_cookies_from_text(""), ("", ""))
        self.assertEqual(extract_cookies_from_text("hello world"), ("", ""))


class TestBrowserDiscoveryAndCdpLoopback(unittest.TestCase):
    def test_find_chromium_browsers_returns_list(self) -> None:
        browsers = find_chromium_browsers()
        self.assertIsInstance(browsers, list)
        for cand in browsers:
            self.assertTrue(cand.path.is_file())

    def test_loopback_cdp_extracts_cookies_with_extended_frame_length(self) -> None:
        # Ensure JSON payload > 200 bytes to exercise RFC 6455 16-bit extended length (126)
        long_music_u = "M" * 160
        cookies = [
            {"domain": ".example.com", "name": "MUSIC_U", "value": "wrong_domain_cookie"},
            {"domain": ".music.163.com", "name": "NMTID", "value": "padding_" + "x" * 64},
            {"domain": ".music.163.com", "name": "MUSIC_U", "value": long_music_u},
            {"domain": "music.163.com", "name": "__csrf", "value": "csrf_from_cdp"},
        ]
        server = _FakeCdpServer(cookies)
        server.start()
        try:
            extracted = extract_cookie_via_browser(
                port=server.port,
                launch_browser=False,
                timeout_sec=10.0,
                poll_interval_sec=0.1,
            )
            self.assertEqual(extracted.music_u, long_music_u)
            self.assertEqual(extracted.csrf, "csrf_from_cdp")
            self.assertTrue(server.closed_via_cdp)
        finally:
            server.stop()

    def test_page_target_network_get_all_cookies_fallback(self) -> None:
        cookies = [
            {"domain": ".163.com", "name": "MUSIC_U", "value": "u_from_page_fallback"},
            {"domain": ".music.163.com", "name": "__csrf", "value": "csrf_from_page"},
        ]
        server = _FakeCdpServer(cookies, fail_storage_get_cookies=True, serve_page_target=True)
        server.start()
        try:
            extracted = extract_cookie_via_browser(
                port=server.port,
                launch_browser=False,
                timeout_sec=10.0,
                poll_interval_sec=0.1,
            )
            self.assertEqual(extracted.music_u, "u_from_page_fallback")
            self.assertEqual(extracted.csrf, "csrf_from_page")
            self.assertTrue(server.page_fallback_called)
        finally:
            server.stop()

    def test_premature_browser_exit_raises_launch_error(self) -> None:
        import time

        fake_proc = mock.Mock()
        fake_proc.poll.return_value = 0
        stop_ev = threading.Event()
        with self.assertRaises(CookieExtractLaunchError):
            _wait_for_cdp_ws_url(
                port=1,  # unused port
                proc=fake_proc,
                stop_event=stop_ev,
                deadline=time.monotonic() + 5.0,
            )

    def test_163_domain_fallback_only_when_music_163_missing(self) -> None:
        u, c = _extract_netease_cookies_from_cdp(
            [
                {"domain": ".163.com", "name": "MUSIC_U", "value": "parent_u"},
                {"domain": ".music.163.com", "name": "MUSIC_U", "value": "exact_u"},
                {"domain": ".163.com", "name": "__csrf", "value": "parent_csrf"},
            ]
        )
        self.assertEqual((u, c), ("exact_u", "parent_csrf"))


if __name__ == "__main__":
    unittest.main()
