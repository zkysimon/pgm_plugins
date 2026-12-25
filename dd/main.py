# -*- coding: utf-8 -*-
import asyncio
import html
import time

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.utils import logs, alias_command
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)
from telethon.errors import FloodWaitError
from telethon.utils import get_peer_id

# Telegram 单次 deleteMessages 最多 100 条
DELETE_BATCH_SIZE = 100
# 批次之间的间隔，降低触发 FloodWait 的概率
BATCH_INTERVAL = 0.2
# 进度刷新间隔（秒），避免频繁 edit
PROGRESS_INTERVAL = 1.5
# 仅 FloodWait 值得重试
DELETE_RETRIES = 3
# 超过这个秒数的 FloodWait 直接中止，避免命令挂起太久
FLOODWAIT_MAX = 300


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


def _real_reply_id(message: Message) -> int | None:
    """返回真正的被回复消息 ID；话题根消息不算回复。"""
    reply = getattr(message, "reply_to", None)
    if reply is None:
        return None
    msg_id = getattr(reply, "reply_to_msg_id", None)
    if not msg_id:
        return None
    if getattr(reply, "forum_topic", False) and getattr(
        reply, "reply_to_top_id", None
    ) is None:
        return None
    return msg_id


async def _safe_edit(message: Message, text: str) -> None:
    """编辑消息，失败不抛出。"""
    try:
        await message.edit(text)
    except Exception:
        pass


async def _safe_delete(message: Message) -> None:
    """删除消息，失败不抛出。"""
    try:
        await message.delete()
    except Exception:
        pass


async def _delete_batch(client, chat_id: int, message_ids: list):
    """
    删除一批消息，遇 FloodWait 等待后重试。
    成功返回 True，失败返回 False，FloodWait 过长需要中止时返回 None。
    """
    for attempt in range(DELETE_RETRIES):
        try:
            await client.delete_messages(chat_id, message_ids)
            return True
        except FloodWaitError as e:
            if e.seconds > FLOODWAIT_MAX:
                logs.error(f"[dd] FloodWait {e.seconds}s 过长，中止删除")
                return None
            wait = e.seconds + 1
            logs.warning(
                f"[dd] FloodWait {e.seconds}s，等待 {wait}s 后重试"
                f"（{attempt + 1}/{DELETE_RETRIES}）"
            )
            await asyncio.sleep(wait)
        except Exception as e:
            logs.error(f"[dd] 删除 {len(message_ids)} 条消息失败：{e}")
            return False
    return False


async def fetch_own_message_ids(
    client, chat_id: int, start_id: int, end_id: int, status: Message = None,
    *, scope: int, own_id: int,
) -> list:
    """
    取出 [end_id, start_id) 区间内自己发送的消息 ID，按从新到旧排列。

    - offset_id=start_id 排除命令消息本身
    - min_id=end_id-1 让被回复的目标消息（如果是自己发的）也被包含，
      同时让迭代在越过目标后立刻停止，不再多扫一批
    - limit 用 ID 跨度做上界：小范围不会触发 Telethon 的 1s/100 条限速，
      大范围则自动限速，避免 FloodWait
    - 话题接口仅缩小扫描范围；本地仍逐条确认话题、会话和发送者
    - 失败时直接抛出，由调用方中止，避免只删掉一半还报"成功"
    """
    message_ids = []
    last_edit = time.monotonic()

    kwargs = {
        "limit": max(start_id - end_id, 1),
        "offset_id": start_id,
        "min_id": end_id - 1,
        "from_user": "me",
    }
    if scope > 1:
        kwargs["reply_to"] = scope

    async for msg in client.iter_messages(chat_id, **kwargs):
        if (
            not end_id <= msg.id < start_id
            or getattr(msg, "sender_id", None) != own_id
            or not _matches_scope(msg, chat_id, scope)
        ):
            continue
        message_ids.append(msg.id)

        # 大区间扫描可能持续很久，定期给个反馈（顺带拉长请求间隔）
        if status is not None:
            now = time.monotonic()
            if now - last_edit >= PROGRESS_INTERVAL * 2:
                last_edit = now
                await _safe_edit(
                    status, f"🔍 正在统计… 已找到 {len(message_ids)} 条"
                )

    # 网络抖动时 Telethon 偶尔会返回重复 ID
    return list(dict.fromkeys(message_ids))


