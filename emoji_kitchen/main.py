# -*- coding: utf-8 -*-
import html
import asyncio
from io import BytesIO
from typing import Tuple, Optional

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.utils import pip_install, alias_command

# 确保依赖已安装
try:
    import aiohttp
except ImportError:
    pip_install("aiohttp")
    import aiohttp
try:
    from PIL import Image
except ImportError:
    pip_install("Pillow")
    from PIL import Image
try:
    import emoji
except ImportError:
    pip_install("emoji")
    import emoji

# --- API 和图片处理辅助函数 ---

API_ENDPOINT = "https://tenor.googleapis.com/v2/featured"
API_KEY = "AIzaSyACvEq5cnT7AcHpDdj64SE3TJZRhW-iHuo"
CLIENT_KEY = "emoji_kitchen_funbox"


def extract_emojis(text: str) -> Tuple[Optional[str], Optional[str]]:
    """【代码修正处】使用 emoji 库从输入文本中提取前两个表情符号"""
    emoji_list = emoji.distinct_emoji_list(text)
    if len(emoji_list) >= 2:
        return emoji_list[0], emoji_list[1]
    return None, None


async def get_mixed_emoji_url(emoji1: str, emoji2: str) -> Optional[str]:
    """调用 API 获取融合后的表情图片 URL"""
    params = {
        "key": API_KEY,
        "client_key": CLIENT_KEY,
        "q": f"{emoji1}_{emoji2}",
        "collection": "emoji_kitchen_v6",
        "contentfilter": "high"
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(API_ENDPOINT, params=params) as response:
                if response.status != 200:
                    return None
                data = await response.json()
                if data.get("results"):
                    return data["results"][0]["media_formats"]["png_transparent"]["url"]
                return None
    except Exception:
        return None


def convert_png_to_webp_sticker(image_bytes: BytesIO) -> BytesIO:
    """将 PNG 图片数据转换为 512xN 的 webp 贴纸格式"""
    image = Image.open(image_bytes)
    image.thumbnail((512, 512))
    output_buffer = BytesIO()
    output_buffer.name = "sticker.webp"
    image.save(output_buffer, "WEBP")
    output_buffer.seek(0)
    return output_buffer


# --- PagerMaid 监听器 ---

@listener(
    command="emoji_kitchen",
    description="将两个表情符号融合成一张贴纸。",
    parameters="<表情1> <表情2>"
)
async def emoji_kitchen(message: Message):
    """处理表情融合命令"""
    text = ' '.join(message.parameter)
    if not text:
        return await message.edit(
            "ℹ️ <b>表情厨房</b>\n\n"
            f"<code>-{html.escape(alias_command('emoji_kitchen'))} 😂😍</code>\n"
            f"<code>-{html.escape(alias_command('emoji_kitchen'))} 😂 😍</code>\n\n"
            "输入两个表情符号，空格可省略。",
            parse_mode='html'
        )

    emoji1, emoji2 = extract_emojis(text)

    if not (emoji1 and emoji2):
        return await message.edit(
            "❌ 未识别到两个有效的表情符号。\n"
            f"示例：<code>-{html.escape(alias_command('emoji_kitchen'))} 😂 😍</code>",
            parse_mode='html'
        )

    await message.edit(f"⏳ 正在融合 {emoji1} + {emoji2} ...")

    image_url = await get_mixed_emoji_url(emoji1, emoji2)

    if not image_url:
        return await message.edit(
            f"🤷‍♀️ 无法融合 {emoji1} 和 {emoji2}。\n\n"
            "这可能是一对不受支持的组合，请尝试其他表情。",
            parse_mode='html'
        )

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(image_url) as response:
                if response.status != 200:
                    raise ValueError("无法下载融合后的图片。")
                image_data = BytesIO(await response.read())

        sticker_buffer = await asyncio.to_thread(convert_png_to_webp_sticker, image_data)
        await message.reply(file=sticker_buffer)
        await message.delete()

    except Exception as e:
        await message.edit(f"❌ <b>处理失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')