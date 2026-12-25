# -*- coding: utf-8 -*-
"""mtts - 微软 Edge TTS 文本转语音（PagerMaid-Modify 插件）

用法：
    -mtts <文本>                    合成语音并以「语音气泡」发送
    -mtts                           回复一条消息，朗读该消息的文本
    -mtts list <关键字>              搜索音色（匹配 ShortName / Locale）
    -mtts setname <ShortName>       设置音色，例如 zh-CN-XiaoxiaoNeural
    -mtts setrate <+n% / -n%>       设置语速，例如 +30%
    -mtts setvolume <+n% / -n%>     设置音量，例如 -20%
    -mtts reset                     恢复默认设置

依赖：edge-tts；缺少系统 FFmpeg 时按需准备转码工具，无需 ffprobe。
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from telethon.errors import FloodWaitError

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.utils import alias_command
from pagermaid.services import sqlite

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------- 常量

_PACKAGE = "edge-tts"
# 安装时直接要求 >= 7.3：7.2.4~7.2.8 的 Chromium 指纹虽然已经是 143.0.3650.75，
# 但发出的仍是旧前缀 Sec-MS-GEC-Version=1-...，会被微软以 403 拒绝
# （WSServerHandshakeError: Invalid response status），7.3.0 起才改为 2-...
_PACKAGE_SPEC = "edge-tts>=7.3"
_IMPORT_NAME = "edge_tts"
# 微软接口的两道校验：Sec-MS-GEC-Version 前缀 + Chromium 指纹，缺一不可
_MIN_CHROMIUM_VERSION = (143, 0, 3650, 75)
_MIN_GEC_PREFIX = 2

_CONFIG_KEY = "edge-tts"
_DEFAULT_CONFIG = {
    "short_name": "zh-CN-XiaoxiaoNeural",
    "rate": "+0%",
    "volume": "+0%",
}
# edge-tts 只接受带符号的百分比，裸 "50%" 会抛 ValueError
_RATE_VOLUME_RE = re.compile(r"^[+-]\d{1,3}%$")

_MAX_TEXT = 3000          # 单次朗读字数上限（超出截断，避免超长请求失败）
_MAX_LIST_CHARS = 3200    # 音色列表输出上限（Telegram 单条消息 4096）
_MAX_LIST_ITEMS = 60      # 音色列表最多列出条数
_SUBCOMMANDS = ("setname", "setrate", "setvolume", "list")

_USAGE = (
    "ℹ️ <b>Edge 文本转语音</b>\n\n"
    "<code>{command} &lt;文本&gt;</code>：朗读输入文字；也可回复消息后不带参数发送\n"
    "<code>{command} list &lt;关键字&gt;</code>：搜索音色\n"
    "<code>{command} setname &lt;ShortName&gt;</code>：设置音色\n"
    "<code>{command} setrate &lt;+n%/-n%&gt;</code>：设置语速\n"
    "<code>{command} setvolume &lt;+n%/-n%&gt;</code>：设置音量\n"
    "<code>{command} reset</code>：恢复默认"
)


def _topic_id(message: Message) -> int | None:
    """返回消息所在话题 ID；普通群或 General 话题返回 None。"""
    reply = getattr(message, "reply_to", None)
    if reply is not None and getattr(reply, "forum_topic", False):
        topic_id = getattr(reply, "reply_to_top_id", None) or getattr(
            reply, "reply_to_msg_id", None
        )
        return topic_id if topic_id and topic_id != 1 else None
    return None


def _is_real_reply(message: Message) -> bool:
    """话题群里普通发言也会带 reply_to_msg_id（指向话题根），不能当成回复。"""
    reply = getattr(message, "reply_to", None)
    if reply is None or not getattr(reply, "reply_to_msg_id", None):
        return False
    if getattr(reply, "forum_topic", False) and getattr(
        reply, "reply_to_top_id", None
    ) is None:
        return False
    return True

# --------------------------------------------------------------------- 依赖

edge_tts = None            # 延迟就绪：不在 import 期装包，避免拖慢 userbot 启动
_install_tried = False     # 每个进程最多自动安装/升级一次

try:  # 可选依赖：仅为给语音气泡补上正确时长
    from telethon.tl.types import DocumentAttributeAudio
except Exception:  # pragma: no cover
    DocumentAttributeAudio = None

try:
    import edge_tts  # type: ignore  # noqa: F811
except Exception as _exc:  # 缺包/环境异常都不该让插件加载失败
    edge_tts = None
    logger.warning("edge-tts 暂不可用（首次执行命令时尝试自动安装）：%s", _exc)


def _version_tuple(value) -> tuple:
    """把 '143.0.3650.75' 这类版本串转成可比较的元组（字符串比较会得出错误结论）。"""
    return tuple(int(part) for part in re.findall(r"\d+", str(value))[:4])


def _fingerprint_ok(module) -> bool:
    """判断 edge-tts 是否满足微软接口的两项校验。

    只看 CHROMIUM_FULL_VERSION 是不够的：7.2.x 已经报 143.0.3650.75，
    但 Sec-MS-GEC-Version 仍是服务端已作废的 1- 前缀，必然 403。
    """
    try:
        from edge_tts.constants import CHROMIUM_FULL_VERSION, SEC_MS_GEC_VERSION
    except Exception:
        return False
    match = re.match(r"(\d+)-", str(SEC_MS_GEC_VERSION))
    if not match or int(match.group(1)) < _MIN_GEC_PREFIX:
        return False
    return _version_tuple(CHROMIUM_FULL_VERSION) >= _MIN_CHROMIUM_VERSION


def _load_edge_tts():
    """全新导入 edge_tts（清理旧模块缓存，确保升级后生效）。"""
    import importlib

    for name in [
        m for m in list(sys.modules)
        if m == _IMPORT_NAME or m.startswith(_IMPORT_NAME + ".")
    ]:
        del sys.modules[name]
    importlib.invalidate_caches()
    return importlib.import_module(_IMPORT_NAME)


def _pip_install(upgrade: bool) -> str:
    """调用 PagerMaid 自带安装器（优先 uv）；成功返回空串，失败返回原因。"""
    args = [_PACKAGE_SPEC]
    if upgrade:
        args += ["--upgrade", "--no-cache-dir"]
    try:
        from pagermaid.utils import install_package  # PagerMaid 内置，命令自动选 uv/pip

        code = install_package(args)
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    return "" if code == 0 else f"安装命令退出码 {code}"


async def ensure_edge_tts():
    """返回 (模块 | None, 错误说明)。装包在线程里做，不阻塞事件循环。"""
    global edge_tts, _install_tried

    if edge_tts is not None and _fingerprint_ok(edge_tts):
        return edge_tts, ""

    if _install_tried:
        # 已经尝试过：旧版本能用就继续用，不能用才报错，绝不反复装包
        return (edge_tts, "") if edge_tts is not None else (None, "edge-tts 不可用，且自动安装失败")

    _install_tried = True
    need_upgrade = edge_tts is not None
    error = await asyncio.to_thread(_pip_install, need_upgrade)
    if error:
        logger.error("edge-tts 自动%s失败：%s", "升级" if need_upgrade else "安装", error)
        if edge_tts is not None:
            return edge_tts, ""
        return None, f"edge-tts 自动安装失败：{error}"

    try:
        module = await asyncio.to_thread(_load_edge_tts)
    except Exception as exc:
        return None, f"edge-tts 导入失败：{type(exc).__name__}: {exc}"

    edge_tts = module
    if not _fingerprint_ok(module):
        logger.warning(
            "edge-tts 指纹仍低于 %s，微软接口可能返回 403",
            ".".join(str(x) for x in _MIN_CHROMIUM_VERSION),
        )
    return module, ""


# --------------------------------------------------------------------- 配置


def config_get() -> dict:
    """读取配置；缺失/脏数据自动回落到默认值（且只在有变化时落盘）。"""
    stored = sqlite.get(_CONFIG_KEY)
    if isinstance(stored, dict):
        config = dict(_DEFAULT_CONFIG)
        config.update({k: v for k, v in stored.items() if isinstance(v, str) and v})
        if not _RATE_VOLUME_RE.match(config["rate"]):
            config["rate"] = _DEFAULT_CONFIG["rate"]
        if not _RATE_VOLUME_RE.match(config["volume"]):
            config["volume"] = _DEFAULT_CONFIG["volume"]
    else:
        config = dict(_DEFAULT_CONFIG)
    if config != stored:
        sqlite[_CONFIG_KEY] = config
    return config


def config_set(key: str, value: str) -> None:
    config = config_get()
    config[key] = value
    sqlite[_CONFIG_KEY] = config


# --------------------------------------------------------------------- 音色


async def fetch_voices(module) -> list:
    """获取音色列表（edge-tts 各版本 API 略有差异，两种写法都兼容）。"""
    manager = module.VoicesManager
    try:
        instance = await manager.create()
    except (AttributeError, TypeError):
        instance = await manager().create()
    return list(getattr(instance, "voices", None) or [])


def build_list_text(voices: list, keyword: str) -> str:
    """构造音色列表文本，并保证不超过 Telegram 单条消息长度。"""
    key = keyword.lower()
    hits = [
        f"<code>{html.escape(v['ShortName'])}</code> - {html.escape(str(v.get('Gender', '')))}, "
        f"{html.escape(str(v.get('Locale', '')))}"
        for v in voices
        if key in str(v.get("ShortName", "")).lower() or key in str(v.get("Locale", "")).lower()
    ]
    if not hits:
        return f"未找到与 <code>{html.escape(keyword)}</code> 相关的音色。"

    total = len(hits)
    lines, used, shown = [], 0, 0
    for line in hits:
        if len(lines) >= _MAX_LIST_ITEMS or used + len(line) + 1 > _MAX_LIST_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
        shown += 1

    header = f"<b>匹配到 {total} 个音色</b>（显示 {shown} 个）：\n\n"
    text = header + "\n".join(lines)
    if shown < total:
        text += "\n\n<i>结果过多已截断，请用更具体的关键字（如 zh-CN / ja-JP）。</i>"
    return text


# --------------------------------------------------------------------- 音频


_ffmpeg_lock = threading.Lock()
_ffmpeg_retry_after = 0.0


def _music_ffmpeg() -> str | None:
    """music 将已校验的二进制按 wheel 平台标签缓存；两插件仍可独立安装。"""
    directory = Path("data/music-tools/ffmpeg/0.8.2")
    if directory.is_dir():
        try:
            from packaging.tags import sys_tags
        except ImportError:
            return None
        name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
        for tag in dict.fromkeys(t.platform for t in sys_tags()):
            candidate = directory / tag / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate.resolve())
    return None


def _resolve_ffmpeg() -> str | None:
    global _ffmpeg_retry_after
    if system := shutil.which("ffmpeg"):
        return system
    with _ffmpeg_lock:
        if cached := _music_ffmpeg():
            return cached
        if time.monotonic() < _ffmpeg_retry_after:
            return None
        try:
            from pagermaid.utils import pip_install
            if pip_install("imageio-ffmpeg", alias="imageio_ffmpeg"):
                from imageio_ffmpeg import get_ffmpeg_exe
                binary = shutil.which(get_ffmpeg_exe())
                if binary:
                    return binary
        except Exception:
            logger.warning("无法准备 FFmpeg", exc_info=True)
        # 网络或平台不支持时允许稍后重试，避免连续请求反复装包。
        _ffmpeg_retry_after = time.monotonic() + 60
        return None


def _mp3_to_ogg(ffmpeg: str, src: str, dst: str) -> int:
    """使用一次转码的进度取得时长，wheel 没有 ffprobe 也能发送语音。"""
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-progress", "pipe:1", "-nostats", "-i", src, "-vn", "-ac", "1",
        "-ar", "48000", "-c:a", "libopus", "-b:a", "48k", "-application", "voip", dst,
    ]
    out = subprocess.run(cmd, check=True, timeout=120, capture_output=True).stdout
    if not os.path.isfile(dst) or os.path.getsize(dst) == 0:
        raise OSError("FFmpeg 未生成音频")
    times = re.findall(rb"(?m)^out_time_us=(\d+)\s*$", out)
    return max(1, round(int(times[-1]) / 1_000_000)) if times else 0


async def _synthesize(module, text: str, config: dict, mp3_path: str) -> None:
    communicate = module.Communicate(
        text=text,
        voice=config["short_name"],
        rate=config["rate"],
        volume=config["volume"],
    )
    await communicate.save(mp3_path)


# --------------------------------------------------------------------- 命令


@listener(
    command="mtts",
    description=(
        "用 Edge TTS 将文字朗读成语音。\n\n"
        f"`{_HELP_PREFIX}{alias_command('mtts')} [文字]`：朗读输入的文字；回复一条文字消息时可不填\n"
        f"`{_HELP_PREFIX}{alias_command('mtts')} list <关键词>`：按地区或名称搜索音色，如 zh-CN\n"
        f"`{_HELP_PREFIX}{alias_command('mtts')} setname <音色名>`：设置搜索结果中的音色\n"
        f"`{_HELP_PREFIX}{alias_command('mtts')} setrate <百分比>`：调整语速，如 +30%\n"
        f"`{_HELP_PREFIX}{alias_command('mtts')} setvolume <百分比>`：调整音量，如 -20%\n"
        f"`{_HELP_PREFIX}{alias_command('mtts')} reset`：恢复默认音色、语速和音量"
    ),
    parameters="[文字或子命令]",
)
async def mtts(msg: Message):
    """mtts 主函数。"""
    try:
        await _handle(msg)
    except Exception as exc:  # 兜底：不要让异常只留在本体日志里
        logger.exception("mtts 执行失败")
        with contextlib.suppress(Exception):
            await msg.edit(
                "❌ <b>TTS 执行失败</b>\n"
                f"<b>类型:</b> <code>{html.escape(type(exc).__name__)}</code>\n"
                f"<b>详情:</b> <code>{html.escape(str(exc))}</code>",
                parse_mode="html",
            )


async def _handle(msg: Message) -> None:
    arguments = (getattr(msg, "arguments", None) or "").strip()
    replied_msg = await msg.get_reply_message() if _is_real_reply(msg) else None

    head, _, tail = arguments.partition(" ")
    head_lower = head.lower()
    tail = tail.strip()

    # -mtts reset
    if head_lower == "reset" and not tail:
        sqlite[_CONFIG_KEY] = dict(_DEFAULT_CONFIG)
        return await msg.edit("✅ TTS 设置已重置为默认值。")

    # -mtts setname / setrate / setvolume
    if head_lower in ("setname", "setrate", "setvolume"):
        if not tail:
            label = {"setname": "音色名称", "setrate": "语速", "setvolume": "音量"}[head_lower]
            return await msg.edit(f"❌ 请提供{label}，例如 <code>-{html.escape(alias_command('mtts'))} {head_lower} "
                                   f"{'+50%' if head_lower != 'setname' else 'zh-CN-XiaoxiaoNeural'}</code>",
                                   parse_mode="html")

        if head_lower == "setname":
            await msg.edit("⏳ 正在验证音色…")
            module, error = await ensure_edge_tts()
            if module is None:
                return await msg.edit(f"❌ <b>edge-tts 不可用</b>\n<code>{html.escape(error)}</code>",
                                      parse_mode="html")
            try:
                voices = await fetch_voices(module)
                if not any(v.get("ShortName") == tail for v in voices):
                    return await msg.edit(f"❌ 无效的语音名称: <code>{html.escape(tail)}</code>",
                                          parse_mode="html")
            except Exception as exc:
                logger.error("获取音色列表失败：%s", exc)
                return await msg.edit("❌ 无法访问微软接口，请稍后重试。")
            config_set("short_name", tail)
            return await msg.edit(f"✅ 成功设置音色为: <code>{html.escape(tail)}</code>", parse_mode="html")

        if not _RATE_VOLUME_RE.match(tail):
            what = "语速" if head_lower == "setrate" else "音量"
            return await msg.edit(
                f"❌ {what}格式错误，请使用 <code>+n%</code> 或 <code>-n%</code>，例如 <code>+50%</code>",
                parse_mode="html")
        config_set("rate" if head_lower == "setrate" else "volume", tail)
        return await msg.edit(
            f"✅ 成功设置{'语速' if head_lower == 'setrate' else '音量'}为: "
            f"<code>{html.escape(tail)}</code>", parse_mode="html")

    # -mtts list <关键字>
    if head_lower == "list":
        if not tail:
            return await msg.edit(
                f"❌ 请提供关键字，例如 <code>-{html.escape(alias_command('mtts'))} list zh-CN</code>", parse_mode="html")
        await msg.edit(f"⏳ 正在查找包含 <code>{html.escape(tail)}</code> 的音色…", parse_mode="html")
        module, error = await ensure_edge_tts()
        if module is None:
            return await msg.edit(f"❌ <b>edge-tts 不可用</b>\n<code>{html.escape(error)}</code>",
                                  parse_mode="html")
        try:
            voices = await fetch_voices(module)
        except Exception as exc:
            logger.error("获取音色列表失败：%s", exc)
            return await msg.edit("❌ 无法访问微软接口，请稍后重试。")
        return await msg.edit(build_list_text(voices, tail), parse_mode="html")

    # -mtts <文本>
    text = arguments or (replied_msg.text if replied_msg and replied_msg.text else "")
    text = text.strip()
    if not text:
        return await msg.edit(_USAGE.format(command="-" + html.escape(alias_command("mtts"))), parse_mode="html")
    if len(text) > _MAX_TEXT:
        text = text[:_MAX_TEXT]

    await msg.edit("⏳ 正在生成语音…")
    module, error = await ensure_edge_tts()
    if module is None:
        return await msg.edit(f"❌ <b>edge-tts 不可用</b>\n<code>{html.escape(error)}</code>",
                              parse_mode="html")

    config = config_get()
    tmp_dir = tempfile.mkdtemp(prefix="mtts_")
    mp3_path = os.path.join(tmp_dir, "voice.mp3")
    ogg_path = os.path.join(tmp_dir, "voice.ogg")
    try:
        try:
            await _synthesize(module, text, config, mp3_path)
        except Exception as exc:
            logger.error("TTS 转换失败：%s", exc, exc_info=True)
            hint = ""
            if "403" in str(exc) or "Handshake" in type(exc).__name__:
                gec = ""
                with contextlib.suppress(Exception):
                    from edge_tts.constants import SEC_MS_GEC_VERSION  # noqa: PLC0415

                    gec = str(SEC_MS_GEC_VERSION)
                hint = (
                    "\n\n⚠️ <b>这是微软接口的 DRM 校验拒绝</b>：当前 edge-tts 发出的 "
                    f"<code>Sec-MS-GEC-Version={html.escape(gec or '未知')}</code> 已被服务端作废。"
                    "升级到 <code>edge-tts&gt;=7.3.0</code>（<code>pip install -U edge-tts</code>，"
                    "插件会自动重试升级）后重载即可。"
                )
            return await msg.edit(
                "❌ <b>TTS 生成失败</b>\n"
                f"<b>类型:</b> <code>{html.escape(type(exc).__name__)}</code>\n"
                f"<b>详情:</b> <code>{html.escape(str(exc))}</code>{hint}",
                parse_mode="html")

        # MP3 不能作为语音气泡（Telegram 要求单声道 OGG/Opus），按需转码
        binary = await asyncio.to_thread(_resolve_ffmpeg)
        caption, send_path, duration = None, mp3_path, 0
        if not binary:
            caption = "⚠️ FFmpeg 不可用，已发送 MP3 音频文件。"
        else:
            try:
                duration = await asyncio.to_thread(_mp3_to_ogg, binary, mp3_path, ogg_path)
                send_path = ogg_path
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning("FFmpeg 转码失败：%s", exc)
                caption = "⚠️ FFmpeg 转码失败，已发送 MP3 音频文件。"

        if await _send_voice(msg, send_path, caption, replied_msg, duration):
            with contextlib.suppress(Exception):
                await msg.delete()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def _send_voice(msg: Message, path: str, caption, replied_msg, duration: int) -> bool:
    """发送语音气泡；FloodWait 时等待后重试一次。成功返回 True。"""
    reply_to = replied_msg.id if replied_msg else _topic_id(msg)
    kwargs = {"voice_note": True, "reply_to": reply_to}
    if caption:
        kwargs["caption"] = caption
    if path.endswith(".ogg"):
        kwargs["mime_type"] = "audio/ogg"
        if DocumentAttributeAudio is not None:
            kwargs["attributes"] = [DocumentAttributeAudio(duration=duration, voice=True)]
    else:
        kwargs["voice_note"] = False

    async def report_error(exc: Exception) -> None:
        logger.error("发送语音失败：%s", exc)
        with contextlib.suppress(Exception):
            await msg.edit(
                f"❌ <b>发送语音文件失败。</b>\n<b>错误详情:</b> <code>{html.escape(repr(exc))}</code>",
                parse_mode="html")

    try:
        await msg.client.send_file(msg.chat_id, file=path, **kwargs)
        return True
    except FloodWaitError as exc:
        wait = min(int(getattr(exc, "seconds", 5)) + 1, 60)
        logger.warning("FloodWait %ss，等待后重试", wait)
        await asyncio.sleep(wait)
        try:
            await msg.client.send_file(msg.chat_id, file=path, **kwargs)
            return True
        except Exception as retry_exc:
            await report_error(retry_exc)
            return False
    except Exception as exc:
        await report_error(exc)
        return False
