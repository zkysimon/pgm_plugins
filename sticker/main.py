# -*- coding: utf-8 -*-
import contextlib
import asyncio
import html
import shutil
import os
import zipfile
from io import BytesIO
from typing import Optional

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.services import bot, sqlite
from pagermaid.utils import safe_remove, pip_install, alias_command

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

from telethon.tl import types, functions

try:
    from PIL import Image
except ImportError:
    pip_install("Pillow")
    from PIL import Image


# ===============================
#   贴纸核心类
# ===============================

# 贴纸包最多 120 张，全部并发下载容易触发 FloodWait
DOWNLOAD_CONCURRENCY = 4


class StickerSaveError(Exception):
    pass


class StickerObject:

    def __init__(self, message: Message, replied: Optional[Message]):
        self.message = message
        self.replied = replied
        self.sticker = replied.sticker if replied and replied.sticker else None
        self.user = None
        self.pack_name = ""
        self.emoji = "😀"

        if self.sticker:
            for attr in self.sticker.attributes:
                if isinstance(attr, types.DocumentAttributeSticker):
                    self.emoji = attr.alt or "😀"
                    break

    @staticmethod
    def get_custom_pack():
        return sqlite.get("sticker.pack_name")

    @staticmethod
    def set_custom_pack(name: str):
        sqlite["sticker.pack_name"] = name

    @staticmethod
    def del_custom_pack():
        if "sticker.pack_name" in sqlite:
            del sqlite["sticker.pack_name"]

    async def get_pack_info(self, name: str):
        try:
            return await bot(functions.messages.GetStickerSetRequest(
                stickerset=types.InputStickerSetShortName(short_name=name),
                hash=0
            ))
        except Exception:
            return None

    async def prepare(self):
        self.user = await bot.get_me()

        if custom := self.get_custom_pack():
            self.pack_name = custom
            return

        pack_num = 1
        while True:
            if not self.user.username:
                raise StickerSaveError("自动创建贴纸包需要您设置用户名。")

            self.pack_name = f"{self.user.username}_{pack_num}"

            pack_info = await self.get_pack_info(self.pack_name)
            if not pack_info or pack_info.set.count < 120:
                break

            pack_num += 1

    async def process_pack(self, sticker_file):
        pack_info = await self.get_pack_info(self.pack_name)

        if not pack_info:
            await self.create_pack(sticker_file)
        else:
            await self.add_to_pack(sticker_file)

    async def add_to_pack(self, sticker_file):
        try:
            async with bot.conversation("Stickers", timeout=30) as conv:
                await conv.send_message("/addsticker")
                await conv.get_response()

                await conv.send_message(self.pack_name)
                response = await conv.get_response()

                if "Invalid" in response.text:
                    raise StickerSaveError("这个贴纸包不属于您。")

                if isinstance(sticker_file, BytesIO):
                    await conv.send_file(file=sticker_file)
                else:
                    await bot.forward_messages("Stickers", sticker_file.id, sticker_file.chat_id)

                response = await conv.get_response()

                if "Thanks" not in response.text and "Alright" not in response.text:
                    raise StickerSaveError(f"贴纸包类型不匹配: {response.text}")

                await conv.send_message(self.emoji)
                await conv.get_response()

                await conv.send_message("/done")

        except asyncio.TimeoutError:
            raise StickerSaveError("与 @Stickers 对话超时。")
        except Exception as e:
            raise StickerSaveError(f"与 @Stickers 对话出错: {e}")

    async def create_pack(self, sticker_file):
        temp_msg = None
        try:
            if isinstance(sticker_file, BytesIO):
                if not sticker_file.getbuffer().nbytes:
                    raise StickerSaveError("贴纸文件为空，已取消上传。")
                # Telethon 从文件的当前位置读取上传内容。
                sticker_file.seek(0)
                temp_msg = await bot.send_file("me", sticker_file, force_document=True)
                document = temp_msg.document
            else:
                # 复用 Telegram 上的贴纸文档，不需要下载并重新上传。
                document = sticker_file.sticker

            if document is None:
                raise StickerSaveError("无法获取贴纸文件，请重试。")

            sticker_item = types.InputStickerSetItem(
                document=types.InputDocument(
                    id=document.id,
                    access_hash=document.access_hash,
                    file_reference=document.file_reference
                ),
                emoji=self.emoji
            )

            await bot(functions.stickers.CreateStickerSetRequest(
                user_id=self.user.id,
                title=f"@{self.user.username} 的私藏",
                short_name=self.pack_name,
                stickers=[sticker_item]
            ))
        except StickerSaveError:
            raise
        except Exception as e:
            raise StickerSaveError(f"创建贴纸包失败: {e}") from e
        finally:
            if temp_msg is not None:
                with contextlib.suppress(Exception):
                    await temp_msg.delete()


# ===============================
#   图片处理
# ===============================

