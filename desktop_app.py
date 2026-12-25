import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlparse

import webview
from sniffer import is_douyin_url, sniff_media_urls

APP_NAME = "yt-dlp Studio"
IS_FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR)).resolve()
PUBLIC_DIR = (RESOURCE_DIR / "public") if (RESOURCE_DIR / "public").exists() else (BASE_DIR / "public")
BIN_DIR = BASE_DIR / "bin"


def get_config_path() -> Path:
    if not IS_FROZEN and (BASE_DIR / "config.json").exists():
        return BASE_DIR / "config.json"
    appdata = os.environ.get("APPDATA")
    cfg_dir = (Path(appdata) if appdata else Path.home()) / APP_NAME
    return cfg_dir / "config.json"


CONFIG_PATH = get_config_path()
TASKS_PATH = CONFIG_PATH.parent / "tasks.json"


def get_system_downloads_dir() -> Path:
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")
                expanded = os.path.expandvars(str(val))
                if expanded:
                    return Path(expanded).resolve()
        except Exception:
            pass
    return (Path.home() / "Downloads").resolve()


DEFAULT_OUTPUT_DIR = get_system_downloads_dir()


def find_ytdlp_bin() -> str:
    bundled = BIN_DIR / "yt-dlp.exe"
    if bundled.exists():
        return str(bundled.resolve())
    workspace_bin = (BASE_DIR.parent / "tools" / "yt-dlp" / "yt-dlp.exe").resolve()
    if workspace_bin.exists():
        return str(workspace_bin)
    found = shutil.which("yt-dlp")
    return found or "yt-dlp"


def find_ffmpeg_bin() -> str | None:
    bundled = BIN_DIR / "ffmpeg.exe"
    if bundled.exists():
        return str(bundled.resolve())
    return shutil.which("ffmpeg")


YTDLP_BIN = find_ytdlp_bin()

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
VALID_COOKIES = {"chrome", "edge", "firefox", "brave"}
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEILIAO_PATTERN = re.compile(r"^https?://(?:www\.|m\.)?heiliao\.com/archives/(\d+)", re.I)
BILIBILI_BV_PATTERN = re.compile(r"bilibili\.com/video/(BV[0-9A-Za-z]+)", re.I)


def extract_bilibili_season(url: str, proxy: str = "") -> dict | None:
    """查询 B站公开 API，若视频属于 ugc_season 合集（>=2 集）则返回合集标题与全部集数。"""
    m = BILIBILI_BV_PATTERN.search(url or "")
    if not m:
        return None
    bvid = m.group(1)
    api_url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    handlers = []
    if proxy and is_valid_http_url(proxy):
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(api_url, headers={"User-Agent": BROWSER_UA, "Referer": "https://www.bilibili.com/"})
    try:
        with opener.open(req, timeout=12) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
        data = payload.get("data") or {}
        ugc = data.get("ugc_season") or {}
        episodes: list[dict] = []
        for sec in ugc.get("sections") or []:
            for ep in sec.get("episodes") or []:
                ep_bv = ep.get("bvid")
                if ep_bv:
                    episodes.append({
                        "bvid": ep_bv,
                        "title": str(ep.get("title") or ep_bv),
                        "url": f"https://www.bilibili.com/video/{ep_bv}/",
                    })
        if len(episodes) > 1:
            return {
                "title": str(ugc.get("title") or data.get("title") or "B站合集"),
                "episodes": episodes,
            }
    except Exception:
        return None
    return None


def is_heiliao_url(url: str) -> bool:
    return bool(HEILIAO_PATTERN.match(url.strip()))


def extract_heiliao(url: str, proxy: str = "") -> dict:
    """提取 heiliao.com 文章页标题与去重后的真实 m3u8 列表（含 CDN 镜像去重）。"""
    m_id = HEILIAO_PATTERN.match(url.strip())
    article_id = m_id.group(1) if m_id else ""

    handlers = []
    if proxy and is_valid_http_url(proxy):
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": BROWSER_UA,
            "Referer": "https://heiliao.com/",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    with opener.open(req, timeout=20) as resp:
        raw_html = resp.read().decode("utf-8", errors="ignore")

    if re.search(r"cf-turnstile|Verify you are human|Just a moment", raw_html, re.I):
        raise RuntimeError("该页面触发了人机验证，请用浏览器扩展抓 m3u8 后粘贴下载")

    title = ""
    m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", raw_html, re.S | re.I)
    if m_h1:
        title = re.sub(r"<[^>]+>", "", html_lib.unescape(m_h1.group(1))).strip()
    if not title:
        m_title = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.S | re.I)
        if m_title:
            title = html_lib.unescape(m_title.group(1)).strip()
    title = re.sub(r"\s*[-–—|_]\s*黑料网.*$", "", title).strip() or f"heiliao_{article_id}"

    # 匹配 HTML 中转义 (\/) 与未转义 (/) 的 m3u8 链接
    candidates = re.findall(
        r"https?:\\/\\/[^\"'\s<>\\]+(?:\\/[^\"'\s<>\\]+)*\.m3u8(?:\?[^\"'\s<>\\]*)?",
        raw_html,
        re.I,
    )
    candidates += re.findall(
        r"https?://[^\"'\s<>]+\.m3u8(?:\?[^\"'\s<>]*)?",
        raw_html,
        re.I,
    )

    seen_keys: set[str] = set()
    videos: list[str] = []
    for raw_u in candidates:
        clean_u = raw_u.replace("\\/", "/").replace("&amp;", "&").strip()
        if not is_valid_http_url(clean_u):
            continue
        parsed = urlparse(clean_u)
        # 按视频文件名去重，过滤同一视频的多个 CDN 镜像域名
        dedup_key = Path(parsed.path).name.lower()
        if not dedup_key or dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        videos.append(clean_u)

    if not videos:
        raise RuntimeError("未在页面中检测到 m3u8 视频地址，请确认链接有效或使用猫抓复制 m3u8")

    return {
        "id": article_id,
        "title": title,
        "videos": videos,
        "webpageUrl": url,
    }


