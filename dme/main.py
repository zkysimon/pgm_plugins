# -*- coding: utf-8 -*-
import asyncio
import base64
import html
import io
import random

from pagermaid.listener import listener
from pagermaid.utils import alias_command
from pagermaid.enums import Message
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

from telethon import types
from telethon.errors import FloodWaitError, MessageNotModifiedError

TROLL_TEXT = "兄嘚?你防撤回尼玛呢?"

# 内嵌的 640x360 PNG（约 6KB，16 色调色板），不依赖第三方图床，也不需要中文字体
TROLL_IMAGE_B64 = """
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
UZC9D1IoAAAAAElFTkSuQmCC
"""
TROLL_IMAGE_BYTES = base64.b64decode(TROLL_IMAGE_B64)

FORCE_THRESHOLD = 50

# 并发编辑数量：太高容易触发 FloodWait，太低则速度上不去
CONCURRENCY_LIMIT = 4
# Telegram 单次 deleteMessages 最多支持 100 条
DELETE_BATCH_SIZE = 100

# 明确不适合尝试改图的媒体类型（其余消息都先尝试改图）
_IMAGE_NON_EDITABLE_MEDIA_TYPES = (
    types.MessageMediaContact,
    types.MessageMediaGeo,
    types.MessageMediaGeoLive,
    types.MessageMediaVenue,
    types.MessageMediaGame,
    types.MessageMediaInvoice,
    types.MessageMediaPoll,
    types.MessageMediaDice,
    types.MessageMediaStory,
    types.MessageMediaWebPage,
)

# 明确不可编辑文字的媒体类型（尝试也会失败）
_TEXT_NON_EDITABLE_MEDIA_TYPES = (
    types.MessageMediaContact,
    types.MessageMediaGeo,
    types.MessageMediaGeoLive,
    types.MessageMediaVenue,
    types.MessageMediaGame,
    types.MessageMediaInvoice,
    types.MessageMediaPoll,
    types.MessageMediaDice,
    types.MessageMediaStory,
)


async def safe_sleep_floodwait(exc: Exception) -> bool:
    """如果是 FloodWait，则等待后返回 True，否则返回 False。"""
    if isinstance(exc, FloodWaitError):
        # 加一点抖动，避免并发任务在同一时刻集中重试
        await asyncio.sleep(exc.seconds + 1 + random.random())
        return True
    return False


async def prepare_troll_media(client):
    """
    上传一次内嵌的防撤回图片，返回可复用的 InputMedia。
    图片直接来自源码里的 base64，不联网、不落盘，也无需中文字体。
    """
    try:
        uploaded = await client.upload_file(io.BytesIO(TROLL_IMAGE_BYTES))
    except Exception:
        return None
    return types.InputMediaUploadedPhoto(file=uploaded)


def parse_args(raw_params):
    """
    解析参数：
    dme 10
    dme 100 -f
    dme 100 --force
    """
    count = None
    force = False

    for p in raw_params:
        p = p.strip()
        if not p:
            continue
        if p in ("-f", "--force"):
            force = True
            continue
        if count is None:
            count = int(p)
        else:
            raise ValueError("too many args")

    if count is None:
        count = 1

    return count, force


def _topic_id(message: Message) -> int | None:
    """已知为话题群：1 是 General，None 是无法确认的话题。"""
    reply = getattr(message, "reply_to", None)
    if reply is None:
        return 1
    top = getattr(reply, "reply_to_top_id", None)
    target = getattr(reply, "reply_to_msg_id", None)
    if getattr(reply, "forum_topic", False):
        # 直接发到非 General 话题时，只有话题根 ID；
        # 回复话题内的消息时，top 才是话题根，不是被回复消息的 ID。
        topic = top if top is not None else target
        return topic if type(topic) is int and 0 < topic < message.id else None
    if top is not None or getattr(reply, "reply_to_peer_id", None) is not None:
        return None
    return 1


async def _scope(message: Message) -> int | None:
    """0 是普通会话；正数是话题 ID；None 时不执行删除。"""
    chat = getattr(message, "chat", None)
    if chat is None or getattr(chat, "min", False):
        try:
            chat = await message.get_chat()
        except Exception:
            return None
    if chat is None or getattr(chat, "min", False):
        return None
    if getattr(chat, "forum", False) or getattr(chat, "bot_forum_view", False):
        return _topic_id(message)
    if getattr(chat, "megagroup", False) and not hasattr(chat, "forum"):
        return None
    if getattr(getattr(message, "reply_to", None), "forum_topic", False):
        return None  # 会话信息与消息头矛盾，不扩大删除范围。
    return 0


