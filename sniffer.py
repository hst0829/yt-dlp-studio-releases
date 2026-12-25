import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DOUYIN_PATTERN = re.compile(r"^https?://(?:www\.|m\.|v\.)?douyin\.com/", re.I)
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _load_cookies_for_host(cookies_file: str, target_host: str) -> list[dict]:
    """仅读取 Netscape cookies.txt 中匹配目标域名的 Cookie，用于注入临时嗅探浏览器。"""
    if not cookies_file or not Path(cookies_file).is_file():
        return []
    host = (target_host or "").lower()
    # 取主域名（如 www.douyin.com -> douyin.com）
    parts = host.split(".")
    root_domain = ".".join(parts[-2:]) if len(parts) >= 2 else host
    result: list[dict] = []
    try:
        for line in Path(cookies_file).read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line or line.startswith("#"):
                continue
            cols = line.split("\t")
            if len(cols) < 7:
                continue
            domain, _flag, path, secure, expires, name, value = cols[:7]
            dl = domain.lstrip(".").lower()
            if root_domain not in dl:
                continue
            cookie: dict = {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path or "/",
                "secure": secure.upper() == "TRUE",
            }
            try:
                exp = int(float(expires))
                if exp > 0:
                    cookie["expires"] = exp
            except ValueError:
                pass
            result.append(cookie)
            if len(result) >= 80:
                break
    except Exception:
        return []
    return result


def is_douyin_url(url: str) -> bool:
    return bool(DOUYIN_PATTERN.match((url or "").strip()))


def find_browser_exe() -> str | None:
    """优先查找本机 Chrome，其次 Edge。"""
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for p in candidates:
        if p.exists():
            return str(p)
    for name in ("chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _MiniWebSocket:
    """极简 RFC 6455 WebSocket 客户端（仅用于连接本地 127.0.0.1 DevTools 端口）。"""

    def __init__(self, ws_url: str, timeout: float = 5.0) -> None:
        parsed = urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket 握手失败")
            buf += chunk
        header, self._leftover = buf.split(b"\r\n\r\n", 1)
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if accept.encode("ascii") not in header:
            raise ConnectionError("WebSocket 握手校验失败")

    def _recv_exact(self, n: int) -> bytes:
        while len(self._leftover) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("WebSocket 连接已关闭")
            self._leftover += chunk
        out = self._leftover[:n]
        self._leftover = self._leftover[n:]
        return out

    def send_json(self, obj: dict) -> None:
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def recv_json(self, timeout: float = 0.8) -> dict | None:
        self._sock.settimeout(timeout)
        try:
            b1, b2 = self._recv_exact(2)
        except socket.timeout:
            return None
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask_key = self._recv_exact(4) if masked else b""
        data = self._recv_exact(length)
        if masked:
            data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))
        if opcode == 0x8:
            raise ConnectionError("WebSocket closed")
        if opcode == 0x9:
            # pong
            self._sock.sendall(b"\x8A\x80" + os.urandom(4))
            return None
        if opcode != 0x1:
            return None
        try:
            return json.loads(data.decode("utf-8", errors="ignore"))
        except Exception:
            return None

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
            return
        except Exception:
            pass
    try:
        proc.terminate()
    except Exception:
        pass


def _classify_media_url(url: str, mime: str) -> str | None:
    low = url.lower()
    low_mime = (mime or "").lower()
    if any(skip in low for skip in ("check_qrconnect", "favicon", "analytics", "sentry", "beacon", "log.", "douyinstatic.com")):
        return None
    if ".m3u8" in low or "mpegurl" in low_mime:
        return "hls"
    # 抖音 DASH 音频流虽然 mime 也是 video/mp4，但 URL 路径含 media-audio-
    if "media-audio" in low or "-audio-" in low or "mime_type=audio_" in low or low_mime.startswith("audio/"):
        return "audio"
    if "douyinvod" in low or "douyincdn" in low or "mime_type=video_mp4" in low:
        return "video"
    if low_mime.startswith("video/"):
        return "video"
    if re.search(r"\.mp4(?:$|\?)", low):
        return "video"
    return None


