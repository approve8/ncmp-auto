"""Zero-dependency Cookie extractor for NetEase Cloud Music.

Supports two ways to obtain `MUSIC_U` and `__csrf` without relying on NetEase's
heavily rate-limited simulated QR login API:
1. Dedicated browser login via local loopback Chrome DevTools Protocol (CDP)
   using the user's installed Microsoft Edge or Google Chrome with a fresh
   temporary profile (`--user-data-dir`), bypassing any system HTTP proxy.
2. Smart text/clipboard parsing covering raw `Cookie` headers, DevTools
   `Copy as cURL` (Unix / Windows cmd), `Copy as fetch`, Cookie-Editor JSON,
   and bare `MUSIC_U` tokens.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_NETEASE_LOGIN_URL = "https://music.163.com/"

_MUSIC_U_RE = re.compile(r"(?:^|[;\s,'\"`^])MUSIC_U\s*=\s*([^\s;'\"`^&,\r\n]+)")
_CSRF_RE = re.compile(r"(?:^|[;\s,'\"`^])__csrf\s*=\s*([^\s;'\"`^&,\r\n]+)")
_BARE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{64,}$")


class CookieExtractError(RuntimeError):
    """Base error for browser/clipboard Cookie extraction failures."""


class CookieExtractCancelled(CookieExtractError):
    """Raised when the user cancels or closes the login browser before completion."""


class CookieExtractTimeout(CookieExtractError):
    """Raised when browser login does not finish before the timeout expires."""


@dataclass(frozen=True)
class BrowserCandidate:
    name: str
    path: Path


@dataclass(frozen=True)
class ExtractedCookies:
    music_u: str
    csrf: str
    browser_name: str = ""


def _clean_token(value: str) -> str:
    return value.strip().strip("\"'`;,^")


def extract_cookies_from_text(text: str) -> tuple[str, str]:
    """Extract `(MUSIC_U, __csrf)` from common cookie export formats.

    Supported formats:
    - Cookie-Editor / EditThisCookie JSON array: `[{"name": "MUSIC_U", "value": "..."}]`
    - JSON object mapping: `{"MUSIC_U": "...", "__csrf": "..."}`
    - Raw `Cookie` header (`MUSIC_U=...; __csrf=...;`)
    - Browser DevTools `Copy as cURL` (Unix & Windows cmd `^"` escaping)
    - Browser DevTools `Copy as fetch`
    - Bare `MUSIC_U` token (single >=64-char token without `=` or `;`)
    """
    raw = (text or "").strip()
    if not raw:
        return "", ""

    music_u = ""
    csrf = ""

    # 1. Try JSON payload (Cookie-Editor array or dict)
    if raw[0] in "[{":
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, list):
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                val = str(item.get("value") or "").strip()
                if name == "MUSIC_U" and val:
                    music_u = val
                elif name == "__csrf" and val:
                    csrf = val
            if music_u or csrf:
                return music_u, csrf
        elif isinstance(parsed, dict):
            for key_u in ("MUSIC_U", "music_u"):
                if isinstance(parsed.get(key_u), str) and parsed[key_u].strip():
                    music_u = parsed[key_u].strip()
                    break
            for key_c in ("__csrf", "csrf"):
                if isinstance(parsed.get(key_c), str) and parsed[key_c].strip():
                    csrf = parsed[key_c].strip()
                    break
            if music_u or csrf:
                return music_u, csrf

    # 2. Unescape Windows cmd cURL carets/quotes and scan via regex
    normalized = raw.replace('^"', '"').replace("^;", ";").replace("^&", "&").replace("^^", "^")
    m_u = _MUSIC_U_RE.search(normalized)
    if m_u:
        music_u = _clean_token(m_u.group(1))
    m_c = _CSRF_RE.search(normalized)
    if m_c:
        csrf = _clean_token(m_c.group(1))
    if music_u or csrf:
        return music_u, csrf

    # 3. Bare single MUSIC_U token (no spaces, '=', or ';')
    if "=" not in raw and ";" not in raw and not any(ch.isspace() for ch in raw):
        if _BARE_TOKEN_RE.match(raw):
            return raw, ""

    return "", ""


def find_chromium_browsers() -> list[BrowserCandidate]:
    """Discover installed Chromium-based browsers (Edge / Chrome) on this machine."""
    candidates: list[BrowserCandidate] = []
    seen: set[str] = set()

    def _add(name: str, path_str: str | None) -> None:
        if not path_str:
            return
        path = Path(path_str)
        if not path.is_file():
            return
        norm = os.path.normcase(str(path.resolve()))
        if norm in seen:
            return
        seen.add(norm)
        candidates.append(BrowserCandidate(name=name, path=path))

    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    local = os.environ.get("LOCALAPPDATA", "")

    _add("Microsoft Edge", os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe"))
    _add("Microsoft Edge", os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe"))
    _add("Microsoft Edge", shutil.which("msedge"))

    _add("Google Chrome", os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe"))
    _add("Google Chrome", os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe"))
    if local:
        _add("Google Chrome", os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"))
    _add("Google Chrome", shutil.which("chrome") or shutil.which("google-chrome"))

    return candidates


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_get_json_no_proxy(port: int, path: str, timeout: float = 2.5) -> Any:
    """Query local loopback CDP HTTP endpoint directly without any system proxy."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}", "Connection": "close"})
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            raise CookieExtractError(f"CDP HTTP {resp.status} on {path}")
        return json.loads(body.decode("utf-8"))
    finally:
        conn.close()


