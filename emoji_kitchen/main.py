# -*- coding: utf-8 -*-
"""从本地组合索引查找 Emoji Kitchen 图片，按需发送 WebP 贴纸。"""
import asyncio
import html
import importlib
import re
import threading
from io import BytesIO

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.services import sqlite as _help_store
from pagermaid.utils import alias_command, pip_install

_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)
# 只允许索引返回官方静态 PNG 的精确路径，不接收任意 URL 或重定向。
_PART = r"u[0-9a-f]{1,6}(?:-u[0-9a-f]{1,6})*"
_ASSET = re.compile(
    rf"https://www\.gstatic\.com/android/keyboard/emojikitchen/[0-9]{{8}}/"
    rf"(?P<left>{_PART})/(?P=left)_{_PART}\.png", re.ASCII
)
_MAX_BYTES = 4 * 1024 * 1024
_MAX_PIXELS = 2048 * 2048
_install_lock = threading.Lock()
_slots = asyncio.Semaphore(4)


class KitchenError(Exception):
    pass


def _dependency(module, package):
    # 首次执行时才准备依赖；Python 负责缓存已导入的本地索引。
    with _install_lock:
        try:
            return importlib.import_module(module)
        except ModuleNotFoundError as exc:
            if exc.name != module.split(".")[0]:
                raise
        pip_install(package, alias=module.split(".")[0])
        importlib.invalidate_caches()
        try:
            return importlib.import_module(module)
        except ImportError as exc:
            raise KitchenError(f"无法加载 {package}，请检查依赖安装后重试。") from exc


def _lookup(text):
    emoji = _dependency("emoji", "emoji")
    found = {}
    for match in emoji.emoji_list(text):
        value = match["emoji"]
        found.setdefault(value.replace("\ufe0f", "").replace("\ufe0e", ""), value)
        if len(found) == 2:
            break
    if len(found) != 2:
        return None
    left, right = found.values()
    mixer = _dependency("emoji_mixer", "emoji-mixer==2.2.1")
    url = mixer.get_emoji_mix_url(left, right)
    return left, right, url


async def _download(url):
    if not isinstance(url, str) or not _ASSET.fullmatch(url):
        raise KitchenError("组合索引返回的图片地址无效。")
    aiohttp = await asyncio.to_thread(_dependency, "aiohttp", "aiohttp")
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            async with session.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    raise KitchenError(f"图片下载失败（HTTP {response.status}），请稍后重试。")
                if response.content_length is not None and response.content_length > _MAX_BYTES:
                    raise KitchenError("图片过大，无法发送。")
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(data) + len(chunk) > _MAX_BYTES:
                        raise KitchenError("图片过大，无法发送。")
                    data.extend(chunk)
                return data
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise KitchenError("无法连接图片服务器，请稍后重试。") from exc


def _sticker(data):
    image_lib = _dependency("PIL.Image", "Pillow")
    try:
        with image_lib.open(BytesIO(data), formats=["PNG"]) as image:
            w, h = image.size
            if not w or not h or w * h > _MAX_PIXELS:
                raise KitchenError("图片尺寸不受支持。")
            target = tuple(max(1, round(x * 512 / max(w, h))) for x in (w, h))
            rgba = image.convert("RGBA").resize(target, image_lib.Resampling.LANCZOS)
        sticker = BytesIO()
        rgba.save(sticker, "WEBP", quality=85)
        if sticker.tell() > 512 * 1024:
            raise KitchenError("转换后的贴纸过大。")
        sticker.name = "sticker.webp"
        sticker.seek(0)
        return sticker
    except (OSError, ValueError, image_lib.DecompressionBombError) as exc:
        raise KitchenError("下载的图片不是有效的 PNG。") from exc


@listener(
    command="emoji_kitchen",
    description=(
        "将两个不同的 Emoji 融合成一张贴纸。\n\n"
        f"`{_HELP_PREFIX}{alias_command('emoji_kitchen')} 😂😍`：融合两个表情，中间也可以加空格\n"
        f"`{_HELP_PREFIX}{alias_command('emoji_kitchen')}`：查看用法"
    ),
    parameters="&lt;表情1&gt; &lt;表情2&gt;",
)
async def emoji_kitchen(message: Message):
    command = html.escape(_HELP_PREFIX + alias_command("emoji_kitchen"))
    text = " ".join(message.parameter).strip()
    if not text:
        return await message.edit(
            "ℹ️ <b>表情厨房</b>\n输入两个不同的表情，空格可省略。\n"
            f"示例：<code>{command} 😂😍</code> 或 <code>{command} 😂 😍</code>",
            parse_mode="html",
        )
    await message.edit("⏳ 正在查找组合贴纸…")
    try:
        async with _slots:
            result = await asyncio.to_thread(_lookup, text)
            if result is None:
                return await message.edit(
                    f"❌ 请输入两个不同的表情。\n示例：<code>{command} 😂 😍</code>",
                    parse_mode="html",
                )
            left, right, url = result
            if not url:
                return await message.edit(f"ℹ️ 暂无 {left} 和 {right} 的组合，试试其他表情。")
            data = await _download(url)
            sticker = await asyncio.to_thread(_sticker, data)
        await message.reply(file=sticker)
    except KitchenError as exc:
        return await message.edit(f"❌ {html.escape(str(exc))}", parse_mode="html")
    except Exception:
        return await message.edit("❌ 贴纸处理或发送失败，请稍后重试。")
    await message.delete()