def extract_first_url(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    m = re.search(r"https?://[^\s\"'<>，。；、！\]）】]+", raw, re.I)
    if m:
        return m.group(0).rstrip(".,;:!?)]】")
    return raw


def is_valid_http_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def format_duration(seconds) -> str:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return ""
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_bytes(size) -> str:
    if not isinstance(size, (int, float)) or size <= 0:
        return ""
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(size)
    idx = 0
    while val >= 1024 and idx < len(units) - 1:
        val /= 1024
        idx += 1
    return f"{val:.0f} {units[idx]}" if val >= 100 else f"{val:.1f} {units[idx]}"


def load_config() -> dict:
    try:
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            output_dir = str(raw.get("outputDir") or "").strip() or str(DEFAULT_OUTPUT_DIR)
            proxy = str(raw.get("proxy") or "").strip()
            cookie_browser = str(raw.get("cookieBrowser") or "none")
            cookies_file = str(raw.get("cookiesFile") or "").strip()
            return {
                "outputDir": output_dir,
                "proxy": proxy,
                "cookieBrowser": cookie_browser,
                "cookiesFile": cookies_file,
            }
    except Exception:
        pass
    return {
        "outputDir": str(DEFAULT_OUTPUT_DIR),
        "proxy": "",
        "cookieBrowser": "none",
        "cookiesFile": "",
    }


def save_config(partial: dict) -> dict:
    data = {**load_config(), **partial}
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def find_node_runtime() -> str | None:
    bundled = BIN_DIR / "node.exe"
    if bundled.exists():
        return str(bundled.resolve())
    found = shutil.which("node")
    if found:
        return found
    fallback = Path(r"D:\software\nodejs\node.exe")
    return str(fallback) if fallback.exists() else None


def build_common_args(cookie_browser: str, proxy: str, cookies_file: str = "", url: str = "") -> list[str]:
    args = ["--encoding", "utf-8"]
    # 对抖音 CDN 视频直链自动补充 Referer 与 User-Agent，避免 403 Forbidden
    low_url = (url or "").lower()
    if any(k in low_url for k in ("douyinvod", "douyincdn", "mime_type=video_mp4", "mime_type=audio_")):
        args.extend(["--referer", "https://www.douyin.com/", "--user-agent", BROWSER_UA])
    ffmpeg_bin = find_ffmpeg_bin()
    if ffmpeg_bin:
        args.extend(["--ffmpeg-location", str(Path(ffmpeg_bin).parent)])
    node_bin = find_node_runtime()
    if node_bin:
        args.extend(["--js-runtimes", f"node:{node_bin}"])
    if cookies_file and Path(cookies_file).is_file():
        args.extend(["--cookies", str(Path(cookies_file).resolve())])
    elif cookie_browser in VALID_COOKIES:
        args.extend(["--cookies-from-browser", cookie_browser])
    if proxy and is_valid_http_url(proxy):
        args.extend(["--proxy", proxy])
    return args


class DesktopApi:
    """暴露给前端页面的本地桥接 API（不监听任何网络端口）。"""

    def __init__(self) -> None:
        self._window = None
        self._lock = threading.Lock()
        self._tasks: dict[str, dict] = {}
        self._procs: dict[str, subprocess.Popen] = {}
        self._version_cache: str | None = None
        self._sniff_cache: dict[str, dict] = {}
        self._load_tasks()

    def _save_tasks(self) -> None:
        try:
            with self._lock:
                items = sorted(self._tasks.values(), key=lambda x: x["createdAt"], reverse=True)[:50]
                data = []
                for t in items:
                    row = self._serialize_task(t)
                    row["_args"] = t.get("_args") or []
                    data.append(row)
            TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
            TASKS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_tasks(self) -> None:
        try:
            if not TASKS_PATH.exists():
                return
            raw = json.loads(TASKS_PATH.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, list):
                return
            loaded: dict[str, dict] = {}
            for item in raw:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                status = str(item.get("status") or "paused")
                if status in ("downloading", "merging"):
                    status = "paused"
                    logs = list(item.get("logs") or [])
                    logs.append("上次关闭时未完成，点击「继续下载」可断点续传")
                    item["logs"] = logs[-40:]
                item["status"] = status
                item["speed"] = ""
                item["eta"] = ""
                item["_cancelled"] = status == "cancelled"
                item["_paused"] = status == "paused"
                loaded[item["id"]] = item
            with self._lock:
                self._tasks = loaded
        except Exception:
            pass

    def bind_window(self, window) -> None:
        self._window = window

    def _emit_task(self, task: dict) -> None:
        if not self._window:
            return
        payload = self._serialize_task(task)
        js = f"window.__onDesktopTask && window.__onDesktopTask({json.dumps(payload, ensure_ascii=False)});"
        try:
            self._window.evaluate_js(js)
        except Exception:
            pass

    def _emit_snapshot(self) -> None:
        if not self._window:
            return
        with self._lock:
            items = sorted(self._tasks.values(), key=lambda x: x["createdAt"], reverse=True)
            payload = [self._serialize_task(t) for t in items]
        js = f"window.__onDesktopSnapshot && window.__onDesktopSnapshot({json.dumps(payload, ensure_ascii=False)});"
        try:
            self._window.evaluate_js(js)
        except Exception:
            pass

    @staticmethod
    def _serialize_task(task: dict) -> dict:
        return {
            "id": task["id"],
            "url": task["url"],
            "title": task["title"],
            "thumbnail": task["thumbnail"],
            "mode": task["mode"],
            "outputDir": task["outputDir"],
            "status": task["status"],
            "progress": task["progress"],
            "speed": task["speed"],
            "eta": task["eta"],
            "totalSize": task["totalSize"],
            "filename": task["filename"],
            "error": task["error"],
            "logs": task["logs"][-40:],
            "createdAt": task["createdAt"],
            "updatedAt": task["updatedAt"],
        }

    def _get_version(self, force: bool = False) -> str:
        if not force and self._version_cache:
            return self._version_cache
        try:
            proc = subprocess.run(
                [YTDLP_BIN, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=CREATE_NO_WINDOW,
            )
            ver = (proc.stdout or "").strip() or "未知"
            self._version_cache = ver
            return ver
        except Exception:
            return "未找到"

    def health(self) -> dict:
        cfg = load_config()
        return {
            "ok": True,
            "ytDlpBin": YTDLP_BIN,
            "ytDlpVersion": self._get_version(),
            "outputDir": cfg["outputDir"],
            "proxy": cfg["proxy"],
            "cookieBrowser": cfg["cookieBrowser"],
            "cookiesFile": cfg["cookiesFile"],
            "mode": "desktop",
        }

    def pick_cookies_file(self) -> dict:
        if not self._window:
            return {"cookiesFile": ""}
        result = self._window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("Cookie 文件 (*.txt)", "所有文件 (*.*)"),
        )
        if result and len(result) > 0:
            selected = str(result[0])
            save_config({"cookiesFile": selected})
            return {"cookiesFile": selected}
        return {"cookiesFile": load_config()["cookiesFile"]}

    def get_tasks(self) -> list[dict]:
        with self._lock:
            items = sorted(self._tasks.values(), key=lambda x: x["createdAt"], reverse=True)
            return [self._serialize_task(t) for t in items]

    def list_files(self) -> dict:
        cfg = load_config()
        out_dir = Path(cfg["outputDir"])
        files = []
        try:
            if out_dir.exists():
                entries = [
                    e for e in out_dir.iterdir()
                    if e.is_file() and not e.name.endswith((".part", ".ytdl"))
                ]
                entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                for p in entries[:20]:
                    st = p.stat()
                    files.append({
                        "name": p.name,
                        "size": format_bytes(st.st_size),
                        "mtime": int(st.st_mtime * 1000),
                    })
        except Exception:
            pass
        return {"outputDir": str(out_dir), "files": files}

    def inspect_url(self, payload: dict) -> dict:
        url = extract_first_url(str((payload or {}).get("url") or ""))
        if not is_valid_http_url(url):
            raise ValueError("请输入有效的 http/https 视频链接")

        cookie_browser = str(payload.get("cookieBrowser") or "none")
        cookies_file = str(payload.get("cookiesFile") or "").strip()
        proxy = str(payload.get("proxy") or "").strip()

        if is_heiliao_url(url):
            extracted = extract_heiliao(url, proxy=proxy)
            formats = [
                {
                    "id": f"hl_{idx}",
                    "ext": "mp4",
                    "resolution": f"视频 {idx}",
                    "height": 0,
                    "fps": 0,
                    "vcodec": "hls",
                    "acodec": "",
                    "hasVideo": True,
                    "hasAudio": True,
                    "sizeText": urlparse(vurl).netloc,
                    "note": vurl,
                    "tbr": 0,
                }
                for idx, vurl in enumerate(extracted["videos"], start=1)
            ]
            return {
                "id": extracted["id"],
                "title": extracted["title"],
                "uploader": "heiliao.com",
                "duration": f"共 {len(formats)} 段",
                "thumbnail": "",
                "webpageUrl": extracted["webpageUrl"],
                "extractor": "Heiliao",
                "isPlaylist": len(formats) > 1,
                "formats": formats,
            }

        if is_douyin_url(url):
            return self._inspect_via_sniffer(url, proxy=proxy, cookies_file=cookies_file, label="Douyin (自动嗅探)")

        args = [
            YTDLP_BIN,
            "--dump-single-json",
            "--no-warnings",
            "--no-playlist",
            *build_common_args(cookie_browser, proxy, cookies_file, url),
            url,
        ]
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("解析超时，请检查网络或代理设置")
        except Exception as exc:
            raise RuntimeError(f"无法启动 yt-dlp：{exc}")

        if proc.returncode != 0:
            lines = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
            err_msg = " ".join(lines[-2:]) or "解析失败"
            if "Unsupported URL" in err_msg:
                return self._inspect_via_sniffer(url, proxy=proxy, cookies_file=cookies_file, label="自动嗅探")
            raise RuntimeError(err_msg)

        info = json.loads(proc.stdout)
        raw_formats = info.get("formats") if isinstance(info.get("formats"), list) else []
        formats = []
        for f in raw_formats:
            if not isinstance(f, dict) or not f.get("format_id"):
                continue
            vcodec = f.get("vcodec") or "none"
            acodec = f.get("acodec") or "none"
            if vcodec == "none" and acodec == "none":
                continue
            has_video = vcodec != "none"
            has_audio = acodec != "none"
            height = f.get("height") or 0
            size = f.get("filesize") or f.get("filesize_approx") or 0
            formats.append({
                "id": str(f["format_id"]),
                "ext": str(f.get("ext") or ""),
                "resolution": (f"{height}p" if height else str(f.get("resolution") or "视频")) if has_video else "仅音频",
                "height": height,
                "fps": f.get("fps") or 0,
                "vcodec": str(vcodec).split(".")[0] if has_video else "",
                "acodec": str(acodec).split(".")[0] if has_audio else "",
                "hasVideo": has_video,
                "hasAudio": has_audio,
                "sizeText": format_bytes(size),
                "note": str(f.get("format_note") or ""),
                "tbr": f.get("tbr") or 0,
            })

        formats.sort(key=lambda x: (not x["hasVideo"], -x["height"], -(x["tbr"] or 0)))
        return {
            "id": str(info.get("id") or ""),
            "title": str(info.get("title") or "未命名视频"),
            "uploader": str(info.get("uploader") or info.get("channel") or ""),
            "duration": format_duration(info.get("duration")),
            "thumbnail": str(info.get("thumbnail") or ""),
            "webpageUrl": str(info.get("webpage_url") or url),
            "extractor": str(info.get("extractor_key") or info.get("extractor") or ""),
            "isPlaylist": info.get("_type") == "playlist",
            "formats": formats[:40],
        }

    def _inspect_via_sniffer(
        self,
        url: str,
        proxy: str = "",
        cookies_file: str = "",
        label: str = "自动嗅探",
    ) -> dict:
        sniffed = sniff_media_urls(url, timeout_sec=30.0, proxy=proxy, cookies_file=cookies_file)
        self._sniff_cache[url] = {"data": sniffed, "ts": time.monotonic()}
        items = sniffed["videos"] + sniffed["hls"]
        has_separate_audio = bool(sniffed["videos"] and sniffed["audios"])
        formats = [
            {
                "id": f"sn_{idx}",
                "ext": "mp4",
                "resolution": "HLS 流" if it["kind"] == "hls" else ("高清视频（自动合音）" if has_separate_audio and idx == 1 else "视频流"),
                "height": 0,
                "fps": 0,
                "vcodec": "h264+aac" if has_separate_audio and idx == 1 else it["kind"],
                "acodec": "",
                "hasVideo": True,
                "hasAudio": True,
                "sizeText": format_bytes(it["size"]) or it["host"],
                "note": it["url"],
                "tbr": 0,
            }
            for idx, it in enumerate(items[:10], start=1)
        ]
        clean_title = re.sub(r"\s*[-–—|_]\s*抖音.*$", "", sniffed["title"]).strip() or url
        return {
            "id": "",
            "title": clean_title,
            "uploader": urlparse(url).netloc,
            "duration": "音视频分离（下载自动合并）" if has_separate_audio else f"捕获 {len(items)} 条流",
            "thumbnail": "",
            "webpageUrl": url,
            "extractor": label,
            "isPlaylist": False,
            "formats": formats,
        }

    def start_download(self, payload: dict) -> dict:
        payload = payload or {}
        url = extract_first_url(str(payload.get("url") or ""))
        if not is_valid_http_url(url):
            raise ValueError("请输入有效的 http/https 视频链接")

        cfg = load_config()
        target_dir = Path(str(payload.get("outputDir") or cfg["outputDir"] or DEFAULT_OUTPUT_DIR)).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        cookie_browser = str(payload.get("cookieBrowser") or "none")
        cookies_file = str(payload.get("cookiesFile") or "").strip()
        proxy = str(payload.get("proxy") or "").strip()
        save_config({
            "outputDir": str(target_dir),
            "proxy": proxy,
            "cookieBrowser": cookie_browser,
            "cookiesFile": cookies_file,
        })

        mode = str(payload.get("mode") or "best")
        format_id = str(payload.get("formatId") or "").strip()
        subtitles = bool(payload.get("subtitles"))
        playlist = bool(payload.get("playlist"))

        # heiliao.com 专用解析：提取真实 m3u8 地址并带 Referer 下载
        if is_heiliao_url(url):
            extracted = extract_heiliao(url, proxy=proxy)
            videos = extracted["videos"]
            chosen_indices = list(range(len(videos))) if playlist else [0]
            if mode == "custom" and format_id.lower().startswith("hl_"):
                try:
                    idx = int(format_id.split("_", 1)[1]) - 1
                    if 0 <= idx < len(videos):
                        chosen_indices = [idx]
                except ValueError:
                    pass

            last_task = None
            for i in chosen_indices:
                vurl = videos[i]
                safe_title = re.sub(r'[\\/:*?"<>|]+', "_", extracted["title"]).strip(" ._")
                suffix = f"_{i + 1}" if len(videos) > 1 else ""
                out_name = f"{safe_title}{suffix} [{extracted['id']}].%(ext)s"
                task_title = f"{extracted['title']}{suffix}"
                last_task = self._spawn_single_download(
                    url=vurl,
                    title=task_title,
                    thumbnail="",
                    mode="best",
                    format_id="",
                    target_dir=target_dir,
                    cookie_browser="none",
                    cookies_file="",
                    proxy=proxy,
                    subtitles=False,
                    playlist=False,
                    output_template=out_name,
                    extra_args=[
                        "--referer", "https://heiliao.com/",
                        "--user-agent", BROWSER_UA,
                    ],
                )
            return last_task

        # B站合集（ugc_season）展开：开启「下载整个播放列表」时，粘贴合集内任意一集 BV 即可全部加入队列
        if playlist and BILIBILI_BV_PATTERN.search(url):
            season = extract_bilibili_season(url, proxy=proxy)
            if season:
                last_task = None
                for idx, ep in enumerate(season["episodes"], start=1):
                    last_task = self._spawn_single_download(
                        url=ep["url"],
                        title=f"[{idx}/{len(season['episodes'])}] {ep['title']}",
                        thumbnail="",
                        mode=mode,
                        format_id=format_id,
                        target_dir=target_dir,
                        cookie_browser=cookie_browser,
                        cookies_file=cookies_file,
                        proxy=proxy,
                        subtitles=subtitles,
                        playlist=False,
                    )
                if last_task:
                    return last_task

        # 抖音链接直接启动自动嗅探下载（跳过必然 403 的默认抖音接口）
        if is_douyin_url(url):
            return self._start_sniff_download(
                url=url,
                title=str(payload.get("title") or "抖音视频"),
                target_dir=target_dir,
                proxy=proxy,
                cookies_file=cookies_file,
                format_id=format_id if mode == "custom" else "",
            )

        return self._spawn_single_download(
            url=url,
            title=str(payload.get("title") or url),
            thumbnail=str(payload.get("thumbnail") or ""),
            mode=mode,
            format_id=format_id,
            target_dir=target_dir,
            cookie_browser=cookie_browser,
            cookies_file=cookies_file,
            proxy=proxy,
            subtitles=subtitles,
            playlist=playlist,
        )

    def _spawn_single_download(
        self,
        *,
        url: str,
        title: str,
        thumbnail: str,
        mode: str,
        format_id: str,
        target_dir: Path,
        cookie_browser: str,
        cookies_file: str,
        proxy: str,
        subtitles: bool,
        playlist: bool,
        output_template: str = "%(title)s [%(id)s].%(ext)s",
        extra_args: list[str] | None = None,
    ) -> dict:
        task_id = uuid.uuid4().hex[:8]
        now_ms = int(time.time() * 1000)
        task = {
            "id": task_id,
            "url": url,
            "title": title,
            "thumbnail": thumbnail,
            "mode": mode,
            "outputDir": str(target_dir),
            "status": "downloading",
            "progress": 0.0,
            "speed": "",
            "eta": "",
            "totalSize": "",
            "filename": "",
            "error": "",
            "logs": [f"开始下载 → {target_dir}"],
            "createdAt": now_ms,
            "updatedAt": now_ms,
            "_cancelled": False,
            "_paused": False,
        }

        args = [
            YTDLP_BIN,
            "--newline",
            "--continue",
            "--part",
            "--trim-filenames", "120",
            "--retries", "10",
            "--fragment-retries", "10",
            "--file-access-retries", "5",
            "--retry-sleep", "linear=1::2",
            "--progress-template",
            "download:PROGRESS|%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s|%(progress._total_bytes_str)s",
            "--no-color",
            "-P",
            str(target_dir),
            "-o",
            output_template,
            *build_common_args(cookie_browser, proxy, cookies_file, url),
        ]
        if extra_args:
            args.extend(extra_args)
        if playlist:
            args.append("--yes-playlist")
        else:
            args.append("--no-playlist")

        if mode == "audio":
            args.extend(["-x", "--audio-format", "mp3", "--audio-quality", "0"])
        elif mode == "1080p":
            args.extend(["-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b", "--merge-output-format", "mp4"])
        elif mode == "720p":
            args.extend(["-f", "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]/b", "--merge-output-format", "mp4"])
        elif mode == "custom" and format_id:
            args.extend(["-f", format_id, "--merge-output-format", "mp4"])
        else:
            args.extend(["--merge-output-format", "mp4"])

        if subtitles:
            args.extend(["--write-subs", "--write-auto-subs", "--sub-langs", "zh.*,ai-zh.*,en.*,ai-en.*", "--convert-subs", "srt"])

        args.append(url)

        task["_args"] = args
        with self._lock:
            self._tasks[task_id] = task
        self._save_tasks()

        thread = threading.Thread(target=self._run_download, args=(task_id, args), daemon=True)
        thread.start()
        return self._serialize_task(task)

    def _start_sniff_download(
        self,
        *,
        url: str,
        title: str,
        target_dir: Path,
        proxy: str,
        cookies_file: str = "",
        format_id: str = "",
    ) -> dict:
        task_id = uuid.uuid4().hex[:8]
        now_ms = int(time.time() * 1000)
        task = {
            "id": task_id,
            "url": url,
            "title": title,
            "thumbnail": "",
            "mode": "best",
            "outputDir": str(target_dir),
            "status": "downloading",
            "progress": 0.0,
            "speed": "",
            "eta": "",
            "totalSize": "",
            "filename": "",
            "error": "",
            "logs": ["正在启动临时浏览器自动嗅探真实视频流…"],
            "createdAt": now_ms,
            "updatedAt": now_ms,
            "_cancelled": False,
            "_paused": False,
        }
        with self._lock:
            self._tasks[task_id] = task
        self._save_tasks()

        def worker() -> None:
            try:
                cached = self._sniff_cache.get(url)
                if cached and time.monotonic() - cached["ts"] < 180:
                    sniffed = cached["data"]
                    self._append_log(task, "复用刚才解析的视频流，立即开始下载…")
                else:
                    sniffed = sniff_media_urls(url, timeout_sec=30.0, proxy=proxy, cookies_file=cookies_file)
                    self._sniff_cache[url] = {"data": sniffed, "ts": time.monotonic()}
                if task.get("_cancelled") or task.get("_paused"):
                    return
                items = sniffed["videos"] + sniffed["hls"]
                chosen_idx = 0
                if format_id.lower().startswith("sn_"):
                    try:
                        idx = int(format_id.split("_", 1)[1]) - 1
                        if 0 <= idx < len(items):
                            chosen_idx = idx
                    except ValueError:
                        pass
                media = items[chosen_idx]
                media_url = media["url"]
                audio_url = sniffed["audios"][0]["url"] if (media["kind"] == "video" and sniffed["audios"]) else ""
                clean_title = re.sub(r"\s*[-–—|_]\s*抖音.*$", "", sniffed["title"]).strip() or title
                clean_title = re.sub(r'[\\/:*?"<>|]+', "_", clean_title).strip(" ._")[:80] or f"douyin_{task_id}"
                task["title"] = clean_title

                # 若检测到音视频分离流（如抖音 media-video + media-audio），自动分别下载并用 ffmpeg 无损合并
                if audio_url:
                    self._download_and_merge_pair(
                        task=task,
                        video_url=media_url,
                        audio_url=audio_url,
                        referer=sniffed["referer"],
                        target_dir=target_dir,
                        clean_title=clean_title,
                        proxy=proxy,
                    )
                    return

                self._append_log(task, f"已捕获视频流：{media['host']}（{format_bytes(media['size']) or '未知大小'}），开始下载…")

                args = [
                    YTDLP_BIN,
                    "--newline",
                    "--continue",
                    "--part",
                    "--trim-filenames", "120",
                    "--retries", "10",
                    "--fragment-retries", "10",
                    "--file-access-retries", "5",
                    "--retry-sleep", "linear=1::2",
                    "--progress-template",
                    "download:PROGRESS|%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s|%(progress._total_bytes_str)s",
                    "--no-color",
                    "--no-playlist",
                    "-P", str(target_dir),
                    "-o", f"{clean_title}.%(ext)s",
                    "--referer", sniffed["referer"],
                    "--user-agent", BROWSER_UA,
                    "--merge-output-format", "mp4",
                    *build_common_args("none", proxy, "", media_url),
                    media_url,
                ]
                task["_args"] = args
                self._save_tasks()
                self._emit_task(task)
                self._run_download(task_id, args)
            except Exception as exc:
                if task.get("_cancelled") or task.get("_paused"):
                    return
                task["status"] = "error"
                task["error"] = str(exc)
                self._append_log(task, f"自动嗅探失败：{exc}")
                task["updatedAt"] = int(time.time() * 1000)
                self._save_tasks()
                self._emit_task(task)

        threading.Thread(target=worker, daemon=True).start()
        return self._serialize_task(task)

    def _download_and_merge_pair(
        self,
        *,
        task: dict,
        video_url: str,
        audio_url: str,
        referer: str,
        target_dir: Path,
        clean_title: str,
        proxy: str,
    ) -> None:
        task_id = task["id"]
        tmp_video = target_dir / f".{clean_title}_{task_id}_video.mp4"
        tmp_audio = target_dir / f".{clean_title}_{task_id}_audio.m4a"
        final_out = target_dir / f"{clean_title}.mp4"

        def run_step(step_url: str, out_path: Path, pct_base: float, pct_span: float, label: str) -> int:
            args = [
                YTDLP_BIN,
                "--newline",
                "--continue",
                "--part",
                "--retries", "10",
                "--fragment-retries", "10",
                "--progress-template",
                "download:PROGRESS|%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s|%(progress._total_bytes_str)s",
                "--no-color",
                "--no-playlist",
                "-o", str(out_path),
                "--referer", referer,
                "--user-agent", BROWSER_UA,
                *build_common_args("none", proxy, "", step_url),
                step_url,
            ]
            self._append_log(task, f"正在下载{label}…")
            proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
            with self._lock:
                self._procs[task_id] = proc
            last_emit = 0.0
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if task.get("_cancelled") or task.get("_paused"):
                    break
                line = raw_line.strip()
                if not line:
                    continue
                if line.startswith("PROGRESS|"):
                    parts = line.split("|")
                    try:
                        pct = float((parts[1] if len(parts) > 1 else "0").replace("%", "").strip())
                        task["progress"] = round(pct_base + (max(0.0, min(100.0, pct)) / 100.0) * pct_span, 1)
                    except ValueError:
                        pass
                    speed = (parts[2] if len(parts) > 2 else "").strip()
                    eta = (parts[3] if len(parts) > 3 else "").strip()
                    task["speed"] = speed if speed and speed != "NA" else ""
                    task["eta"] = eta if eta and eta != "NA" else ""
                else:
                    self._append_log(task, line)
                now = time.monotonic()
                if now - last_emit > 0.12:
                    last_emit = now
                    task["updatedAt"] = int(time.time() * 1000)
                    self._emit_task(task)
            code = proc.wait()
            with self._lock:
                self._procs.pop(task_id, None)
            return code

        code_v = run_step(video_url, tmp_video, 0.0, 80.0, "视频流")
        if task.get("_cancelled") or task.get("_paused"):
            self._save_tasks()
            self._emit_task(task)
            return
        if code_v != 0 or not tmp_video.exists():
            task["status"] = "error"
            task["error"] = "视频流下载失败，请重试"
            self._save_tasks()
            self._emit_task(task)
            return

        code_a = run_step(audio_url, tmp_audio, 80.0, 15.0, "音频流")
        if task.get("_cancelled") or task.get("_paused"):
            self._save_tasks()
            self._emit_task(task)
            return
        if code_a != 0 or not tmp_audio.exists():
            task["status"] = "error"
            task["error"] = "音频流下载失败，请重试"
            self._save_tasks()
            self._emit_task(task)
            return

        ffmpeg_bin = find_ffmpeg_bin()
        if not ffmpeg_bin:
            task["status"] = "error"
            task["error"] = "未找到 ffmpeg，无法合并音视频"
            self._save_tasks()
            self._emit_task(task)
            return

        task["status"] = "merging"
        task["speed"] = ""
        task["eta"] = ""
        task["progress"] = 96.0
        self._append_log(task, "正在使用 ffmpeg 无损合并音视频…")
        task["updatedAt"] = int(time.time() * 1000)
        self._emit_task(task)

        merge_proc = subprocess.run(
            [
                ffmpeg_bin, "-y",
                "-i", str(tmp_video),
                "-i", str(tmp_audio),
                "-c", "copy",
                "-movflags", "+faststart",
                str(final_out),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        if merge_proc.returncode == 0 and final_out.exists():
            for p in (tmp_video, tmp_audio):
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            task["filename"] = final_out.name
            task["status"] = "completed"
            task["progress"] = 100.0
            self._append_log(task, f"音视频合并完成：{final_out.name}")
        else:
            task["status"] = "error"
            task["error"] = "ffmpeg 合并失败：" + (merge_proc.stderr or "")[-200:]
        task["updatedAt"] = int(time.time() * 1000)
        self._save_tasks()
        self._emit_task(task)

    @staticmethod
    def _append_log(task: dict, line: str) -> None:
        cleaned = line.strip()
        if not cleaned:
            return
        task["logs"].append(cleaned)
        if len(task["logs"]) > 120:
            del task["logs"][0]

    def _parse_line(self, task: dict, line: str) -> bool:
        if line.startswith("PROGRESS|"):
            parts = line.split("|")
            pct_str = (parts[1] if len(parts) > 1 else "").replace("%", "").strip()
            try:
                pct = float(pct_str)
                task["progress"] = max(0.0, min(100.0, pct))
            except ValueError:
                pass
            speed = (parts[2] if len(parts) > 2 else "").strip()
            eta = (parts[3] if len(parts) > 3 else "").strip()
            total = (parts[4] if len(parts) > 4 else "").strip()
            task["speed"] = speed if speed and speed != "NA" else ""
            task["eta"] = eta if eta and eta != "NA" else ""
            if total and total != "NA":
                task["totalSize"] = total
            task["status"] = "downloading"
            return True

        m = re.search(r"\[download\]\s+([\d.]+)%(?:\s+of\s+~?([\d.]+\s*\w+))?(?:\s+at\s+(\S+))?(?:\s+ETA\s+(\S+))?", line)
        if m:
            task["progress"] = max(0.0, min(100.0, float(m.group(1))))
            if m.group(2):
                task["totalSize"] = m.group(2)
            if m.group(3):
                task["speed"] = m.group(3)
            if m.group(4):
                task["eta"] = m.group(4)
            task["status"] = "downloading"
            return True

        if "[Merger]" in line or "[ExtractAudio]" in line or "Merging formats into" in line:
            task["status"] = "merging"
            task["speed"] = ""
            task["eta"] = ""
            fm = re.search(r'Merging formats into "(.+)"', line)
            if fm:
                task["filename"] = Path(fm.group(1)).name
            return True

        dm = re.search(r"\[download\] Destination:\s+(.+)", line)
        if dm:
            task["filename"] = Path(dm.group(1).strip()).name
            return True

        am = re.search(r"\[download\]\s+(.+)\s+has already been downloaded", line)
        if am:
            task["filename"] = Path(am.group(1).strip()).name
            task["progress"] = 100.0
            return True

        if line.startswith("[download] 100%"):
            task["progress"] = 100.0
            return True

        return False

    def _run_download(self, task_id: str, args: list[str]) -> None:
        task = self._tasks.get(task_id)
        if not task:
            return
        try:
            proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
            with self._lock:
                self._procs[task_id] = proc
        except Exception as exc:
            task["status"] = "error"
            task["error"] = f"启动下载失败：{exc}"
            self._append_log(task, task["error"])
            task["updatedAt"] = int(time.time() * 1000)
            self._emit_task(task)
            return

        last_emit = 0.0
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if task.get("_cancelled") or task.get("_paused"):
                break
            line = raw_line.strip()
            if not line:
                continue
            if not self._parse_line(task, line):
                self._append_log(task, line)
            now = time.monotonic()
            if now - last_emit > 0.12 and not task.get("_cancelled") and not task.get("_paused"):
                last_emit = now
                task["updatedAt"] = int(time.time() * 1000)
                self._emit_task(task)

        code = proc.wait()
        with self._lock:
            self._procs.pop(task_id, None)

        if task.get("_paused") or task["status"] == "paused":
            task["status"] = "paused"
            task["speed"] = ""
            task["eta"] = ""
            task["updatedAt"] = int(time.time() * 1000)
            self._save_tasks()
            self._emit_task(task)
            return

        if task.get("_cancelled") or task["status"] == "cancelled":
            task["status"] = "cancelled"
            task["speed"] = ""
            task["eta"] = ""
            task["updatedAt"] = int(time.time() * 1000)
            self._save_tasks()
            self._emit_task(task)
            return

        if code == 0:
            task["status"] = "completed"
            task["progress"] = 100.0
            task["speed"] = ""
            task["eta"] = ""
            self._append_log(task, "下载并处理完成")
        else:
            task["status"] = "error"
            task["error"] = " ".join(task["logs"][-2:]) or f"进程退出码 {code}"
            self._append_log(task, f"任务失败（退出码 {code}）")

        task["updatedAt"] = int(time.time() * 1000)
        self._save_tasks()
        self._emit_task(task)

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen) -> None:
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

    def pause_task(self, task_id: str) -> dict:
        with self._lock:
            task = self._tasks.get(task_id)
            proc = self._procs.get(task_id)
        if not task:
            raise ValueError("任务不存在")
        task["_paused"] = True
        task["status"] = "paused"
        task["speed"] = ""
        task["eta"] = ""
        self._append_log(task, "已暂停下载（已保留 .part 断点文件）")
        if proc:
            self._kill_process_tree(proc)
        task["updatedAt"] = int(time.time() * 1000)
        self._save_tasks()
        self._emit_task(task)
        return {"ok": True}

    def cancel_task(self, task_id: str) -> dict:
        with self._lock:
            task = self._tasks.get(task_id)
            proc = self._procs.get(task_id)
        if not task:
            raise ValueError("任务不存在")
        task["_paused"] = False
        task["_cancelled"] = True
        task["status"] = "cancelled"
        task["speed"] = ""
        task["eta"] = ""
        self._append_log(task, "已手动取消任务")
        if proc:
            self._kill_process_tree(proc)
        task["updatedAt"] = int(time.time() * 1000)
        self._save_tasks()
        self._emit_task(task)
        return {"ok": True}

    def retry_task(self, task_id: str) -> dict:
        with self._lock:
            task = self._tasks.get(task_id)
            running = self._procs.get(task_id)
        if not task:
            raise ValueError("任务不存在")
        if running and running.poll() is None:
            return self._serialize_task(task)
        args = task.get("_args")
        if not args:
            raise ValueError("无法找到原任务参数，请重新粘贴链接下载")
        task["_paused"] = False
        task["_cancelled"] = False
        task["status"] = "downloading"
        task["error"] = ""
        task["speed"] = ""
        task["eta"] = ""
        self._append_log(task, "从断点继续下载…")
        task["updatedAt"] = int(time.time() * 1000)
        self._save_tasks()
        self._emit_task(task)
        thread = threading.Thread(target=self._run_download, args=(task_id, args), daemon=True)
        thread.start()
        return self._serialize_task(task)

    def _start_sniff_download(
        self,
        *,
        url: str,
        title: str,
        target_dir: Path,
        proxy: str,
        cookies_file: str = "",
        format_id: str = "",
    ) -> dict:
        task_id = uuid.uuid4().hex[:8]
        now_ms = int(time.time() * 1000)
        task = {
            "id": task_id,
            "url": url,
            "title": title,
            "thumbnail": "",
            "mode": "best",
            "outputDir": str(target_dir),
            "status": "downloading",
            "progress": 0.0,
            "speed": "",
            "eta": "",
            "totalSize": "",
            "filename": "",
            "error": "",
            "logs": ["正在启动临时浏览器自动嗅探真实视频流…"],
            "createdAt": now_ms,
            "updatedAt": now_ms,
            "_cancelled": False,
            "_paused": False,
        }
        with self._lock:
            self._tasks[task_id] = task
        self._save_tasks()

        def worker() -> None:
            try:
                cached = self._sniff_cache.get(url)
                if cached and time.monotonic() - cached["ts"] < 180:
                    sniffed = cached["data"]
                    self._append_log(task, "复用刚才解析的视频流，立即开始下载…")
                else:
                    sniffed = sniff_media_urls(url, timeout_sec=30.0, proxy=proxy, cookies_file=cookies_file)
                    self._sniff_cache[url] = {"data": sniffed, "ts": time.monotonic()}
                if task.get("_cancelled") or task.get("_paused"):
                    return
                items = sniffed["videos"] + sniffed["hls"]
                chosen_idx = 0
                if format_id.lower().startswith("sn_"):
                    try:
                        idx = int(format_id.split("_", 1)[1]) - 1
                        if 0 <= idx < len(items):
                            chosen_idx = idx
                    except ValueError:
                        pass
                media = items[chosen_idx]
                media_url = media["url"]
                audio_url = sniffed["audios"][0]["url"] if (media["kind"] == "video" and sniffed["audios"]) else ""
                clean_title = re.sub(r"\s*[-–—|_]\s*抖音.*$", "", sniffed["title"]).strip() or title
                clean_title = re.sub(r'[\\/:*?"<>|]+', "_", clean_title).strip(" ._")[:80] or f"douyin_{task_id}"
                task["title"] = clean_title

                # 若检测到音视频分离流（如抖音 media-video + media-audio），自动分别下载并用 ffmpeg 无损合并
                if audio_url:
                    self._download_and_merge_pair(
                        task=task,
                        video_url=media_url,
                        audio_url=audio_url,
                        referer=sniffed["referer"],
                        target_dir=target_dir,
                        clean_title=clean_title,
                        proxy=proxy,
                    )
                    return

                self._append_log(task, f"已捕获视频流：{media['host']}（{format_bytes(media['size']) or '未知大小'}），开始下载…")

                args = [
                    YTDLP_BIN,
                    "--newline",
                    "--continue",
                    "--part",
                    "--trim-filenames", "120",
                    "--retries", "10",
                    "--fragment-retries", "10",
                    "--file-access-retries", "5",
                    "--retry-sleep", "linear=1::2",
                    "--progress-template",
                    "download:PROGRESS|%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s|%(progress._total_bytes_str)s",
                    "--no-color",
                    "--no-playlist",
                    "-P", str(target_dir),
                    "-o", f"{clean_title}.%(ext)s",
                    "--referer", sniffed["referer"],
                    "--user-agent", BROWSER_UA,
                    "--merge-output-format", "mp4",
                    *build_common_args("none", proxy, "", media_url),
                    media_url,
                ]
                task["_args"] = args
                self._save_tasks()
                self._emit_task(task)
                self._run_download(task_id, args)
            except Exception as exc:
                if task.get("_cancelled") or task.get("_paused"):
                    return
                task["status"] = "error"
                task["error"] = str(exc)
                self._append_log(task, f"自动嗅探失败：{exc}")
                task["updatedAt"] = int(time.time() * 1000)
                self._save_tasks()
                self._emit_task(task)

        threading.Thread(target=worker, daemon=True).start()
        return self._serialize_task(task)

    def clear_tasks(self) -> dict:
        with self._lock:
            keep = {
                k: v for k, v in self._tasks.items()
                if v["status"] in ("downloading", "merging")
            }
            self._tasks = keep
        self._save_tasks()
        self._emit_snapshot()
        return {"ok": True}

    def open_dir(self, payload: dict | None = None) -> dict:
        cfg = load_config()
        target = Path(str((payload or {}).get("outputDir") or cfg["outputDir"] or DEFAULT_OUTPUT_DIR)).resolve()
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(target))
        else:
            subprocess.Popen(["open" if os.uname().sysname == "Darwin" else "xdg-open", str(target)])
        return {"ok": True, "outputDir": str(target)}

    def update_ytdlp(self) -> dict:
        try:
            proc = subprocess.run(
                [YTDLP_BIN, "-U"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                creationflags=CREATE_NO_WINDOW,
            )
            ver = self._get_version(force=True)
            msg = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            return {"ok": proc.returncode == 0, "version": ver, "message": msg}
        except Exception as exc:
            return {"ok": False, "version": self._get_version(), "message": str(exc)}

    def shutdown_all(self) -> None:
        with self._lock:
            for t in self._tasks.values():
                if t.get("status") in ("downloading", "merging"):
                    t["_paused"] = True
                    t["status"] = "paused"
                    t["speed"] = ""
                    t["eta"] = ""
            procs = list(self._procs.values())
            self._procs.clear()
        self._save_tasks()
        for proc in procs:
            self._kill_process_tree(proc)


def main() -> None:
    api = DesktopApi()
    index_file = (PUBLIC_DIR / "index.html").resolve()
    window = webview.create_window(
        title=APP_NAME,
        url=index_file.as_uri(),
        js_api=api,
        width=920,
        height=760,
        min_size=(620, 560),
        background_color="#F5F5F7",
        text_select=True,
    )
    api.bind_window(window)
    window.events.closed += api.shutdown_all
    webview.start(debug=False)


if __name__ == "__main__":
    main()
