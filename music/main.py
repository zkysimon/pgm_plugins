"""music —— 搜索歌曲并把音频直接发到聊天。

音源：YouTube。付费 / 独家歌曲也能拿到原唱。
机房 IP 直连 YouTube 常被判定成机器人，可用 `-music set proxy` 配一个代理。

命令：
  -music <歌名>         搜索并发送最佳匹配
  -music l <歌名>       只列候选，不下载
  -music <序号>         下载上一次搜索的第 N 个候选
  -music diag           链路自检
  -music set <项> [值]  配置：proxy；不带值则清除
  -music cfg            查看配置 · -music clean 清空缓存
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from hashlib import md5, sha256
from importlib.util import find_spec
from typing import Any, Callable, Optional

import httpx
from telethon.errors import FloodWaitError
from telethon.tl.types import DocumentAttributeAudio

from pagermaid.enums import AsyncClient, Message
from pagermaid.listener import listener
from pagermaid.services import bot, sqlite as db
from pagermaid.utils import pip_install, alias_command, logs

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = db.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

# --------------------------------------------------------------------- 常量

WORK_DIR = pathlib.Path("data/music")
# Separate from downloaded songs so cleaning the song cache doesn't uninstall FFmpeg.
FFMPEG_DIR = pathlib.Path("data/music-tools/ffmpeg")
# Official ImageIO wheel artifact paths, SHA-256 and executable names:
# https://pypi.org/project/imageio-ffmpeg/0.8.2/#files
# https://github.com/imageio/imageio-ffmpeg/blob/v0.8.2/imageio_ffmpeg/_definitions.py
FFMPEG_WHEEL_VERSION = "0.8.2"
FFMPEG_WHEELS = {
    ("linux", "x86_64"): (
        "5d/14/3b70aad546d18016d41ab45f41046ea0ab857a9b353fdf12f3f07a7a6f15",
        "manylinux_2_28_x86_64",
        "4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1",
        "ffmpeg-linux-x86_64-v9.0.2",
    ),
    ("linux", "aarch64"): (
        "1f/bb/215ed2738b3bc7ecfd2021d6017fcecfdd596615ff2ee4316e04ddd34868",
        "manylinux_2_28_aarch64",
        "adc2265a001ea60b92b11898c01e47a4d1f3ff8443d7d5992c8e907dbfe8da92",
        "ffmpeg-linux-aarch64-v9.0.2",
    ),
    ("win32", "win-amd64"): (
        "d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd",
        "win_amd64",
        "c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7",
        "ffmpeg-win-x86_64-v9.0.2.exe",
    ),
    ("win32", "win-arm64"): (
        "7f/d3/577da0f5ad1f7baec1e7c2052bf6a837de4799b634754a36374348da0184",
        "win_arm64",
        "bfff5584740caa1e84375f53d3e7dc2dd12051d5c56e3bc3611c76c6e2300c76",
        "ffmpeg-win-aarch64-v9.0.1.exe",
    ),
    ("darwin", "x86_64"): (
        "9a/ba/3fec33193ac1ac28eb1a096d753955fa1db6cb09affc9eb935f3f6abbb2f",
        "macosx_10_13_x86_64",
        "f9cbd6416cf0238f0e94167d91b3326b22d4588eeae1fd788c2e7cac9fc0c7c5",
        "ffmpeg-macos-x86_64-v9.0.2",
    ),
    ("darwin", "arm64"): (
        "dc/4d/6dd3d55215c69761ffcdd5042ac761cc8b70f2777f363e0e7850336523d0",
        "macosx_12_0_arm64",
        "113f7c0b6ea4bbc67005ddb0d8b63ed27a35b01c13c79ea9c459442f627aa4f3",
        "ffmpeg-macos-aarch64-v9.0",
    ),
}
FFMPEG_WHEEL_LIMIT = 80 * 1024**2
FFMPEG_EXEC_LIMIT = 200 * 1024**2
FFMPEG_DOWNLOAD_SECONDS = 180
CACHE_KEY = "custom.music_cache"
SEARCH_KEY = "custom.music_search"
CFG_PROXY = "custom.music_proxy"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

SEARCH_LIMIT = 10
TRY_LIMIT = 3
MAX_CACHE_FILES = 40
# 并行分片下载的并发数。实测同一首 4.96MB 音轨：
#   8 路 9.2/11.5s · 16 路 8.7/7.9s · 24 路 6.9/7.6s
# 24 路只快 1 秒却要多开一半连接，取 16 更稳。
PARALLEL_WORKERS = 16
RANGE_ATTEMPTS = 4
CACHE_TTL = 7 * 24 * 3600
SEARCH_TTL = 10 * 60
HTTP_TIMEOUT = httpx.Timeout(20.0, read=120.0)

# 标题/频道里出现这些词，基本可以断定不是我们要的原唱。
BAD_WORDS = (
    "cover", "翻唱", "伴奏", "ktv", "伴唱", "清唱", "歌词版", "lyric", "歌词视频",
    "live", "演唱會", "演唱会", "remix", "dj版", "钢琴", "吉他", "教学", "教程",
    "铃声", "纯享", "无损", "flac", "合集", "串烧", "1小时", "一小时", "循环",
    "慢速", "加速", "女版", "男版", "深情版", "搞笑", "模仿", "演奏", "instrumental",
    "karaoke", "mashup", "tiktok", "抖音", "reaction", "翻自", "改编版",
)
GOOD_WORDS = ("official", "官方", "music video", "audio", "topic", "高音質", "高清")

_yt_dlp = None
_download_lock = asyncio.Lock()
_ffmpeg_install_lock = threading.Lock()


# --------------------------------------------------------------------- 基础工具


def _ensure_dir() -> pathlib.Path:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    return WORK_DIR


class FFmpegError(RuntimeError):
    pass


def _ffmpeg_wheel():
    if sys.maxsize <= 2**32:
        return None
    if sys.platform == "linux":
        try:
            libc = os.confstr("CS_GNU_LIBC_VERSION") or ""
        except (OSError, ValueError):
            return None
        glibc = re.fullmatch(r"glibc (\d+)\.(\d+)(?:\.\d+)?", libc)
        if not glibc or tuple(map(int, glibc.groups())) < (2, 28):
            return None  # Linux wheels need glibc, not Alpine's musl.
    machine = sysconfig.get_platform() if sys.platform == "win32" else platform.machine().lower()
    return FFMPEG_WHEELS.get((sys.platform, machine))


def _ffmpeg_filename(tool: str) -> str:
    return tool + (".exe" if os.name == "nt" else "")


def _managed_ffmpeg(wheel) -> pathlib.Path:
    return FFMPEG_DIR / FFMPEG_WHEEL_VERSION / wheel[1] / _ffmpeg_filename("ffmpeg")


def _executable(path: pathlib.Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _find_ffmpeg(wheel) -> Optional[str]:
    configured = os.environ.get("PGM_MUSIC_FFMPEG", "").strip()
    if configured:
        path = pathlib.Path(configured).expanduser()
        if not path.is_absolute() or not _executable(path) or (
            os.name == "nt" and path.suffix.lower() != ".exe"
        ):
            raise FFmpegError("PGM_MUSIC_FFMPEG 无效，请填写 FFmpeg 可执行文件的绝对路径。")
        return str(path)
    if system := shutil.which(_ffmpeg_filename("ffmpeg")):
        return os.path.abspath(system)
    if wheel and _executable(path := _managed_ffmpeg(wheel)):
        return str(path.absolute())
    return None


def _find_ffprobe(ffmpeg: Optional[str]) -> Optional[str]:
    name = _ffmpeg_filename("ffprobe")
    if ffmpeg and _executable(sibling := pathlib.Path(ffmpeg).with_name(name)):
        return str(sibling)
    return shutil.which(name)


def _pull_ffmpeg(wheel, destination: pathlib.Path) -> None:
    address, tag, checksum, member = wheel
    url = f"https://files.pythonhosted.org/packages/{address}/imageio_ffmpeg-{FFMPEG_WHEEL_VERSION}-py3-none-{tag}.whl"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="download-", dir=destination.parent) as directory:
        archive = pathlib.Path(directory) / "ffmpeg.whl"
        binary = pathlib.Path(directory) / destination.name
        digest = sha256()
        total = 0
        deadline = time.monotonic() + FFMPEG_DOWNLOAD_SECONDS
        # The pinned wheel is treated as data; do not install or execute its Python code.
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            with client.stream("GET", url) as response, archive.open("wb") as handle:
                response.raise_for_status()
                for chunk in response.iter_bytes(1 << 16):
                    total += len(chunk)
                    if total > FFMPEG_WHEEL_LIMIT or time.monotonic() > deadline:
                        raise FFmpegError("FFmpeg 安装包过大或下载超时。")
                    digest.update(chunk)
                    handle.write(chunk)
        if digest.hexdigest() != checksum:
            raise FFmpegError("FFmpeg 安装包校验失败，未安装。")
        with zipfile.ZipFile(archive) as package:
            entry = package.getinfo(f"imageio_ffmpeg/binaries/{member}")
            if not 0 < entry.file_size <= FFMPEG_EXEC_LIMIT:
                raise FFmpegError("FFmpeg 安装包中的可执行文件大小异常。")
            with package.open(entry) as source, binary.open("wb") as handle:
                shutil.copyfileobj(source, handle, length=1 << 16)
        binary.chmod(0o700)
        result = subprocess.run(
            [str(binary.absolute()), "-version"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )
        if result.returncode or not result.stdout.startswith(b"ffmpeg version "):
            raise FFmpegError("下载的 FFmpeg 无法在当前环境运行。")
        binary.replace(destination)


def _ensure_ffmpeg() -> str:
    wheel = _ffmpeg_wheel()
    with _ffmpeg_install_lock:
        if ffmpeg := _find_ffmpeg(wheel):
            return ffmpeg
        if not wheel:
            raise FFmpegError("当前平台没有可自动安装的 FFmpeg，请用系统包安装并加入 PATH。")
        destination = _managed_ffmpeg(wheel)
        try:
            _pull_ffmpeg(wheel, destination)
        except FFmpegError:
            raise
        except (OSError, httpx.HTTPError, zipfile.BadZipFile, KeyError, subprocess.SubprocessError) as exc:
            logs.warning("FFmpeg 自动准备失败：%s", type(exc).__name__)
            raise FFmpegError("自动准备 FFmpeg 失败，请检查网络和目录权限，或手动安装并加入 PATH。") from exc
        return str(destination.absolute())


def _ensure_ytdlp():
    """按需导入 yt-dlp：缺了才装，且只在真正用到时尝试。"""
    global _yt_dlp
    if _yt_dlp is not None:
        return _yt_dlp
    try:
        import yt_dlp  # noqa: F401
    except ModuleNotFoundError:
        if not pip_install("yt-dlp", alias="yt_dlp"):
            raise RuntimeError("yt-dlp 安装失败，请手动执行 pip install yt-dlp")
        import yt_dlp
    # socks5 代理要靠 PySocks，缺了会直接搜不动，补一个不亏。
    if find_spec("socks") is None:
        with contextlib.suppress(Exception):
            pip_install("pysocks", alias="socks")
    _yt_dlp = yt_dlp
    return yt_dlp


class SourceError(RuntimeError):
    """音源错误，附带一句排查提示。"""

    def __init__(self, message: str, hint: str = ""):
        super().__init__(message)
        self.hint = hint


YT_HINT = (
    "排查：发一句 <code>{command} diag</code>，它会把代理、yt-dlp、ffmpeg、"
    "真实搜索每一步的结果列出来。"
)


def _cfg_get(key: str, default=None):
    value = db.get(key)
    return default if value in (None, "") else value


def proxy_of() -> Optional[str]:
    """没配就直连；不内置任何代理，方便别人直接拿去用。"""
    return _cfg_get(CFG_PROXY) or None


def _fmt_duration(seconds) -> str:
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError):
        return "--:--"
    if seconds <= 0:
        return "--:--"
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{sec:02d}" if hours else f"{minutes}:{sec:02d}"


def _probe_duration(path: str, ffmpeg: str) -> int:
    """用 ffprobe 取真实时长：环境里没有 hachoir，Telethon 自己填不了。"""
    try:
        probe = _find_ffprobe(ffmpeg)
        if not probe:
            return 0
        result = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, timeout=30,
        )
        return max(0, int(float((result.stdout or "").strip() or 0)))
    except Exception:
        return 0


def _clean_performer(channel: str) -> str:
    name = channel or ""
    name = re.sub(r"\s*-\s*topic\s*$", "", name, flags=re.I)
    name = re.sub(r"\s*(vevo|official|官方频道)\s*$", "", name, flags=re.I)
    return name.strip() or "未知歌手"


def _clean_title(title: str, channel: str = "") -> str:
    """把 YouTube 那串又长又杂的标题收拾成能当歌名看的短标题。"""
    text = title or ""
    performer = _clean_performer(channel)
    for prefix in (performer, performer.split(" ")[0] if performer else ""):
        if len(prefix) >= 2 and text.lower().startswith(prefix.lower()):
            text = text[len(prefix):]
            break
    text = re.sub(
        r"[\[【(（][^\]】)）]*(official|官方|mv|music video|lyrics?|高清|hd|4k|高音質)[^\]】)）]*[\]】)）]",
        " ", text, flags=re.I,
    )
    text = re.sub(
        r"\s*[-—|]+\s*(official\s*(music\s*)?video|官方\s*(mv|音乐视频)?)\s*$",
        "", text, flags=re.I,
    )
    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"^[\s\-—_|【\[(（]+", "", text)
    text = re.sub(r"[\s\-—_|】\])）]+$", "", text)
    return text.strip() or title or "未知歌曲"


def _tokens(keyword: str) -> list[str]:
    return [t for t in re.split(r"[\s,/|+·、,，。]+", keyword or "") if len(t) >= 2]


def _bad_hit(text: str) -> bool:
    low = (text or "").lower()
    return any(word in low for word in BAD_WORDS)


# --------------------------------------------------------------------- 候选打分


def score_youtube(item: dict) -> int:
    title = item.get("title") or ""
    channel = item.get("channel") or ""
    low_title, low_chan = title.lower(), channel.lower()
    duration = item.get("duration") or 0
    score = 0

    for word in GOOD_WORDS:
        if word in low_title:
            score += 12
    for word in BAD_WORDS:
        if word in low_title:
            score -= 60
        if word in low_chan:
            score -= 40
    if low_chan.endswith("- topic"):
        score += 50  # 唱片公司上传的官方音轨
    if any(key in low_chan for key in ("official", "官方", "records", "vevo", "music")):
        score += 20
    if 60 <= duration <= 600:
        score += 15
    elif duration and (duration < 45 or duration > 900):
        score -= 80
    score += item.get("chan_hits", 0) * 10
    for token in item.get("tokens", []):
        if token.lower() in low_title:
            score += 10
    return score


def rank_items(items: list[dict], keyword: str, scorer: Callable[[dict], int]) -> list[dict]:
    if not items:
        return []
    tokens = _tokens(keyword)
    counts: dict[str, int] = {}
    for item in items:
        chan = (item.get("channel") or "").lower()
        counts[chan] = counts.get(chan, 0) + 1
    for item in items:
        item["tokens"] = tokens
        item["chan_hits"] = counts.get((item.get("channel") or "").lower(), 0)
    return sorted(items, key=scorer, reverse=True)


# --------------------------------------------------------------------- 搜索


def _yt_search_sync(keyword: str, limit: int, proxy: Optional[str]) -> list[dict]:
    yt_dlp = _ensure_ytdlp()
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": True,
        "noplaylist": True,
        "geo_bypass": True,
        "socket_timeout": 25,
    }
    if proxy:
        opts["proxy"] = proxy
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{keyword}", download=False)

    results = []
    for entry in info.get("entries") or []:
        if not entry:
            continue
        vid = entry.get("id")
        url = f"https://www.youtube.com/watch?v={vid}" if vid else entry.get("url")
        if not url:
            continue
        results.append(
            {
                "id": vid or md5(url.encode()).hexdigest()[:11],
                "url": url,
                "title": entry.get("title") or "",
                "channel": entry.get("channel") or entry.get("uploader") or "",
                "duration": entry.get("duration") or 0,
                "source": "yt",
            }
        )
    return results


def _diag_sync(proxy: Optional[str]) -> list[str]:
    """把链路每一环真跑一遍，方便在出问题的那台机器上直接定位。"""
    lines: list[str] = []
    try:
        yt_dlp = _ensure_ytdlp()
        version = getattr(getattr(yt_dlp, "version", None), "__version__", "?")
        lines.append(f"✅ yt-dlp <code>{html.escape(str(version))}</code>")
    except Exception as exc:
        lines.append(f"❌ yt-dlp 不可用：<code>{html.escape(str(exc))}</code>")
        return lines

    if find_spec("socks") is None:
        lines.append("ℹ️ 未装 PySocks（新版 yt-dlp 自带 socks 支持，以最后一行实测为准）")
    else:
        lines.append("✅ PySocks 已安装")
    try:
        wheel = _ffmpeg_wheel()
        ffmpeg = _find_ffmpeg(wheel)
        if ffmpeg:
            lines.append(f"✅ ffmpeg <code>{html.escape(ffmpeg)}</code>")
        elif wheel:
            lines.append("ℹ️ 未找到 ffmpeg，首次转码时会自动下载。")
        else:
            lines.append("❌ 当前平台需自行安装 ffmpeg。")
        ffprobe = _find_ffprobe(ffmpeg)
        lines.append(f"✅ ffprobe <code>{html.escape(ffprobe)}</code>" if ffprobe
                     else "ℹ️ 未找到 ffprobe，将使用搜索结果中的时长。")
    except FFmpegError as exc:
        lines.append(f"❌ {html.escape(str(exc))}")
    if proxy:
        lines.append(f"✅ 代理 <code>{html.escape(proxy)}</code>")
    else:
        lines.append("ℹ️ 未设置代理，将直连 YouTube（机房 IP 常被判定成机器人）")

    started = time.time()
    try:
        items = _yt_search_sync("test", 1, proxy)
        lines.append(f"✅ 走代理搜 YouTube 成功（{len(items)} 条，{time.time() - started:.1f}s）")
    except Exception as exc:
        lines.append(
            f"❌ 走代理搜 YouTube 失败（{time.time() - started:.1f}s）："
            f"<code>{html.escape(str(exc)[:300])}</code>"
        )
    return lines


# --------------------------------------------------------------------- 下载


def _yt_resolve(url: str, proxy: Optional[str]) -> dict:
    """只用 yt-dlp 解析出媒体直链和元数据，不下载。

    format 251 是单个 HTTPS 直链（没有 fragments 字段），yt-dlp 的
    concurrent_fragment_downloads 对它**完全不生效**，而且单连接会被
    YouTube 限速甚至中途掐断 —— 所以下载交给自己的并行 Range 下载器。
    """
    yt_dlp = _ensure_ytdlp()
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "skip_download": True,
        "format": "bestaudio[ext=webm]/bestaudio/best",
        "noplaylist": True,
        "nocheckcertificate": True,
        "socket_timeout": 25,
    }
    if proxy:
        opts["proxy"] = proxy
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def _http_client(proxy: Optional[str]) -> httpx.Client:
    # 与同进程 yt-dlp 的公开默认 UA 一致；不复制其他请求头。
    yt_dlp = _ensure_ytdlp()
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(20.0, read=90.0),
        "follow_redirects": True,
        "headers": {"User-Agent": yt_dlp.utils.std_headers["User-Agent"]},
    }
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.Client(**kwargs)


def _media_size(client: httpx.Client, url: str) -> int:
    resp = client.get(url, headers={"Range": "bytes=0-0"})
    resp.raise_for_status()
    content_range = resp.headers.get("content-range") or ""
    if "/" in content_range:
        return int(content_range.rsplit("/", 1)[-1])
    return int(resp.headers.get("content-length") or 0)


def _get_range(client: httpx.Client, url: str, start: int, end: int) -> bytes:
    resp = client.get(
        url,
        headers={
            "Range": f"bytes={start}-{end}",
            "Accept-Encoding": "identity",
        },
    )
    resp.raise_for_status()
    return resp.content


def _parallel_download(
    url: str,
    dest: str,
    proxy: Optional[str],
    workers: int = PARALLEL_WORKERS,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> int:
    """把媒体切成 N 段并行拉。单连接会被 YouTube 掐到 100KB/s 以下甚至断流，
    并行之后实测 4.96MB 稳定 7~8 秒（单连接要么 100 秒，要么直接失败）。"""
    if proxy and proxy.startswith("socks") and find_spec("socksio") is None:
        with contextlib.suppress(Exception):
            pip_install("socksio", alias="socksio")

    with _http_client(proxy) as client:
        total = _media_size(client, url)
        if total <= 0:
            raise RuntimeError("拿不到媒体大小")
        span = total // workers + 1
        done = [0] * workers
        lock = threading.Lock()

        def worker(index: int) -> None:
            start = index * span
            end = min(start + span - 1, total - 1)
            if start > end:
                return
            with open(dest, "r+b") as handle:
                pos = start
                while pos <= end:
                    data = b""
                    for attempt in range(RANGE_ATTEMPTS):
                        try:
                            data = _get_range(client, url, pos, end)
                        except Exception:
                            data = b""
                        if data:
                            break
                        time.sleep(0.4 * (attempt + 1))
                    if not data:
                        raise RuntimeError(f"第 {index + 1} 段拉不下来")
                    handle.seek(pos)
                    handle.write(data)
                    pos += len(data)
                    with lock:
                        done[index] = pos - start
                        if on_progress:
                            on_progress(sum(done), total)

        with open(dest, "wb") as handle:
            handle.truncate(total)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(worker, range(workers)))

    if os.path.getsize(dest) != total:
        raise RuntimeError("下载不完整")
    return total


def _to_mp3(source: str, dest: str, title: str, performer: str, ffmpeg: str) -> str:
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-i", source, "-vn", "-c:a", "libmp3lame", "-q:a", "0",
    ]
    if title:
        command += ["-metadata", f"title={title}"]
    if performer:
        command += ["-metadata", f"artist={performer}"]
    command.append(dest)
    result = subprocess.run(command, capture_output=True, text=True, timeout=300)
    if result.returncode != 0 or not os.path.exists(dest):
        raise RuntimeError(f"转码失败：{(result.stderr or '').strip()[:200]}")
    with contextlib.suppress(Exception):
        os.remove(source)
    return dest


def _yt_download_sync(
    url: str, stem: str, proxy: Optional[str], progress_hook, ffmpeg: str
) -> tuple[str, dict]:
    yt_dlp = _ensure_ytdlp()
    directory = _ensure_dir()
    opts: dict[str, Any] = {
        "format": "bestaudio[ext=webm]/bestaudio/best",
        "outtmpl": str(directory / f"{stem}.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "geo_bypass": True,
        "retries": 5,
        "fragment_retries": 5,
        "socket_timeout": 30,
        "noprogress": True,
        "ffmpeg_location": ffmpeg,
        # YouTube 会随机把单连接掐到 100 KB/s 以下。并发分片 + 低于 100 KB/s
        # 就断线重来，实测能把这首歌稳定压在 10~12 秒（不加这两项会在
        # 8 秒和 100 秒之间反复横跳）。
        "concurrent_fragment_downloads": 16,
        "throttledratelimit": 100000,
        "progress_hooks": [progress_hook] if progress_hook else [],
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "0"},
            {"key": "FFmpegMetadata", "add_metadata": True},
        ],
    }
    if proxy:
        opts["proxy"] = proxy

    info = None
    last_error: Optional[Exception] = None
    # YouTube 偶尔会对首次请求回 403，清掉残片重试一次通常就好了。
    for attempt in (1, 2):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            break
        except Exception as exc:
            last_error = exc
            for leftover in directory.glob(f"{stem}.*"):
                with contextlib.suppress(Exception):
                    os.remove(leftover)
            if attempt == 2:
                raise
            time.sleep(2)
    if info is None:
        raise last_error or RuntimeError("下载失败")

    requested = info.get("requested_downloads") or [{}]
    path = requested[0].get("filepath") or info.get("filepath") or ""
    if not path or not os.path.exists(path):
        candidates = [
            p for p in directory.glob(f"{stem}.*")
            if p.suffix.lower() in (".mp3", ".webm", ".m4a", ".opus", ".aac")
        ]
        if not candidates:
            raise RuntimeError("下载完成但找不到音频文件")
        path = str(max(candidates, key=lambda p: p.stat().st_mtime))
    return path, info


async def _fetch_thumb(client: AsyncClient, url: str, stem: pathlib.Path) -> Optional[str]:
    """下载封面并压成小 jpg —— Telegram 只认 jpg 缩略图。"""
    if not url:
        return None
    raw = pathlib.Path(f"{stem}.raw")
    for extra in ({"proxy": proxy_of()}, {}):
        try:
            async with client.stream(
                "GET", url, headers={"User-Agent": UA}, timeout=HTTP_TIMEOUT,
                follow_redirects=True, **extra,
            ) as resp:
                resp.raise_for_status()
                with open(raw, "wb") as handle:
                    async for chunk in resp.aiter_bytes(1 << 16):
                        handle.write(chunk)
            break
        except Exception:
            continue
    else:
        return None

    jpg = pathlib.Path(f"{stem}.jpg")
    try:
        from PIL import Image

        with Image.open(raw) as image:
            image = image.convert("RGB")
            image.thumbnail((320, 320), Image.LANCZOS)
            image.save(jpg, "JPEG", quality=82, progressive=True)
        with contextlib.suppress(Exception):
            os.remove(raw)
    except Exception:
        with contextlib.suppress(Exception):
            os.replace(raw, jpg)
    return str(jpg) if jpg.exists() and jpg.stat().st_size else None


# --------------------------------------------------------------------- 缓存


def _load_cache() -> dict:
    data = db.get(CACHE_KEY, {})
    if not isinstance(data, dict):
        return {}
    now = time.time()
    return {
        key: value for key, value in data.items()
        if isinstance(value, dict) and now - value.get("ts", 0) <= CACHE_TTL
    }


def _cache_get(key: str) -> Optional[dict]:
    entry = _load_cache().get(key)
    if entry and os.path.exists(entry.get("path", "")):
        return entry
    return None


def _cache_put(key: str, meta: dict) -> None:
    data = _load_cache()
    data[key] = {**meta, "ts": time.time()}
    if len(data) > MAX_CACHE_FILES:
        ordered = sorted(data.items(), key=lambda kv: kv[1].get("ts", 0))
        for old_key, entry in ordered[: len(data) - MAX_CACHE_FILES]:
            if old_key == key:
                continue
            data.pop(old_key, None)
            for field in ("path", "thumb"):
                target = entry.get(field)
                if target:
                    with contextlib.suppress(Exception):
                        os.remove(target)
    db[CACHE_KEY] = data


def _clear_cache() -> int:
    data = _load_cache()
    for entry in data.values():
        for field in ("path", "thumb"):
            target = entry.get(field)
            if target:
                with contextlib.suppress(Exception):
                    os.remove(target)
    removed = len(data)
    db[CACHE_KEY] = {}
    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR, ignore_errors=True)
    return removed


def _save_search_cache(chat_id: int, keyword: str, items: list[dict]) -> None:
    data = db.get(SEARCH_KEY, {})
    if not isinstance(data, dict):
        data = {}
    now = time.time()
    data = {k: v for k, v in data.items() if now - (v or {}).get("ts", 0) <= SEARCH_TTL}
    data[str(chat_id)] = {"keyword": keyword, "items": items[:SEARCH_LIMIT], "ts": now}
    db[SEARCH_KEY] = data


def _load_search_cache(chat_id: int) -> dict:
    data = db.get(SEARCH_KEY, {})
    if not isinstance(data, dict):
        return {}
    entry = data.get(str(chat_id)) or {}
    return {} if time.time() - entry.get("ts", 0) > SEARCH_TTL else entry


# --------------------------------------------------------------------- 展示


def _caption(meta: dict) -> str:
    lines = [f"🎵 <b>{html.escape(meta.get('title') or '未知歌曲')}</b>"]
    if meta.get("performer"):
        lines.append(f"🎤 {html.escape(meta['performer'])}")
    duration = _fmt_duration(meta.get("duration"))
    if duration != "--:--":
        lines.append(f"⏱ {duration}")
    return "\n".join(lines)


def _list_text(keyword: str, items: list[dict]) -> str:
    lines = [f"🔎 <code>{html.escape(keyword)}</code> 的候选：", ""]
    for idx, item in enumerate(items, start=1):
        lines.append(
            f'{idx}. <a href="{html.escape(item.get("url") or "", quote=True)}">'
            f'{html.escape(item.get("title") or "未知")}</a>\n'
            f'    {_fmt_duration(item.get("duration"))} · {html.escape(item.get("channel") or "")}'
        )
    lines.extend(["", f"发送 <code>-{html.escape(alias_command('music'))} 序号</code> 下载其中一首（10 分钟内有效）"])
    return "\n".join(lines)


# --------------------------------------------------------------------- 主流程


async def _search(keyword: str) -> list[dict]:
    """只用 YouTube 搜索；失败就如实报错，不做任何降级。"""
    try:
        items = await asyncio.get_running_loop().run_in_executor(
            None, _yt_search_sync, keyword, SEARCH_LIMIT, proxy_of()
        )
    except Exception as exc:
        raise SourceError(f"YouTube 搜索失败：{exc}", YT_HINT.format(command="-" + html.escape(alias_command("music")))) from exc
    if not items:
        raise SourceError("YouTube 没有搜到结果", YT_HINT.format(command="-" + html.escape(alias_command("music"))))
    return items


async def _rank_candidates(keyword: str) -> tuple[list[dict], list[dict]]:
    """返回 (展示用的候选列表, 真正要按顺序尝试下载的候选)。"""
    items = await _search(keyword)
    if not items:
        return [], []
    ranked = rank_items(items, keyword, score_youtube)
    good: list[dict] = []
    bad: list[dict] = []
    for item in ranked:
        if _bad_hit(f"{item.get('title')} {item.get('channel')}"):
            bad.append(item)
        else:
            good.append(item)
    display = (good + bad)[:SEARCH_LIMIT]
    if good:
        return display, good[:TRY_LIMIT]
    # 全被判定成翻唱/伴奏时，仍然只试其中最不像翻唱的那个，不换音源。
    return display, bad[:1]


async def _deliver(message: Message, client: AsyncClient, item: dict) -> None:
    directory = _ensure_dir()
    file_id = item.get("id") or md5((item.get("url") or "").encode()).hexdigest()[:16]
    cache_key = f"yt:{file_id}"

    cached = _cache_get(cache_key)
    if cached:
        cached["cached"] = True
        return await _send(message, cached)

    stem = directory / f"yt_{file_id}"
    loop = asyncio.get_running_loop()
    ffmpeg = await asyncio.to_thread(_ensure_ffmpeg)

    proxy = proxy_of()
    info = await loop.run_in_executor(None, _yt_resolve, item["url"], proxy)
    raw_channel = item.get("channel") or info.get("channel") or ""
    title = _clean_title(item.get("title") or info.get("title") or "", raw_channel)
    performer = _clean_performer(raw_channel)
    thumb_url = info.get("thumbnail") or f"https://i.ytimg.com/vi/{file_id}/hqdefault.jpg"
    webpage = info.get("webpage_url") or item.get("url")

    raw_path = f"{stem}.src"
    path = f"{stem}.mp3"
    if not info.get("url"):
        raise RuntimeError("没解析到媒体直链")
    try:
        await loop.run_in_executor(
            None, _parallel_download, info["url"], raw_path, proxy, PARALLEL_WORKERS
        )
        await loop.run_in_executor(None, _to_mp3, raw_path, path, title, performer, ffmpeg)
    except Exception:
        # 并行分片这条路走不通就退回 yt-dlp 自带的下载器，别让人什么都拿不到。
        for leftover in directory.glob(f"yt_{file_id}.*"):
            with contextlib.suppress(Exception):
                os.remove(leftover)
        path, info = await loop.run_in_executor(
            None, _yt_download_sync, item["url"], f"yt_{file_id}", proxy, None, ffmpeg
        )

    duration = await asyncio.to_thread(_probe_duration, path, ffmpeg) or int(item.get("duration") or 0)
    thumb = await _fetch_thumb(client, thumb_url, stem)

    meta = {
        "key": cache_key,
        "path": path,
        "thumb": thumb,
        "title": title,
        "performer": performer,
        "duration": duration,
        "source": "yt",
        "webpage": webpage,
        "cached": False,
    }
    _cache_put(cache_key, meta)
    await _send(message, meta)


async def _send(message: Message, meta: dict) -> None:
    path = meta.get("path")
    if not path or not os.path.exists(path):
        raise RuntimeError("音频文件已失效，请重新点一次")
    thumb = meta.get("thumb")
    if thumb and not os.path.exists(thumb):
        thumb = None
    kwargs = dict(
        thumb=thumb,
        caption=_caption(meta),
        attributes=[
            DocumentAttributeAudio(
                duration=int(meta.get("duration") or 0),
                title=meta.get("title") or "未知歌曲",
                performer=meta.get("performer") or "",
            )
        ],
        parse_mode="html",
        force_document=False,
        workers=4,
    )
    for attempt in range(3):
        try:
            await bot.send_file(message.chat_id, path, **kwargs)
            break
        except FloodWaitError as exc:
            if attempt == 2:
                raise
            wait = min(int(getattr(exc, "seconds", 30)) + 1, 300)
            with contextlib.suppress(Exception):
                await message.edit(f"⏳ 触发 Telegram 限流，等待 {wait} 秒后重试…")
            await asyncio.sleep(wait)
    with contextlib.suppress(Exception):
        await message.delete()


def _help_text():
    command = _HELP_PREFIX + alias_command("music")
    return (
        "搜索歌曲并发送音频，或从候选列表中选择。\n\n"
        f"`{command} <歌名>`：搜索并发送匹配的音频\n"
        f"`{command} l <歌名>`：只列出候选，不发送音频\n"
        f"`{command} <序号>`：发送上一次搜索中选定的结果\n"
        f"`{command} diag`：检查代理、下载工具、ffmpeg 和搜索链路\n"
        f"`{command} set proxy [值]`：设置代理；留空恢复默认\n"
        f"`{command} cfg`：查看配置和缓存数量\n"
        f"`{command} clean`：清理缓存"
    )


@listener(
    command="music",
    description=html.escape(_help_text(), quote=False),
    parameters="[歌名或子命令] [参数]",
    diagnostics=False,
)
async def music(message: Message, client: AsyncClient):
    arguments = (message.arguments or "").strip()
    if not arguments:
        return await message.edit(_help_text(), parse_mode="md")

    parts = arguments.split(" ", 1)
    head, rest = parts[0], (parts[1].strip() if len(parts) > 1 else "")

    if head == "diag":
        await message.edit("⏳ 正在逐项自检…")
        lines = await asyncio.get_running_loop().run_in_executor(None, _diag_sync, proxy_of())
        return await message.edit("ℹ️ <b>自检结果</b>\n\n" + "\n".join(lines), parse_mode="html")

    if head in ("cfg", "config"):
        return await message.edit(
            "**当前配置**\n\n"
            f"音源: `YouTube`\n"
            f"代理: `{html.escape(proxy_of() or '未设置（直连）')}`\n"
            f"已缓存: `{len(_load_cache())}` 首",
            parse_mode="md",
        )
    if head == "clean":
        count = await asyncio.get_running_loop().run_in_executor(None, _clear_cache)
        return await message.edit(f"已清空缓存，删除 `{count}` 首。", parse_mode="md")
    if head == "set":
        fields = rest.split(" ", 1)
        name = fields[0] if fields and fields[0] else ""
        value = fields[1].strip() if len(fields) > 1 else ""
        mapping = {"proxy": CFG_PROXY}
        if name not in mapping:
            return await message.edit("可配置项只有 `proxy`。", parse_mode="md")
        if value:
            db[mapping[name]] = value
            return await message.edit(f"`{name}` 已设为 `{html.escape(value)}`", parse_mode="md")
        with contextlib.suppress(Exception):
            del db[mapping[name]]
        return await message.edit(f"`{name}` 已恢复默认。", parse_mode="md")

    if head.isdigit():
        entry = _load_search_cache(message.chat_id)
        items = entry.get("items") or []
        index = int(head) - 1
        if not items:
            return await message.edit(f"ℹ️ 没有可用的搜索结果。\n先搜索： `-{alias_command('music')} l <歌名>`。", parse_mode="md")
        if index < 0 or index >= len(items):
            return await message.edit(f"序号超出范围，请输入 1 到 {len(items)}。", parse_mode="md")
        item = items[index]
        keyword = entry.get("keyword") or item.get("title") or ""
        candidates = [item]
    else:
        if head == "l":
            if not rest:
                return await message.edit(_help_text(), parse_mode="md")
            keyword = rest
        else:
            keyword = arguments

        if head == "l":
            await message.edit("⏳ 正在搜索…")
        try:
            display, candidates = await _rank_candidates(keyword)
        except SourceError as exc:
            text = f"❌ {html.escape(str(exc))}"
            if exc.hint:
                text += f"\n\n{exc.hint}"
            return await message.edit(text, parse_mode="html")
        except Exception as exc:
            return await message.edit(f"❌ 搜索失败：{html.escape(str(exc))}", parse_mode="html")
        if not candidates:
            return await message.edit("ℹ️ 没有找到结果，换个关键词试试。")
        if head == "l":
            _save_search_cache(message.chat_id, keyword, display)
            return await message.edit(
                _list_text(keyword, display), parse_mode="html", link_preview=False
            )

    async with _download_lock:
        # 点歌（-music 歌名）全程只改一次消息：直接「正在下载」，出成品后删命令消息。
        # 搜索过程不提示（用户要的是下载），换候选/重试/转码也都不再改消息，
        # 免得把 Telegram 的 edit 风控招惹出来。只有 -music l 才显示「正在搜索」。
        await message.edit("⏳ 正在下载…")
        for item in candidates:
            try:
                await _deliver(message, client, item)
                return
            except FFmpegError as exc:
                return await message.edit(f"❌ {html.escape(str(exc))}", parse_mode="html")
            except Exception as exc:
                logs.warning("音乐候选下载失败：%s", type(exc).__name__)
                continue
        with contextlib.suppress(Exception):
            await message.edit(
                "❌ 下载失败，请换一个候选，或稍后重试。",
                parse_mode="html",
            )