class _LoopbackWebSocket:
    """Minimal stdlib RFC 6455 client restricted to local loopback CDP endpoints."""

    def __init__(self, ws_url: str, timeout: float = 5.0) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme != "ws":
            raise CookieExtractError(f"Unsupported CDP WebSocket scheme: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise CookieExtractError(f"Refusing non-loopback WebSocket host: {host}")
        port = parsed.port or 80
        resource = parsed.path or "/"
        if parsed.query:
            resource = f"{resource}?{parsed.query}"

        self._sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self._buf = bytearray()
        self._next_id = 1
        self._handshake(host, port, resource)

    def _handshake(self, host: str, port: int, resource: str) -> None:
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        req = (
            f"GET {resource} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        header_end = -1
        while header_end == -1:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise CookieExtractError("CDP WebSocket handshake closed prematurely")
            self._buf.extend(chunk)
            header_end = self._buf.find(b"\r\n\r\n")
            if len(self._buf) > 65536 and header_end == -1:
                raise CookieExtractError("CDP WebSocket handshake headers too large")

        header_bytes = bytes(self._buf[:header_end])
        del self._buf[: header_end + 4]

        lines = header_bytes.decode("latin1").split("\r\n")
        if not lines or " 101" not in lines[0]:
            raise CookieExtractError(f"CDP WebSocket upgrade failed: {lines[0] if lines else ''}")

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        accept = headers.get("sec-websocket-accept", "")
        if accept != expected_accept:
            raise CookieExtractError("CDP WebSocket Sec-WebSocket-Accept mismatch")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise CookieExtractError("CDP WebSocket connection closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        length = len(payload)
        mask_key = secrets.token_bytes(4)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", length))
        header.extend(mask_key)
        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        message_chunks: list[bytes] = []
        reading_fragment = False
        while True:
            b0, b1 = self._read_exact(2)
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            if length == 126:
                (length,) = struct.unpack(">H", self._read_exact(2))
            elif length == 127:
                (length,) = struct.unpack(">Q", self._read_exact(8))
            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(length)
            if masked:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # CLOSE
                raise CookieExtractError("CDP WebSocket closed by browser")
            if opcode == 0x9:  # PING
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # PONG
                continue
            if opcode == 0x1:  # TEXT
                message_chunks = [payload]
                if fin:
                    return payload.decode("utf-8")
                reading_fragment = True
            elif opcode == 0x0 and reading_fragment:  # CONTINUATION
                message_chunks.append(payload)
                if fin:
                    return b"".join(message_chunks).decode("utf-8")

    def cdp_call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        call_id = self._next_id
        self._next_id += 1
        req: dict[str, Any] = {"id": call_id, "method": method}
        if params:
            req["params"] = params
        self.send_text(json.dumps(req))
        while True:
            msg = json.loads(self.recv_text())
            if msg.get("id") == call_id:
                if "error" in msg:
                    raise CookieExtractError(f"CDP error for {method}: {msg['error']}")
                result = msg.get("result")
                return result if isinstance(result, dict) else {}

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass


def _extract_netease_cookies_from_cdp(cookies: list[dict[str, Any]]) -> tuple[str, str]:
    music_u = ""
    csrf = ""
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "").lower().lstrip(".")
        if domain != "music.163.com" and not domain.endswith(".music.163.com"):
            continue
        name = str(item.get("name") or "")
        value = str(item.get("value") or "")
        if name == "MUSIC_U" and value:
            music_u = value
        elif name == "__csrf" and value:
            csrf = value
    return music_u, csrf


def _wait_for_cdp_ws_url(
    port: int,
    proc: subprocess.Popen[Any],
    stop_event: threading.Event,
    deadline: float,
) -> str:
    while time.monotonic() < deadline:
        if stop_event.is_set():
            raise CookieExtractCancelled("已取消浏览器登录")
        if proc.poll() is not None:
            raise CookieExtractCancelled("登录浏览器已关闭")
        try:
            info = _http_get_json_no_proxy(port, "/json/version", timeout=1.5)
            ws_url = str(info.get("webSocketDebuggerUrl") or "") if isinstance(info, dict) else ""
            if ws_url:
                return ws_url
        except Exception:
            pass
        try:
            targets = _http_get_json_no_proxy(port, "/json/list", timeout=1.5)
            if isinstance(targets, list):
                for target in targets:
                    if isinstance(target, dict) and target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                        return str(target["webSocketDebuggerUrl"])
        except Exception:
            pass
        if stop_event.wait(0.35):
            raise CookieExtractCancelled("已取消浏览器登录")
    raise CookieExtractTimeout("等待浏览器调试端口就绪超时")


def _cleanup_browser(ws: _LoopbackWebSocket | None, proc: subprocess.Popen[Any] | None, profile_dir: str) -> None:
    if ws is not None:
        try:
            ws.cdp_call("Browser.close")
        except Exception:
            pass
        ws.close()
    if proc is not None and proc.poll() is None:
        try:
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    # Small retry loop because Windows browsers may briefly keep locks on exit
    for _ in range(5):
        if not os.path.exists(profile_dir):
            break
        try:
            shutil.rmtree(profile_dir, ignore_errors=False)
            break
        except Exception:
            time.sleep(0.25)
    else:
        shutil.rmtree(profile_dir, ignore_errors=True)


def extract_cookie_via_browser(
    browser: BrowserCandidate | None = None,
    *,
    login_url: str = _NETEASE_LOGIN_URL,
    timeout_sec: float = 180.0,
    stop_event: threading.Event | None = None,
    on_status: Callable[[str], None] | None = None,
    poll_interval_sec: float = 1.2,
    port: int | None = None,
    launch_browser: bool = True,
) -> ExtractedCookies:
    """Open a clean temporary browser window to `music.163.com` and auto-extract cookies via CDP."""
    stop = stop_event or threading.Event()
    chosen = browser
    if launch_browser and chosen is None:
        found = find_chromium_browsers()
        if not found:
            raise CookieExtractError("未检测到 Microsoft Edge 或 Google Chrome，请改用剪贴板/手动导入 Cookie。")
        chosen = found[0]

    cdp_port = port if port is not None else _pick_free_port()
    profile_dir = tempfile.mkdtemp(prefix="ncmp_login_")
    proc: subprocess.Popen[Any] | None = None
    ws: _LoopbackWebSocket | None = None
    deadline = time.monotonic() + max(10.0, float(timeout_sec))

    try:
        if launch_browser:
            assert chosen is not None
            if on_status:
                on_status(f"正在启动 {chosen.name} 登录窗口...")
            args = [
                str(chosen.path),
                f"--remote-debugging-port={cdp_port}",
                "--remote-allow-origins=*",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-default-apps",
                "--disable-extensions",
                "--window-size=1100,760",
                login_url,
            ]
            proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            ws_url = _wait_for_cdp_ws_url(cdp_port, proc, stop, min(deadline, time.monotonic() + 20.0))
        else:
            info = _http_get_json_no_proxy(cdp_port, "/json/version", timeout=3.0)
            ws_url = str(info.get("webSocketDebuggerUrl") or "") if isinstance(info, dict) else ""
            if not ws_url:
                raise CookieExtractError("未获取到 CDP webSocketDebuggerUrl")

        ws = _LoopbackWebSocket(ws_url, timeout=5.0)
        if on_status:
            on_status("请在打开的浏览器中正常登录网易云音乐，登录成功后将自动提取 Cookie...")

        grace_checked = False
        while time.monotonic() < deadline:
            if stop.is_set():
                raise CookieExtractCancelled("已取消浏览器登录")
            if proc is not None and proc.poll() is not None:
                raise CookieExtractCancelled("登录浏览器已关闭")

            try:
                result = ws.cdp_call("Storage.getCookies")
            except CookieExtractError:
                if proc is not None and proc.poll() is not None:
                    raise CookieExtractCancelled("登录浏览器已关闭")
                raise

            raw_cookies = result.get("cookies") if isinstance(result, dict) else []
            music_u, csrf = _extract_netease_cookies_from_cdp(raw_cookies if isinstance(raw_cookies, list) else [])
            if music_u:
                if csrf or grace_checked:
                    return ExtractedCookies(
                        music_u=music_u,
                        csrf=csrf,
                        browser_name=chosen.name if chosen else "Browser",
                    )
                grace_checked = True
                if on_status:
                    on_status("已检测到登录凭证 MUSIC_U，正在等待 __csrf...")
                if stop.wait(1.5):
                    raise CookieExtractCancelled("已取消浏览器登录")
                continue

            if stop.wait(poll_interval_sec):
                raise CookieExtractCancelled("已取消浏览器登录")

        raise CookieExtractTimeout("等待浏览器登录超时，请重试或改用剪贴板导入。")
    finally:
        _cleanup_browser(ws, proc, profile_dir)