def resize_image_sync(image_bytes: BytesIO) -> BytesIO:
    image = Image.open(image_bytes)
    # Telegram 要求：一边必须恰好 512px，另一边 ≤ 512px
    max_dim = 512
    if image.width >= image.height:
        new_w = max_dim
        new_h = max(1, int(image.height * max_dim / image.width))
    else:
        new_h = max_dim
        new_w = max(1, int(image.width * max_dim / image.height))
    image = image.resize((new_w, new_h), Image.LANCZOS)
    output = BytesIO()
    output.name = "sticker.webp"
    image.save(output, "WEBP")
    output.seek(0)
    return output


def sticker_to_pic_sync(sticker_bytes: BytesIO) -> BytesIO:
    image = Image.open(sticker_bytes)
    output = BytesIO()
    output.name = "sticker.png"
    image.save(output, "PNG")
    output.seek(0)
    return output


def get_sticker_set_input(document):
    for attr in getattr(document, "attributes", []):
        if isinstance(attr, types.DocumentAttributeSticker):
            return attr.stickerset
    return None


def zip_directory(directory_path: str, zip_path: str):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for root, _, files in os.walk(directory_path):
            for file_name in files:
                file_path = os.path.join(root, file_name)
                arcname = os.path.relpath(file_path, os.path.dirname(directory_path))
                zip_file.write(file_path, arcname)