def _matches_scope(msg, chat_id: int, scope: int) -> bool:
    if getattr(msg, "chat_id", None) != chat_id:
        return False
    if getattr(msg, "action", None) is not None:
        return False  # 不碰话题创建消息等服务消息。
    if scope == 0:
        return not getattr(getattr(msg, "reply_to", None), "forum_topic", False)
    return msg.id > scope and _topic_id(msg) == scope


async def fetch_own_messages(
    message: Message, count: int, *, scope: int, own_id: int,
):
    """
    一次性取够自己发送的历史消息：
    - 群组/频道里 from_user 由服务端过滤，limit 只统计命中项
    - 从命令消息之前开始找，够数即停，不再分页重试 + sleep
    - 话题群里只取当前话题；General 话题需要本地过滤掉其它话题
    """
    result = []
    kwargs = {
        "limit": count,
        "offset_id": message.id,
        "from_user": "me",
    }
    if scope > 1:
        kwargs["reply_to"] = scope
    elif scope == 1:
        # General 没有 thread id 可用，只能多取一些再本地过滤
        kwargs["limit"] = max(count * 10, 100)

    seen = set()
    async for msg in message.client.iter_messages(message.chat_id, **kwargs):
        if (
            not 0 < msg.id < message.id or msg.id in seen
            or getattr(msg, "sender_id", None) != own_id
            or not _matches_scope(msg, message.chat_id, scope)
        ):
            continue
        seen.add(msg.id)
        result.append(msg)
        if len(result) >= count:
            break

    return result


async def edit_to_image(msg, media) -> bool:
    """尝试编辑为图片。media 为预先上传好的可复用素材。"""
    if media is None:
        return False

    try:
        await msg.edit(file=media, text="")
        return True
    except MessageNotModifiedError:
        return True
    except Exception as e:
        if await safe_sleep_floodwait(e):
            try:
                await msg.edit(file=media, text="")
                return True
            except MessageNotModifiedError:
                return True
            except Exception:
                return False
        return False


async def edit_to_text(msg) -> bool:
    """尝试编辑为文本。"""
    try:
        await msg.edit(TROLL_TEXT)
        return True
    except MessageNotModifiedError:
        return True
    except Exception as e:
        if await safe_sleep_floodwait(e):
            try:
                await msg.edit(TROLL_TEXT)
                return True
            except MessageNotModifiedError:
                return True
            except Exception:
                return False
        return False


async def delete_msg(msg) -> bool:
    """尝试删除消息。"""
    try:
        await msg.delete()
        return True
    except Exception as e:
        if await safe_sleep_floodwait(e):
            try:
                await msg.delete()
                return True
            except Exception:
                return False
        return False


async def _delete_chunk(client, chat_id, message_ids: list) -> bool:
    """批量删除一批消息 ID，失败时返回 False 由调用方退化为逐条删除。"""
    try:
        await client.delete_messages(chat_id, message_ids)
        return True
    except Exception as e:
        if await safe_sleep_floodwait(e):
            try:
                await client.delete_messages(chat_id, message_ids)
                return True
            except Exception:
                return False
        return False


async def delete_messages_bulk(client, chat_id, msgs) -> set[int]:
    """
    按 Telegram 上限分批删除，把 N 次 delete 请求压缩成 N/100 次。
    某一批失败时，只对该批做逐条删除兜底。
    """
    deleted: set[int] = set()
    ids = [msg.id for msg in msgs]

    for start in range(0, len(ids), DELETE_BATCH_SIZE):
        chunk = ids[start:start + DELETE_BATCH_SIZE]
        if await _delete_chunk(client, chat_id, chunk):
            deleted.update(chunk)

    remaining = [msg for msg in msgs if msg.id not in deleted]
    if remaining:
        semaphore = asyncio.Semaphore(CONCURRENCY_LIMIT)

        async def delete_one(msg):
            async with semaphore:
                if await delete_msg(msg):
                    deleted.add(msg.id)

        await asyncio.gather(*(delete_one(msg) for msg in remaining))

    return deleted


def can_try_image_edit(msg) -> bool:
    """是否值得尝试改图——只跳过明显不适合的特殊媒体类型。"""
    if msg.media and isinstance(msg.media, _IMAGE_NON_EDITABLE_MEDIA_TYPES):
        return False
    return True


