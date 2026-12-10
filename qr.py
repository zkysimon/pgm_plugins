# -*- coding: utf-8 -*-
import html
import asyncio
from io import BytesIO

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.utils import pip_install, alias_command

# 使用 try...except ImportError 的方式安装依赖
try:
    import pyqrcode
    import png
    from pyzbar import pyzbar
    from PIL import Image
except ImportError:
    pip_install("pyqrcode")
    pip_install("pypng")
    pip_install("pyzbar")
    pip_install("Pillow")
    import pyqrcode
    import png
    from pyzbar import pyzbar
    from PIL import Image


# --- 编码/解码 核心函数 ---

def encode_qr(text: str) -> BytesIO:
    """将文本编码为二维码图片 (PNG)，并返回内存中的图片数据"""
    qr_code = pyqrcode.create(text, error="L", encoding="utf-8")
    buffer = BytesIO()
    # 【代码修正处】为内存中的文件命名，以便 Telegram 正确识别为图片
    buffer.name = 'qrcode.png'
    qr_code.png(buffer, scale=6)
    buffer.seek(0)
    return buffer


def decode_qr(image_buffer: BytesIO) -> list:
    """从图片数据中解码二维码，返回所有结果的列表 (同步函数)"""
    image = Image.open(image_buffer)
    decoded_objects = pyzbar.decode(image)
    return [obj.data.decode('utf-8') for obj in decoded_objects]


@listener(
    command="qr",
    description="生成或解码二维码。",
    parameters="<文本内容> 或 回复图片/文本"
)
async def qr_code_manager(message: Message):
    """主处理函数，根据上下文自动编码或解码"""
    text_to_encode = ' '.join(message.parameter)
    replied = await message.get_reply_message()

    # 1. 优先处理命令后的文本 (编码)
    if text_to_encode:
        await message.edit("⏳ 正在生成二维码...")
        try:
            image_buffer = encode_qr(text_to_encode)
            await message.reply(file=image_buffer)
            await message.delete()
        except Exception as e:
            await message.edit(f"❌ <b>生成二维码失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')
        return

    # 2. 检查消息本身或回复中是否附带媒体文件 (解码)
    media_to_decode = message.photo or message.sticker or message.document
    if not media_to_decode and replied:
        media_to_decode = replied.photo or replied.sticker or replied.document

    if media_to_decode:
        await message.edit("⏳ 正在解码二维码...")
        try:
            image_buffer = await message.client.download_media(media_to_decode, file=BytesIO())
            decoded_data = await asyncio.to_thread(decode_qr, image_buffer)

            if decoded_data:
                result_text = "\n\n".join(f"<code>{html.escape(data)}</code>" for data in decoded_data)
                await message.edit(f"✅ <b>成功解码二维码:</b>\n\n{result_text}", parse_mode='html')
            else:
                await message.edit("🤷‍♀️ 未在此图片中识别到二维码。")
        except Exception as e:
            await message.edit(f"❌ <b>解码失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')
        return

    # 3. 检查回复的是否是纯文本 (编码)
    if replied and replied.text:
        await message.edit("⏳ 正在生成二维码...")
        try:
            image_buffer = encode_qr(replied.text)
            await replied.reply(file=image_buffer)
            await message.delete()
        except Exception as e:
            await message.edit(f"❌ <b>生成二维码失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')
        return

    # 4. 如果没有任何有效输入，显示帮助信息
    await message.edit(
        "ℹ️ <b>QR 工具使用方法:</b>\n\n"
        f"• <code>-{html.escape(alias_command('qr'))} &lt;文本&gt;</code>\n  (将文本转为二维码)\n\n"
        f"• 回复文本消息使用 <code>-{html.escape(alias_command('qr'))}</code>\n  (将消息内容转为二维码)\n\n"
        f"• 回复图片/贴纸使用 <code>-{html.escape(alias_command('qr'))}</code>\n  (解码图中的二维码)",
        parse_mode='html'
    )