@listener(
    is_plugin=True,
    outgoing=True,
    ignore_edited=True,
    command="dd",
    description=(
        "按消息范围删除自己发出的消息，只作用于当前话题或普通会话。\n\n"
        f"`{_HELP_PREFIX}{alias_command('dd')}`：回复范围的起点，从那条消息到本命令之间只删自己的消息"
    ),
)
async def delete_down(message: Message):
    """回复某消息，删除从最新自己消息到该消息之间所有自己的消息。"""

    target_id = _real_reply_id(message)
    if not target_id:
        return await message.edit(
            f"❌ 请回复一条目标消息。\n用法：<code>-{html.escape(alias_command('dd'))}</code>",
            parse_mode="html",
        )

    # 跨会话回复（如频道评论）里的 msg_id 属于另一个会话，直接拒绝，避免误删
    reply_peer = getattr(getattr(message, "reply_to", None), "reply_to_peer_id", None)
    if reply_peer is not None and get_peer_id(reply_peer) != message.chat_id:
        return await message.edit("❌ 目标消息来自其它会话，已取消删除。")

    # ID 必须严格小于命令消息，否则区间为空或方向错误
    if target_id >= message.id:
        return await message.edit("❌ 目标消息不在命令消息之前，已取消删除。")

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

    if scope:
        try:
            target = await client.get_messages(chat_id, ids=target_id)
            if target is None or target.id != target_id or not _matches_scope(target, chat_id, scope):
                return await message.edit("❌ 目标消息不在当前话题或是服务消息，未执行删除。")
        except Exception:
            return await message.edit("❌ 无法核实目标消息属于当前话题，未执行删除。")

    await _safe_edit(message, "⏳ 正在统计待删除消息…")

    try:
        message_ids = await fetch_own_message_ids(
            client, chat_id, message.id, target_id, status=message,
            scope=scope, own_id=me.id,
        )
    except Exception as e:
        logs.error(f"[dd] 拉取待删除消息失败：{e}")
        await _safe_edit(message, "❌ 拉取消息失败，已取消删除。")
        await asyncio.sleep(5)
        await _safe_delete(message)
        return

    total = len(message_ids)
    if not total:
        await _safe_edit(message, "🤷 该区间内没有你自己发送的消息。")
        await asyncio.sleep(3)
        await _safe_delete(message)
        return

    deleted = 0
    failed = 0
    last_edit = 0.0

    for start in range(0, total, DELETE_BATCH_SIZE):
        batch = message_ids[start:start + DELETE_BATCH_SIZE]
        ok = await _delete_batch(client, chat_id, batch)
        if ok is None:
            # FloodWait 过长，剩余批次不再尝试
            failed = total - deleted
            break
        if ok:
            deleted += len(batch)
        else:
            failed += len(batch)

        has_next = start + DELETE_BATCH_SIZE < total
        if has_next:
            now = time.monotonic()
            if now - last_edit >= PROGRESS_INTERVAL:
                last_edit = now
                await _safe_edit(
                    message, f"🗑 正在删除… {deleted + failed}/{total}"
                )
            # 批次之间短歇，降低触发 FloodWait 的概率
            await asyncio.sleep(BATCH_INTERVAL)

    logs.info(f"[dd] chat={chat_id} 删除完成：成功 {deleted}，失败 {failed}")

    if not deleted:
        report = f"❌ 删除失败（{failed} 条）"
    else:
        report = f"✅ 已删除 {deleted} 条自己的消息"
        if failed:
            report += f"，{failed} 条失败"
    await _safe_edit(message, report)
    await asyncio.sleep(5)
    await _safe_delete(message)