def can_try_text_edit(msg) -> bool:
    """是否值得尝试改文字——对明确不可编辑的媒体类型直接跳过。"""
    if msg.media and isinstance(msg.media, _TEXT_NON_EDITABLE_MEDIA_TYPES):
        return False
    return True


async def _silent_delete(msg):
    """静默删除消息，失败不抛出。"""
    try:
        await msg.delete()
    except Exception:
        pass


@listener(
    command="dme",
    description=(
        "编辑后删除自己最近发出的消息，只作用于当前话题或普通会话。\n\n"
        f"`{_HELP_PREFIX}{alias_command('dme')} [数量]`：删除最近指定数量的消息，默认 1 条\n"
        f"`{_HELP_PREFIX}{alias_command('dme')} <数量> -f`：超过 50 条时必须加 -f 或 --force 才会执行"
    ),
    parameters="[数量] [-f|--force]",
)
async def dme(message: Message):
    """快速编辑并删除自己发送的消息"""

    try:
        count, force = parse_args(message.parameter)
        if count <= 0:
            raise ValueError
    except (ValueError, IndexError):
        return await message.edit(
            f"❌ 请输入有效的正整数。\n用法：<code>-{html.escape(alias_command('dme'))} &lt;数量&gt; [-f|--force]</code>",
            parse_mode="html",
        )

    if count > FORCE_THRESHOLD and not force:
        return await message.edit(
            f"⚠️ 超过 {FORCE_THRESHOLD} 条消息，未执行删除。\n"
            "如确认要删除，请在原命令末尾加 <code>-f</code> 或 <code>--force</code> 后重发。",
            parse_mode="html",
        )

    client = message.client
    chat_id = message.chat_id
    scope = await _scope(message)
    if scope is None or chat_id is None:
        return await message.edit("❌ 无法确认当前聊天的话题范围，未执行删除。请稍后重试。")
    try:
        me = await client.get_me()
        if me is None or not me.id:
            raise ValueError("找不到当前账号")
    except Exception:
        return await message.edit("❌ 无法确认当前账号，未执行删除。请稍后重试。")

    topic_id = scope if scope > 1 else None
    try:
        messages_to_process = await fetch_own_messages(message, count, scope=scope, own_id=me.id)
    except Exception:
        return await message.edit("❌ 无法完整读取当前话题的消息，未执行删除。请稍后重试。")

    if not messages_to_process:
        try:
            notice = await client.send_message(
                chat_id,
                "🤷‍♀️ 未在近期找到您可以处理的自己消息。",
                reply_to=topic_id,
            )
            await asyncio.sleep(3)
            await notice.delete()
        except Exception:
            pass
        return

    troll_media = await prepare_troll_media(client)

    # 命令消息先删掉，与后续编辑并行，少等一个来回
    command_delete_task = asyncio.create_task(_silent_delete(message))

    edited_map: dict[int, bool] = {}
    semaphore = asyncio.Semaphore(CONCURRENCY_LIMIT)

    async def process(msg):
        async with semaphore:
            edited = False
            # 1. 先尝试改图（素材已上传，直接复用）
            if can_try_image_edit(msg):
                edited = await edit_to_image(msg, troll_media)
            # 2. 改图失败，再尝试改字
            if not edited and can_try_text_edit(msg):
                edited = await edit_to_text(msg)
            edited_map[msg.id] = edited

    await asyncio.gather(*(process(msg) for msg in messages_to_process))
    await command_delete_task

    # 3. 编辑完成后批量删除，避免逐条 delete 的往返开销
    deleted_ids = await delete_messages_bulk(client, chat_id, messages_to_process)

    # 4. 统计结果
    edited_ids = {msg_id for msg_id, ok in edited_map.items() if ok}
    edited_and_deleted = len(edited_ids & deleted_ids)
    edited_not_deleted = len(edited_ids - deleted_ids)
    deleted_only = len(deleted_ids - edited_ids)
    failed = len(messages_to_process) - len(edited_ids | deleted_ids)

    # 构建报告
    lines = ["✅ 操作完成"]
    lines.append(f"编辑并删除：<b>{edited_and_deleted}</b> 条")
    if edited_not_deleted:
        lines.append(f"已编辑未删除：<b>{edited_not_deleted}</b> 条")
    lines.append(f"仅删除：<b>{deleted_only}</b> 条")
    if failed:
        lines.append(f"失败：<b>{failed}</b> 条")

    try:
        final_report = await client.send_message(
            chat_id,
            "\n".join(lines),
            parse_mode="html",
            reply_to=topic_id,
        )
        await asyncio.sleep(5)
        await final_report.delete()
    except Exception:
        pass