async def download_sticker_pack(message: Message, sticker_document):
    sticker_set_input = get_sticker_set_input(sticker_document)
    if not sticker_set_input or isinstance(sticker_set_input, types.InputStickerSetEmpty):
        return await message.edit("❌ 回复的贴纸不属于任何贴纸包。")

    try:
        sticker_set = await bot(functions.messages.GetStickerSetRequest(
            stickerset=sticker_set_input,
            hash=0,
        ))
    except Exception:
        return await message.edit("❌ 无法获取这个贴纸包。")

    short_name = sticker_set.set.short_name
    pack_dir = os.path.join("data", "sticker", short_name)
    pack_file = os.path.join(pack_dir, "pack.txt")
    os.makedirs(pack_dir, exist_ok=True)

    with contextlib.suppress(FileNotFoundError):
        os.remove(pack_file)

    emojis = {}
    for pack in sticker_set.packs:
        for document_id in pack.documents:
            emojis[document_id] = emojis.get(document_id, "") + pack.emoticon

    file_ext = "webp"
    if getattr(sticker_document, "mime_type", "") == "video/webm":
        file_ext = "webm"
    elif getattr(sticker_document, "mime_type", "") == "application/x-tgsticker":
        file_ext = "tgs"

    semaphore = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)

    async def download_one(index, document):
        file_name = f"{index:03d}.{file_ext}"
        path = os.path.join(pack_dir, file_name)
        async with semaphore:
            result = await bot.download_media(document, file=path)
        if not result or not os.path.isfile(path):
            raise RuntimeError(f"下载失败: {file_name}")
        return f"{{'image_file': '{file_name}','emojis':{emojis.get(document.id, '')!r}}},"

    await message.edit(f"⏳ 正在下载贴纸包 `{short_name}`，共 {sticker_set.set.count} 张...")
    results = await asyncio.gather(*[
        download_one(index, document)
        for index, document in enumerate(sticker_set.documents)
    ], return_exceptions=True)
    lines = [result for result in results if isinstance(result, str)]
    failed = len(results) - len(lines)

    if not lines:
        shutil.rmtree(pack_dir, ignore_errors=True)
        return await message.edit("❌ 所有贴纸下载失败，已取消打包。")

    # 一次性按顺序写入，避免并发 append 造成内容交错或顺序错乱
    with open(pack_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    if failed:
        await message.edit(f"⚠️ {failed} 张贴纸下载失败，正在打包其余 {len(lines)} 张...")
    else:
        await message.edit("⏳ 下载完成，正在打包上传…")

    zip_path = os.path.join("data", "sticker", f"{short_name}.zip")
    await asyncio.to_thread(zip_directory, pack_dir, zip_path)

    try:
        await bot.send_file(message.chat_id, zip_path, caption=short_name, reply_to=message.id)
    finally:
        safe_remove(zip_path)
        shutil.rmtree(pack_dir, ignore_errors=True)

    await message.delete()


# ===============================
#   -s 命令
# ===============================

@listener(
    command="s",
    description=(
        "收藏贴纸、图片，或设置个人贴纸包。\n\n"
        f"`{_HELP_PREFIX}{alias_command('s')}`：回复贴纸或图片时收藏；未回复时查看当前贴纸包\n"
        f"`{_HELP_PREFIX}{alias_command('s')} &lt;贴纸包名&gt;`：未回复时设置默认贴纸包，使用短名称\n"
        f"`{_HELP_PREFIX}{alias_command('s')} cancel`：未回复时恢复默认贴纸包"
    ),
    parameters="[贴纸包名|cancel]",
)
async def sticker_add(message: Message):
    replied = await message.get_reply_message()

    # 回复贴纸或图片
    if replied and (replied.sticker or replied.photo):

        await message.edit("⏳ 正在收藏贴纸…")

        try:
            sticker_obj = StickerObject(message, replied)

            if replied.photo:
                image_bytes = await replied.download_media(file=bytes)
                if not image_bytes:
                    raise StickerSaveError("未能下载图片，请重新发送图片后再试。")
                final_file = await asyncio.to_thread(resize_image_sync, BytesIO(image_bytes))
            else:
                final_file = replied

            await sticker_obj.prepare()
            await sticker_obj.process_pack(final_file)

            pack_link = f"[{sticker_obj.pack_name}](https://t.me/addstickers/{sticker_obj.pack_name})"
            await message.edit(f"✅ 贴纸已成功收藏到 {pack_link}！", link_preview=False)

        except StickerSaveError as e:
            await message.edit(f"❌ 收藏失败： `{str(e)}`")
        except Exception as e:
            await message.edit(f"❌ 未知错误: `{repr(e)}`")

        await asyncio.sleep(5)
        await message.delete()
        return

    # 无回复时：显示帮助或设置贴纸包
    if not message.parameter:
        pack_name = StickerObject.get_custom_pack()
        command = html.escape(alias_command("s"))
        current = f"当前自定义贴纸包：<code>{html.escape(pack_name)}</code>" if pack_name else "未设置自定义贴纸包。"
        text = (
            "ℹ️ <b>贴纸包设置</b>\n\n"
            f"{current}\n\n"
            f"<code>-{command} &lt;贴纸包名&gt;</code>：选择贴纸包\n"
            f"<code>-{command} cancel</code>：恢复默认"
        )
        return await message.edit(text, parse_mode="html")

    cmd = message.parameter[0]

    if cmd.lower() == "cancel":
        StickerObject.del_custom_pack()
        await message.edit("✅ 已取消自定义贴纸包。")
    else:
        await message.edit(f"⏳ 正在检查贴纸包 `{cmd}`...")
        try:
            pack_info = await bot(functions.messages.GetStickerSetRequest(
                stickerset=types.InputStickerSetShortName(short_name=cmd),
                hash=0
            ))
            if pack_info.set.count >= 120:
                return await message.edit("❌ 此贴纸包已满 (120张)。")

            StickerObject.set_custom_pack(cmd)
            await message.edit(f"✅ 默认贴纸包已设置为 `{cmd}`")
        except Exception:
            return await message.edit("❌ 无法访问此贴纸包，请确认名称或权限。")

    await asyncio.sleep(5)
    await message.delete()


# ===============================
#   图片转贴纸
# ===============================

@listener(
    command="pts",
    description=(
        "把图片制作成贴纸。\n\n"
        f"`{_HELP_PREFIX}{alias_command('pts')}`：回复一张图片，发送转换后的贴纸"
    ),
)
async def sticker_make(message: Message):
    replied = await message.get_reply_message()

    if not (replied and replied.photo):
        return await message.edit("❌ 请回复一张图片。")

    await message.edit("⏳ 正在制作贴纸…")

    try:
        image_bytes = await replied.download_media(file=BytesIO())
        sticker_bytes = await asyncio.to_thread(resize_image_sync, image_bytes)
        await replied.reply(file=sticker_bytes)
        await message.delete()
    except Exception as e:
        await message.edit(f"❌ 制作失败： `{str(e)}`")


# ===============================
#   贴纸转图片
# ===============================

@listener(
    command="stp",
    description=(
        "把静态贴纸转换成图片。\n\n"
        f"`{_HELP_PREFIX}{alias_command('stp')}`：回复一张静态 WebP 贴纸，发送转换后的图片"
    ),
)
async def sticker_to_img(message: Message):
    replied = await message.get_reply_message()

    if not (replied and replied.sticker and replied.sticker.mime_type == "image/webp"):
        return await message.edit("❌ 请回复一张静态贴纸。")

    await message.edit("⏳ 正在转换图片…")

    try:
        sticker_bytes = await replied.download_media(file=BytesIO())
        image_bytes = await asyncio.to_thread(sticker_to_pic_sync, sticker_bytes)
        await replied.reply(file=image_bytes)
        await message.delete()
    except Exception as e:
        await message.edit(f"❌ 转换失败： `{str(e)}`")


@listener(
    command="getstickers",
    description=(
        "把贴纸所在的整包导出为 ZIP 文件。\n\n"
        f"`{_HELP_PREFIX}{alias_command('getstickers')}`：回复包内任一张贴纸，下载并发送整包"
    ),
)
async def get_stickers(message: Message):
    os.makedirs(os.path.join("data", "sticker"), exist_ok=True)

    replied = await message.get_reply_message()
    sticker_document = None
    if replied and replied.sticker:
        sticker_document = replied.sticker
    elif message.sticker:
        sticker_document = message.sticker

    if not sticker_document:
        return await message.edit("❌ 请回复一张贴纸。")

    await download_sticker_pack(message, sticker_document)