def sniff_media_urls(
    target_url: str,
    timeout_sec: float = 30.0,
    proxy: str = "",
    cookies_file: str = "",
) -> dict:
    """用临时隐藏 Chrome/Edge 加载页面并拦截真实视频/音频直链，完成后立即销毁进程。"""
    browser_exe = find_browser_exe()
    if not browser_exe:
        raise RuntimeError("未找到系统 Chrome 或 Edge，无法执行自动嗅探")

    port = _pick_free_port()
    user_data_dir = tempfile.mkdtemp(prefix="ytdlp_sniff_")
    args = [
        browser_exe,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        "--headless=new",
        f"--user-agent={BROWSER_UA}",
        "--disable-blink-features=AutomationControlled",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--autoplay-policy=no-user-gesture-required",
        "--mute-audio",
        "--window-size=1280,720",
        "about:blank",
    ]
    if proxy and (proxy.startswith("http://") or proxy.startswith("https://")):
        args.insert(-1, f"--proxy-server={proxy}")

    proc = subprocess.Popen(
        args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )
    ws = None
    found_videos: list[dict] = []
    found_audios: list[dict] = []
    found_hls: list[dict] = []
    seen: set[str] = set()
    page_title = ""

    try:
        # 等待 CDP 端口就绪
        ws_url = ""
        deadline_init = time.monotonic() + 8.0
        while time.monotonic() < deadline_init:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.5) as resp:
                    tabs = json.loads(resp.read().decode("utf-8", errors="ignore"))
                for tab in tabs:
                    if tab.get("type") == "page" and tab.get("webSocketDebuggerUrl"):
                        ws_url = tab["webSocketDebuggerUrl"]
                        break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.25)

        if not ws_url:
            raise RuntimeError("启动临时浏览器嗅探超时")

        ws = _MiniWebSocket(ws_url, timeout=5.0)
        ws.send_json({"id": 1, "method": "Network.enable"})
        ws.send_json({"id": 2, "method": "Page.enable"})
        # 仅按目标域名注入 cookies.txt（如 douyin.com），避免弹出登录拦截
        domain_cookies = _load_cookies_for_host(cookies_file, urlparse(target_url).netloc)
        if domain_cookies:
            ws.send_json({"id": 10, "method": "Network.setCookies", "params": {"cookies": domain_cookies}})
        ws.send_json({"id": 3, "method": "Page.navigate", "params": {"url": target_url}})

        deadline = time.monotonic() + timeout_sec
        found_at: float | None = None
        last_play_kick = 0.0
        while time.monotonic() < deadline:
            msg = ws.recv_json(timeout=0.5)
            now = time.monotonic()
            # 定期尝试触发页面内 video 元素静音自动播放
            if found_at is None and now - last_play_kick > 3.0:
                last_play_kick = now
                ws.send_json({
                    "id": 11,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": "document.querySelectorAll('video').forEach(v=>{try{v.muted=true;v.play();}catch(e){}});"
                    },
                })
            if not msg:
                # 找到视频后再多等 2.5s 确保捕获完整（如最高画质或音频流）
                if found_at is not None and now - found_at > 2.5:
                    break
                continue

            if msg.get("id") == 4 and msg.get("result"):
                val = (msg["result"].get("result") or {}).get("value")
                if isinstance(val, str) and val.strip():
                    page_title = val.strip()
                continue

            method = msg.get("method")
            params = msg.get("params") or {}
            if method == "Network.responseReceived":
                resp_obj = params.get("response") or {}
                r_url = str(resp_obj.get("url") or "")
                status = int(resp_obj.get("status") or 0)
                if status not in (200, 206) or not r_url or r_url in seen:
                    continue
                mime = str(resp_obj.get("mimeType") or "")
                kind = _classify_media_url(r_url, mime)
                if not kind:
                    continue
                seen.add(r_url)
                headers = resp_obj.get("headers") or {}
                content_len = 0
                for k, v in headers.items():
                    kl = str(k).lower()
                    if kl == "content-range" and "/" in str(v):
                        try:
                            content_len = int(str(v).split("/")[-1].strip())
                        except ValueError:
                            pass
                    elif kl == "content-length" and content_len == 0:
                        try:
                            content_len = int(str(v).strip())
                        except ValueError:
                            pass
                item = {
                    "url": r_url,
                    "kind": kind,
                    "status": status,
                    "mime": mime,
                    "size": content_len,
                    "host": urlparse(r_url).netloc,
                }
                if kind == "video":
                    found_videos.append(item)
                elif kind == "audio":
                    found_audios.append(item)
                else:
                    found_hls.append(item)
                if found_at is None:
                    found_at = time.monotonic()
                    ws.send_json({"id": 4, "method": "Runtime.evaluate", "params": {"expression": "document.title"}})

            elif method == "Page.loadEventFired":
                ws.send_json({"id": 4, "method": "Runtime.evaluate", "params": {"expression": "document.title"}})

        if not found_videos and not found_hls:
            raise RuntimeError("自动嗅探未捕获到视频流（页面可能需要登录验证或加载过慢）")

        found_videos.sort(key=lambda x: x["size"], reverse=True)
        found_audios.sort(key=lambda x: x["size"], reverse=True)
        parsed_origin = urlparse(target_url)
        referer = f"{parsed_origin.scheme}://{parsed_origin.netloc}/"
        return {
            "title": page_title or target_url,
            "referer": referer,
            "videos": found_videos,
            "audios": found_audios,
            "hls": found_hls,
        }
    finally:
        if ws:
            ws.close()
        _kill_tree(proc)
        try:
            shutil.rmtree(user_data_dir, ignore_errors=True)
        except Exception:
            pass
