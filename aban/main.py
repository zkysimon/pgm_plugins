# -*- coding: utf-8 -*-
from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.services import sqlite
from pagermaid.utils import logs, alias_command

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)
from telethon.tl.functions.channels import EditBannedRequest, GetParticipantRequest, DeleteParticipantHistoryRequest
from telethon.tl.types import ChatBannedRights
from telethon.utils import get_input_channel, get_input_peer, get_peer_id
from telethon.errors import (
    ChatAdminRequiredError,
    MessageTooLongError,
    MessageNotModifiedError,
    FloodWaitError,
    UserNotParticipantError,
)
from datetime import datetime, timedelta, timezone
import asyncio
import html
import json
import time
import contextlib

# 配置常量
PARALLEL_LIMIT = 8  # 跨群解析/批量操作的并发度
AUTO_DELETE_DELAY = 14  # 自动删除消息延迟（秒）
GROUPS_CACHE_TTL = 3600  # 群组缓存有效期（秒）
CACHE_KEY = "aban.groups"
CACHE_VERSION = 2

# 模块级缓存
_my_id = None  # 当前账号 ID（整个会话不变）
_groups_cache = {
    "data": None,
    "timestamp": 0.0,
}
_groups_lock = None
_delete_tasks = {}

# 跨群命令集合（不受 is_group 限制）
CROSS_GROUP_COMMANDS = {"sb", "unsb"}


# ==================== 基础工具 ====================

def _get_groups_lock() -> asyncio.Lock:
    global _groups_lock
    if _groups_lock is None:
        _groups_lock = asyncio.Lock()
    return _groups_lock


async def _get_my_id(client) -> int:
    """获取并缓存当前账号 ID"""
    global _my_id
    if _my_id is None:
        me = await client.get_me()
        _my_id = me.id
    return _my_id


async def _floodwait_call(factory, retries=4):
    """执行 Telegram 请求，遇 FloodWait 等待后重试"""
    last = None
    for i in range(retries):
        try:
            return await factory()
        except FloodWaitError as e:
            last = e
            logs.warning(f"[aban] FloodWait {e.seconds}s (retry {i + 1}/{retries})")
            await asyncio.sleep(e.seconds + 1)
    if last:
        raise last


async def smart_edit(message: Message, text: str, delete_after: int = AUTO_DELETE_DELAY) -> Message:
    """编辑消息，可选延迟自动删除。重复 edit 会取消上一次删除任务。"""
    try:
        await message.edit(text, parse_mode="html")
    except (MessageNotModifiedError, MessageTooLongError):
        pass
    except Exception as e:
        logs.error(f"[aban] Edit error: {e}")

    key = id(message)
    old = _delete_tasks.pop(key, None)
    if old and not old.done():
        old.cancel()

    if delete_after > 0:
        task = asyncio.create_task(_auto_delete(message, delete_after, key))
        _delete_tasks[key] = task
    return message


async def _auto_delete(message: Message, delay: int, key) -> None:
    try:
        await asyncio.sleep(delay)
        await message.delete()
    except asyncio.CancelledError:
        return
    except Exception:
        pass
    finally:
        _delete_tasks.pop(key, None)


def _utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_args(parameter) -> list:
    if isinstance(parameter, str):
        return parameter.split() if parameter else []
    elif isinstance(parameter, list):
        return parameter
    return []


# ==================== 用户解析 ====================

async def safe_get_entity(client, target):
    """安全获取用户实体"""
    try:
        target_str = str(target)
        if target_str.startswith("@"):
            return await _floodwait_call(lambda: client.get_entity(target))
        elif target_str.lstrip("-").isdigit():
            uid = int(target)
            return await _floodwait_call(lambda: client.get_entity(uid))
        else:
            return None
    except Exception as e:
        logs.error(f"[aban] Get entity error for {target}: {e}")
        return None


def _is_real_reply(message: Message) -> bool:
    """判断是否是真正的“回复某条消息”。

    话题群里，普通发言的 reply_to_msg_id 也会指向话题根消息，
    不能把它当成用户回复，否则 ban/mute 会误伤话题创建者。
    """
    reply = getattr(message, "reply_to", None)
    if reply is None or not getattr(reply, "reply_to_msg_id", None):
        return False
    if getattr(reply, "forum_topic", False) and getattr(
        reply, "reply_to_top_id", None
    ) is None:
        return False
    return True


async def _user_from_reply(message: Message):
    """从回复消息解析目标用户。返回 (user, uid) 或 (None, None)。"""
    try:
        if not _is_real_reply(message):
            return None, None
        reply_msg = await message.get_reply_message()
        if not reply_msg or getattr(reply_msg, "action", None) is not None:
            return None, None
        from_id = getattr(reply_msg, "from_id", None)
        if from_id is not None:
            target_uid = get_peer_id(from_id)
        else:
            target_uid = reply_msg.sender_id
        if target_uid:
            return reply_msg.sender, target_uid
    except Exception:
        pass
    return None, None


async def get_target_user(client, message: Message, args: list):
    """获取目标用户（支持频道马甲身份）
    有回复时优先用被回复对象，参数全部视为附加参数（原因/时长）。
    返回 (user, uid, extra_args, error_msg)。
    """
    reply_user, reply_uid = await _user_from_reply(message)
    if reply_uid:
        return reply_user, reply_uid, args, None

    if args:
        raw = str(args[0])
        extra = args[1:]
        if raw.startswith("@"):
            entity = await safe_get_entity(client, raw)
            return entity, (entity.id if entity else None), extra, None
        if raw.lstrip("-").isdigit():
            user_id = int(raw)
            entity = await safe_get_entity(client, user_id)
            return entity, user_id, extra, None
        return None, None, [], "❌ 不支持不带 @ 的用户名\n\n请使用 <code>@用户名</code> 或 <code>数字ID</code>"

    return None, None, [], None


def _reason_from(extra_args, default: str) -> str:
    return " ".join(extra_args) if extra_args else default


def _mute_params(extra_args):
    minutes = 60
    reason = "违规发言"
    if extra_args:
        if extra_args[0].isdigit():
            minutes = max(1, min(int(extra_args[0]), 1440))
            if len(extra_args) > 1:
                reason = " ".join(extra_args[1:])
        else:
            reason = " ".join(extra_args)
    return minutes, reason


def format_user(user, user_id):
    """格式化用户显示（已做 HTML 转义）"""
    if user and hasattr(user, "first_name"):
        name = user.first_name or str(user_id)
        if getattr(user, "last_name", None):
            name += f" {user.last_name}"
        if getattr(user, "username", None):
            name += f" (@{user.username})"
        return html.escape(name)
    elif user and hasattr(user, "title"):
        title = user.title
        if getattr(user, "username", None):
            title += f" (@{user.username})"
        return html.escape(f"频道: {title}")
    return html.escape(str(user_id))


# ==================== 权限检查 ====================

async def check_permissions(client, chat_id: int) -> bool:
    """检查机器人在指定群组是否有封禁权限"""
    try:
        my_id = await _get_my_id(client)
        perms = await _floodwait_call(lambda: client.get_permissions(chat_id, my_id))
        return bool(perms and perms.ban_users)
    except Exception:
        return False


async def is_admin(client, chat_id: int, user_id: int) -> bool:
    """检查用户是否为管理员 / 群主"""
    try:
        perms = await _floodwait_call(lambda: client.get_permissions(chat_id, user_id))
        return bool(perms and (perms.is_admin or perms.is_creator))
    except UserNotParticipantError:
        return False
    except Exception:
        return False


async def check_admin_and_permissions(client, chat_id: int, target_uid: int):
    """并行检查：目标是否管理员 + 自身是否有权限。返回 (target_is_admin, has_permission)"""
    results = await asyncio.gather(
        is_admin(client, chat_id, target_uid),
        check_permissions(client, chat_id),
        return_exceptions=True,
    )
    target_is_admin = results[0] if not isinstance(results[0], Exception) else False
    has_perm = results[1] if not isinstance(results[1], Exception) else False
    return target_is_admin, has_perm


# ==================== 群组缓存 ====================

def _read_persisted_groups():
    raw = sqlite.get(CACHE_KEY)
    if not raw:
        return None, 0.0
    try:
        obj = json.loads(raw) if isinstance(raw, str) else raw
        if obj.get("version") != CACHE_VERSION:
            return None, 0.0
        groups = obj.get("data")
        ts = float(obj.get("timestamp") or 0)
        if not isinstance(groups, list):
            return None, 0.0
        return groups, ts
    except Exception:
        return None, 0.0


def _write_persisted_groups(groups):
    sqlite[CACHE_KEY] = json.dumps(
        {"version": CACHE_VERSION, "data": groups, "timestamp": time.time()},
        ensure_ascii=False,
    )


def _is_manageable_chat(dialog) -> bool:
    """只收超级群 / 普通群，排除广播频道和频道私信（monoforum）。"""
    entity = getattr(dialog, "entity", None)
    if entity is None:
        return False
    if getattr(entity, "broadcast", False):
        return False
    if getattr(entity, "monoforum", False):
        return False
    title = dialog.title or ""
    if title.endswith(" Messages"):
        return False
    if getattr(entity, "megagroup", False):
        return True
    if dialog.is_group and not dialog.is_channel:
        return True
    return False


def _dialog_has_ban_rights(dialog) -> bool:
    entity = dialog.entity
    if getattr(entity, "creator", False):
        return True
    rights = getattr(entity, "admin_rights", None)
    return bool(rights and rights.ban_users)


async def get_managed_groups(client, force_refresh: bool = False):
    """获取有封禁权限的群组列表（内存 + sqlite 两级缓存）"""
    async with _get_groups_lock():
        now_mono = time.monotonic()

        if not force_refresh and _groups_cache["data"] is not None:
            if (now_mono - _groups_cache["timestamp"]) < GROUPS_CACHE_TTL:
                return _groups_cache["data"]

        if not force_refresh:
            groups, wall_ts = _read_persisted_groups()
            if groups is not None and (time.time() - wall_ts) < GROUPS_CACHE_TTL:
                _groups_cache["data"] = groups
                _groups_cache["timestamp"] = now_mono
                return groups

        groups = []
        try:
            async for dialog in client.iter_dialogs():
                if not _is_manageable_chat(dialog):
                    continue
                if _dialog_has_ban_rights(dialog):
                    groups.append({"id": dialog.id, "title": dialog.title or str(dialog.id)})
        except FloodWaitError as e:
            logs.warning(f"[aban] FloodWait while iterating dialogs: {e.seconds}s")
            await asyncio.sleep(e.seconds + 1)
            fallback = _groups_cache["data"]
            if fallback is None:
                fallback, _ = _read_persisted_groups()
            return fallback or []
        except Exception as e:
            logs.error(f"[aban] Error iterating dialogs: {e}")
            fallback = _groups_cache["data"]
            if fallback is None:
                fallback, _ = _read_persisted_groups()
            return fallback or []

        _groups_cache["data"] = groups
        _groups_cache["timestamp"] = now_mono
        _write_persisted_groups(groups)
        logs.info(f"[aban] Groups refreshed: {len(groups)}")
        return groups


# ==================== 封禁核心逻辑 ====================

async def _try_ban(client, chat_id, user_id, rights, user_entity=None):
    """纯封禁操作，多方法回退。返回 (success, user_entity)。
    外部可预获取 user_entity 传入以避免重复查询。
    """
    try:
        await _floodwait_call(lambda: client(EditBannedRequest(chat_id, user_id, rights)))
        return True, user_entity
    except Exception as e1:
        logs.debug(f"[aban] Method 1 (direct ID) failed: {e1}")

    if not user_entity:
        user_entity = await safe_get_entity(client, user_id)

    if user_entity:
        try:
            await _floodwait_call(lambda: client(EditBannedRequest(chat_id, user_entity, rights)))
            return True, user_entity
        except Exception as e2:
            logs.debug(f"[aban] Method 2 (entity) failed: {e2}")

    try:
        participant = await _floodwait_call(lambda: client(GetParticipantRequest(chat_id, user_id)))
        peer = getattr(participant.participant, "peer", None)
        if peer and hasattr(peer, "channel_id"):
            channel_id = get_peer_id(peer)
            await _floodwait_call(lambda: client(EditBannedRequest(chat_id, channel_id, rights)))
            logs.info(f"[aban] Banned channel identity: {channel_id}")
            return True, user_entity
    except Exception as e3:
        logs.debug(f"[aban] Method 3 (channel identity) failed: {e3}")

    if user_entity:
        try:
            input_peer = get_input_peer(user_entity)
            await _floodwait_call(lambda: client(EditBannedRequest(chat_id, input_peer, rights)))
            return True, user_entity
        except Exception as e4:
            logs.error(f"[aban] All ban methods exhausted for {user_id} in {chat_id}: {e4}")

    return False, user_entity


async def _try_delete_messages(client, chat_id, user_id, user_entity=None):
    """删除用户在指定群组的所有消息"""
    try:
        chat_entity = await _floodwait_call(lambda: client.get_entity(chat_id))
        is_super = getattr(chat_entity, "megagroup", False)
        is_broadcast = getattr(chat_entity, "broadcast", False)
        if not (is_super or is_broadcast):
            return

        if not user_entity:
            user_entity = await safe_get_entity(client, user_id)
        if not user_entity:
            return

        input_channel = get_input_channel(chat_entity)
        input_user = get_input_peer(user_entity)
        await _floodwait_call(
            lambda: client(DeleteParticipantHistoryRequest(channel=input_channel, participant=input_user))
        )
    except ChatAdminRequiredError:
        pass
    except Exception as e:
        logs.error(f"[aban] Delete messages failed for {user_id} in {chat_id}: {e}")


# ==================== 批量操作 ====================

async def batch_ban_operation(client, groups, user_id, rights,
                              user_entity=None, delete_messages=True, operation_name="封禁"):
    """批量执行封禁/解封操作。user_entity 由调用方预获取，所有群组复用。"""
    success = 0
    failed = 0
    failed_groups = []
    skip_admins = bool(delete_messages and getattr(rights, "view_messages", False))
    semaphore = asyncio.Semaphore(PARALLEL_LIMIT)

    async def process_group(group):
        async with semaphore:
            try:
                if skip_admins and await is_admin(client, group["id"], user_id):
                    return False, f"{group['title']} (管理员)"
                ok, _ = await _try_ban(client, group["id"], user_id, rights, user_entity)
                if ok:
                    if delete_messages and getattr(rights, "view_messages", False):
                        await _try_delete_messages(client, group["id"], user_id, user_entity)
                    return True, None
                return False, group["title"]
            except Exception as e:
                logs.error(f"[aban] {operation_name} error in {group['title']}: {e}")
                return False, f"{group['title']} (异常)"

    results = await asyncio.gather(*[process_group(g) for g in groups], return_exceptions=True)

    for result in results:
        if isinstance(result, Exception):
            failed += 1
            failed_groups.append("未知群组 (异常)")
        elif result[0]:
            success += 1
        else:
            failed += 1
            if result[1]:
                failed_groups.append(result[1])

    return success, failed, failed_groups


# ==================== 跨群解析 ====================

async def _resolve_user_across_groups_by_id(client, groups: list, uid: int):
    """在管理的群组中按 user_id 并发精确探测（仅用 GetParticipantRequest）"""
    semaphore = asyncio.Semaphore(PARALLEL_LIMIT)
    found_user = {"val": None}
    done_event = asyncio.Event()

    async def probe_group(g):
        group_id = g.get("id") if isinstance(g, dict) else getattr(g, "id", g)
        if group_id is None:
            return

        async with semaphore:
            if done_event.is_set():
                return
            try:
                res = await _floodwait_call(lambda: client(GetParticipantRequest(group_id, uid)))
                users_list = getattr(res, "users", None)
                if users_list:
                    for u in users_list:
                        if getattr(u, "id", None) == uid:
                            found_user["val"] = u
                            done_event.set()
                            return
                chats_list = getattr(res, "chats", None)
                if chats_list:
                    for c in chats_list:
                        if get_peer_id(c) == uid or getattr(c, "id", None) == uid:
                            found_user["val"] = c
                            done_event.set()
                            return
            except Exception:
                pass

    tasks = [asyncio.create_task(probe_group(g)) for g in groups]

    gather_future = asyncio.ensure_future(asyncio.gather(*tasks, return_exceptions=True))
    wait_future = asyncio.ensure_future(done_event.wait())
    await asyncio.wait([gather_future, wait_future], return_when=asyncio.FIRST_COMPLETED)

    for t in tasks:
        if not t.done():
            t.cancel()
    wait_future.cancel()
    with contextlib.suppress(Exception):
        await asyncio.gather(*tasks, return_exceptions=True)

    return found_user["val"]


async def _resolve_user_if_needed(client, message: Message, user, uid):
    """如果用户实体未找到且提供了数字ID，则跨群解析。"""
    try:
        if user is None and isinstance(uid, int) and uid != 0:
            status = await smart_edit(message, "🔎 未能直接解析该 ID，正在跨群扫描尝试定位实体...", 0)
            groups = await get_managed_groups(client)
            if not groups:
                await smart_edit(status, "❌ 未找到可管理的群组（请确认已建立缓存或有管理权限）")
                return None, None, None
            found = await _resolve_user_across_groups_by_id(client, groups, uid)
            if not found:
                await smart_edit(
                    status,
                    "❌ 无法通过纯数字ID跨群定位该用户\n\n"
                    "请改用：\n"
                    "• @用户名（推荐），或\n"
                    "• 在任一聊天回复该用户后再使用命令，或\n"
                    "• 确保你与该用户有共同群/私聊以便解析实体",
                    30,
                )
                return None, None, None
            try:
                found_id = get_peer_id(found)
            except Exception:
                found_id = getattr(found, "id", uid)
            return found, found_id, status
    except Exception as e:
        logs.error(f"[aban] Cross-group resolution error: {e}")
    return user, uid, message


# ==================== 统一入口 ====================

def show_help(command: str) -> str:
    helps = {
        "main": (
            "ℹ️ <b>封禁管理</b>\n\n"
            "<b>用法</b>\n"
            f"• <code>-{html.escape(alias_command('kick'))}</code>：踢出用户\n"
            f"• <code>-{html.escape(alias_command('ban'))}</code>：封禁用户\n"
            f"• <code>-{html.escape(alias_command('unban'))}</code>：解封用户\n"
            f"• <code>-{html.escape(alias_command('mute'))}</code>：禁言用户\n"
            f"• <code>-{html.escape(alias_command('unmute'))}</code>：解除禁言\n"
            f"• <code>-{html.escape(alias_command('sb'))}</code>：批量封禁\n"
            f"• <code>-{html.escape(alias_command('unsb'))}</code>：批量解封\n"
            f"• <code>-{html.escape(alias_command('refresh'))}</code>：刷新群组缓存\n"
            f"• <code>-{html.escape(alias_command('cache'))}</code>：查看缓存状态\n\n"
            "<b>目标格式</b>\n"
            "支持：回复消息、@用户名、用户ID、群/频道ID（负数）\n"
            "不支持：不带 @ 的用户名"
        ),
        "sb": f"🌐 <b>批量封禁</b>\n\n<b>用法：</b><code>-{html.escape(alias_command('sb'))} &lt;用户&gt; [原因]</code>\n<b>示例：</b><code>-{html.escape(alias_command('sb'))} @user 垃圾广告</code>\n\n在你管理的所有群组中封禁指定用户并删除其消息",
        "unsb": f"🌐 <b>批量解封</b>\n\n<b>用法：</b><code>-{html.escape(alias_command('unsb'))} &lt;用户&gt;</code>\n<b>示例：</b><code>-{html.escape(alias_command('unsb'))} @user</code>\n\n在你管理的所有群组中解封指定用户",
        "kick": f"🚪 <b>踢出用户</b>\n\n<b>用法：</b><code>-{html.escape(alias_command('kick'))} &lt;用户&gt; [原因]</code>\n<b>示例：</b><code>-{html.escape(alias_command('kick'))} @user 刷屏</code>\n\n踢出用户并删除其消息，用户可重新加入",
        "ban": f"🚫 <b>封禁用户</b>\n\n<b>用法：</b><code>-{html.escape(alias_command('ban'))} &lt;用户&gt; [原因]</code>\n<b>示例：</b><code>-{html.escape(alias_command('ban'))} @user 广告</code>\n\n永久封禁并删除其消息，需管理员解封",
        "unban": f"🔓 <b>解除封禁</b>\n\n<b>用法：</b><code>-{html.escape(alias_command('unban'))} &lt;用户&gt;</code>\n<b>示例：</b><code>-{html.escape(alias_command('unban'))} @user</code>\n\n解除用户封禁状态",
        "mute": f"🤐 <b>禁言用户</b>\n\n<b>用法：</b><code>-{html.escape(alias_command('mute'))} &lt;用户&gt; [分钟] [原因]</code>\n<b>示例：</b><code>-{html.escape(alias_command('mute'))} @user 60 刷屏</code>\n\n默认60分钟，最长24小时",
        "unmute": f"🔊 <b>解除禁言</b>\n\n<b>用法：</b><code>-{html.escape(alias_command('unmute'))} &lt;用户&gt;</code>\n<b>示例：</b><code>-{html.escape(alias_command('unmute'))} @user</code>\n\n立即解除禁言",
        "refresh": "🔄 <b>刷新群组缓存</b>\n\n强制重建管理群组缓存",
        "cache": "🗃️ <b>查看缓存状态</b>\n\n显示当前缓存信息",
    }
    return helps.get(command, helps["main"])


async def handle_user_action(client, message: Message, command: str):
    """统一的用户操作处理入口"""
    args = parse_args(getattr(message, "parameter", "") or "")

    has_reply = _is_real_reply(message)
    if not args and not has_reply:
        await smart_edit(message, show_help(command), 30)
        return None

    if command not in CROSS_GROUP_COMMANDS and not message.is_group:
        await smart_edit(message, "❌ 此命令只能在群组中使用")
        return None

    user, uid, extra_args, err_msg = await get_target_user(client, message, args)
    if err_msg:
        await smart_edit(message, err_msg)
        return None
    if not uid:
        await smart_edit(message, "❌ 无法获取用户信息")
        return None

    my_id = await _get_my_id(client)
    if uid == my_id:
        await smart_edit(message, "❌ 不能对自己执行此操作")
        return None

    return user, uid, extra_args


# ==================== 命令实现 ====================

@listener(
    is_plugin=True,
    outgoing=True,
    command="aban",
    description=(
        "管理当前群的成员、跨群封禁和管理群缓存。目标可用 @用户名、数字 ID 或回复消息。\n\n"
        f"`{_HELP_PREFIX}{alias_command('aban')}`：查看可用操作和目标格式\n"
        f"`{_HELP_PREFIX}{alias_command('kick')} [用户] [原因]`：踢出当前群，用户可重新加入\n"
        f"`{_HELP_PREFIX}{alias_command('ban')} [用户] [原因]`：封禁当前群的用户\n"
        f"`{_HELP_PREFIX}{alias_command('unban')} [用户]`：解除当前群的封禁\n"
        f"`{_HELP_PREFIX}{alias_command('mute')} [用户] [分钟] [原因]`：在当前群禁言，默认 60 分钟\n"
        f"`{_HELP_PREFIX}{alias_command('unmute')} [用户]`：解除当前群的禁言\n"
        f"`{_HELP_PREFIX}{alias_command('sb')} [用户] [原因]`：在管理的群组中批量封禁\n"
        f"`{_HELP_PREFIX}{alias_command('unsb')} [用户]`：在管理的群组中批量解封\n"
        f"`{_HELP_PREFIX}{alias_command('refresh')}`：重建管理群缓存\n"
        f"`{_HELP_PREFIX}{alias_command('cache')}`：查看管理群缓存状态"
    ),
)
async def show_main_help(client, message: Message):
    await smart_edit(message, show_help("main"), 30)


async def _do_refresh_groups(client, message: Message):
    """刷新群组缓存的内部实现"""
    status = await smart_edit(message, "⏳ 正在刷新群组缓存...", 0)
    try:
        groups = await get_managed_groups(client, force_refresh=True)
        await smart_edit(status, f"✅ 刷新完成，管理群组数：{len(groups)}")
    except Exception as e:
        logs.error(f"[aban] Refresh cache error: {e}")
        await smart_edit(status, f"❌ 刷新失败：{html.escape(str(e))}")


@listener(
    is_plugin=True,
    outgoing=True,
    command="refresh",
    description=(
        "重新获取自己管理的群组。\n\n"
        f"`{_HELP_PREFIX}{alias_command('refresh')}`：立即重建管理群缓存"
    ),
)
async def refresh_cache(client, message: Message):
    await _do_refresh_groups(client, message)


@listener(
    is_plugin=True,
    outgoing=True,
    command="sb",
    description=(
        "在自己管理的群组中批量封禁同一用户。\n\n"
        f"`{_HELP_PREFIX}{alias_command('sb')} [用户] [原因]`：指定 @用户名或 ID；回复目标消息时可省略用户"
    ),
    parameters="[用户] [原因]",
)
async def super_ban(client, message: Message):
    result = await handle_user_action(client, message, "sb")
    if not result:
        return
    user, uid, extra_args = result
    user, uid, message = await _resolve_user_if_needed(client, message, user, uid)
    if not uid:
        return

    reason = _reason_from(extra_args, "跨群违规")
    display = format_user(user, uid)
    status = await smart_edit(message, "⏳ 正在获取管理群组列表...", 0)
    try:
        groups = await get_managed_groups(client)
        if not groups:
            await smart_edit(status, "❌ 未找到可管理的群组（请确认已建立缓存或有管理权限）")
            return

        user_entity = user or await safe_get_entity(client, uid)

        await smart_edit(
            status,
            f"⏳ 正在批量封禁 {display}...\n📊 目标群组：{len(groups)} 个",
            0,
        )

        rights = ChatBannedRights(
            until_date=None,
            view_messages=True,
            send_messages=True,
            send_media=True,
            send_stickers=True,
            send_gifs=True,
            send_games=True,
            send_inline=True,
            embed_links=True,
        )

        start_time = time.monotonic()
        success, failed, failed_groups = await batch_ban_operation(
            client, groups, uid, rights,
            user_entity=user_entity,
            delete_messages=True,
            operation_name="封禁",
        )
        elapsed = time.monotonic() - start_time

        result_text = (
            f"✅ <b>批量封禁完成</b>\n\n"
            f"👤 用户：{display}\n"
            f"🆔 ID：<code>{uid}</code>\n"
            f"📝 原因：{html.escape(reason)}\n"
            f"🌐 成功：{success} 群组\n"
            f"❌ 失败：{failed} 群组\n"
            f"⏱️ 耗时：{elapsed:.1f} 秒\n"
            f"⏰ {_utc_now_str()} UTC"
        )
        if failed_groups and len(failed_groups) <= 3:
            result_text += "\n\n失败群组：\n" + "\n".join(
                f"• {html.escape(g)}" for g in failed_groups[:3]
            )
        await smart_edit(status, result_text, 60)
    except Exception as e:
        await smart_edit(status, f"❌ sb执行异常：{html.escape(str(e))}")


@listener(
    is_plugin=True,
    outgoing=True,
    command="unsb",
    description=(
        "在自己管理的群组中批量解除封禁。\n\n"
        f"`{_HELP_PREFIX}{alias_command('unsb')} [用户]`：指定 @用户名或 ID；回复目标消息时可省略用户"
    ),
    parameters="[用户]",
)
async def super_unban(client, message: Message):
    result = await handle_user_action(client, message, "unsb")
    if not result:
        return

    user, uid, _extra_args = result
    user, uid, message = await _resolve_user_if_needed(client, message, user, uid)
    if not uid:
        return

    display = format_user(user, uid)
    status = await smart_edit(message, "⏳ 正在获取管理群组...", 0)

    try:
        groups = await get_managed_groups(client)
        if not groups:
            return await smart_edit(status, f"❌ 未找到管理的群组\n\n💡 提示：使用 <code>-{html.escape(alias_command('refresh'))}</code> 命令刷新缓存")

        user_entity = user or await safe_get_entity(client, uid)
        await smart_edit(
            status,
            f"⏳ 正在批量解封 {display}...\n📊 目标群组：{len(groups)} 个",
            0,
        )

        rights = ChatBannedRights(until_date=0)
        start_time = time.monotonic()
        success, failed, failed_groups = await batch_ban_operation(
            client, groups, uid, rights,
            user_entity=user_entity,
            delete_messages=False,
            operation_name="解封",
        )
        elapsed = time.monotonic() - start_time

        result_text = (
            f"✅ <b>批量解封完成</b>\n\n"
            f"👤 用户：{display}\n"
            f"🆔 ID：<code>{uid}</code>\n"
            f"🌐 成功：{success} 群组\n"
            f"❌ 失败：{failed} 群组\n"
            f"⏱️ 耗时：{elapsed:.1f} 秒\n"
            f"⏰ {_utc_now_str()} UTC"
        )
        if failed_groups and len(failed_groups) <= 3:
            result_text += "\n\n失败群组：\n" + "\n".join(
                f"• {html.escape(g)}" for g in failed_groups[:3]
            )

        await smart_edit(status, result_text, 60)
    except Exception as e:
        await smart_edit(status, f"❌ unsb执行异常：{html.escape(str(e))}")


@listener(
    is_plugin=True,
    outgoing=True,
    command="kick",
    description=(
        "把用户踢出当前群，仍允许重新加入。\n\n"
        f"`{_HELP_PREFIX}{alias_command('kick')} [用户] [原因]`：指定 @用户名或 ID；回复目标消息时可省略用户"
    ),
    parameters="[用户] [原因]",
)
async def kick_user(client, message: Message):
    result = await handle_user_action(client, message, "kick")
    if not result:
        return

    user, uid, extra_args = result
    user, uid, message = await _resolve_user_if_needed(client, message, user, uid)
    if not uid:
        return
    reason = _reason_from(extra_args, "广告")
    display = format_user(user, uid)

    status = await smart_edit(message, f"⏳ 正在踢出 {display}...", 0)

    target_is_admin, has_perm = await check_admin_and_permissions(client, message.chat_id, uid)
    if target_is_admin:
        return await smart_edit(status, "❌ 不能踢出管理员")
    if not has_perm:
        return await smart_edit(status, "❌ 权限不足")

    try:
        user_entity = user or await safe_get_entity(client, uid)

        # Telegram 没有原生 kick API，标准做法是 ban → unban：
        # ban 使用户立即离群，随后 unban 恢复其加入资格（否则等同永久封禁）
        ban_rights = ChatBannedRights(until_date=0, view_messages=True)
        ok, user_entity = await _try_ban(client, message.chat_id, uid, ban_rights, user_entity)
        if ok:
            await _try_delete_messages(client, message.chat_id, uid, user_entity)
            unban_rights = ChatBannedRights(until_date=0)
            await _try_ban(client, message.chat_id, uid, unban_rights, user_entity)
            result_text = (
                f"✅ <b>踢出完成</b>\n\n"
                f"👤 用户：{display}\n"
                f"🆔 ID：<code>{uid}</code>\n"
                f"📝 原因：{html.escape(reason)}\n"
                f"🗑️ 已删除该用户的所有消息\n"
                f"⏰ {_utc_now_str()} UTC"
            )
            await smart_edit(status, result_text)
        else:
            await smart_edit(status, "❌ 踢出失败，请检查权限或用户是否存在")
    except Exception as e:
        await smart_edit(status, f"❌ 踢出失败：{html.escape(str(e))}")


@listener(
    is_plugin=True,
    outgoing=True,
    command="ban",
    description=(
        "封禁当前群的用户。\n\n"
        f"`{_HELP_PREFIX}{alias_command('ban')} [用户] [原因]`：指定 @用户名或 ID；回复目标消息时可省略用户"
    ),
    parameters="[用户] [原因]",
)
async def ban_user(client, message: Message):
    result = await handle_user_action(client, message, "ban")
    if not result:
        return

    user, uid, extra_args = result
    user, uid, message = await _resolve_user_if_needed(client, message, user, uid)
    if not uid:
        return
    reason = _reason_from(extra_args, "广告")
    display = format_user(user, uid)

    status = await smart_edit(message, f"⏳ 正在封禁 {display}...", 0)

    target_is_admin, has_perm = await check_admin_and_permissions(client, message.chat_id, uid)
    if target_is_admin:
        return await smart_edit(status, "❌ 不能封禁管理员")
    if not has_perm:
        return await smart_edit(status, "❌ 权限不足")

    user_entity = user or await safe_get_entity(client, uid)
    rights = ChatBannedRights(until_date=None, view_messages=True, send_messages=True)
    success, user_entity = await _try_ban(client, message.chat_id, uid, rights, user_entity)

    if success:
        await _try_delete_messages(client, message.chat_id, uid, user_entity)
        result_text = (
            f"✅ <b>封禁完成</b>\n\n"
            f"👤 用户：{display}\n"
            f"🆔 ID：<code>{uid}</code>\n"
            f"📝 原因：{html.escape(reason)}\n"
            f"🗑️ 已删除该用户的所有消息\n"
            f"⏰ {_utc_now_str()} UTC"
        )
        await smart_edit(status, result_text)
    else:
        await smart_edit(status, "❌ 封禁失败，请检查权限或用户是否存在")


@listener(
    is_plugin=True,
    outgoing=True,
    command="unban",
    description=(
        "解除当前群中指定用户的封禁。\n\n"
        f"`{_HELP_PREFIX}{alias_command('unban')} [用户]`：指定 @用户名或 ID；回复目标消息时可省略用户"
    ),
    parameters="[用户]",
)
async def unban_user(client, message: Message):
    result = await handle_user_action(client, message, "unban")
    if not result:
        return

    user, uid, _extra_args = result
    user, uid, message = await _resolve_user_if_needed(client, message, user, uid)
    if not uid:
        return
    display = format_user(user, uid)

    status = await smart_edit(message, f"⏳ 正在解封 {display}...", 0)

    if not await check_permissions(client, message.chat_id):
        return await smart_edit(status, "❌ 权限不足")

    user_entity = user or await safe_get_entity(client, uid)
    rights = ChatBannedRights(until_date=0)
    success, _ = await _try_ban(client, message.chat_id, uid, rights, user_entity)

    if success:
        result_text = (
            f"✅ <b>解封完成</b>\n\n"
            f"👤 用户：{display}\n"
            f"🆔 ID：<code>{uid}</code>\n"
            f"⏰ {_utc_now_str()} UTC"
        )
        await smart_edit(status, result_text)
    else:
        await smart_edit(status, "❌ 解封失败，用户可能不在群组或无权限")


@listener(
    is_plugin=True,
    outgoing=True,
    command="mute",
    description=(
        "在当前群禁言用户，默认 60 分钟，最长 24 小时。\n\n"
        f"`{_HELP_PREFIX}{alias_command('mute')} [用户] [分钟] [原因]`：指定 @用户名或 ID；回复目标消息时可省略用户"
    ),
    parameters="[用户] [分钟] [原因]",
)
async def mute_user(client, message: Message):
    result = await handle_user_action(client, message, "mute")
    if not result:
        return

    user, uid, extra_args = result
    user, uid, message = await _resolve_user_if_needed(client, message, user, uid)
    if not uid:
        return
    minutes, reason = _mute_params(extra_args)

    display = format_user(user, uid)
    status = await smart_edit(message, f"⏳ 正在禁言 {display}...", 0)

    target_is_admin, has_perm = await check_admin_and_permissions(client, message.chat_id, uid)
    if target_is_admin:
        return await smart_edit(status, "❌ 不能禁言管理员")
    if not has_perm:
        return await smart_edit(status, "❌ 权限不足")

    try:
        now_utc = datetime.now(timezone.utc)
        until_date = int(now_utc.timestamp()) + (minutes * 60)
        rights = ChatBannedRights(until_date=until_date, send_messages=True)
        user_entity = user or await safe_get_entity(client, uid)
        success, _ = await _try_ban(client, message.chat_id, uid, rights, user_entity)

        if success:
            end_time = (now_utc + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
            result_text = (
                f"✅ <b>禁言完成</b>\n\n"
                f"👤 用户：{display}\n"
                f"🆔 ID：<code>{uid}</code>\n"
                f"📝 原因：{html.escape(reason)}\n"
                f"⏱️ 时长：{minutes} 分钟\n"
                f"🔓 解除：{end_time} UTC"
            )
            await smart_edit(status, result_text)
        else:
            await smart_edit(status, "❌ 禁言失败，请检查权限")
    except Exception as e:
        await smart_edit(status, f"❌ 禁言失败：{html.escape(str(e))}")


@listener(
    is_plugin=True,
    outgoing=True,
    command="unmute",
    description=(
        "解除当前群中指定用户的禁言。\n\n"
        f"`{_HELP_PREFIX}{alias_command('unmute')} [用户]`：指定 @用户名或 ID；回复目标消息时可省略用户"
    ),
    parameters="[用户]",
)
async def unmute_user(client, message: Message):
    result = await handle_user_action(client, message, "unmute")
    if not result:
        return

    user, uid, _extra_args = result
    user, uid, message = await _resolve_user_if_needed(client, message, user, uid)
    if not uid:
        return
    display = format_user(user, uid)

    status = await smart_edit(message, f"⏳ 正在解除禁言 {display}...", 0)

    if not await check_permissions(client, message.chat_id):
        return await smart_edit(status, "❌ 权限不足")

    user_entity = user or await safe_get_entity(client, uid)
    rights = ChatBannedRights(until_date=0, send_messages=False)
    success, _ = await _try_ban(client, message.chat_id, uid, rights, user_entity)

    if success:
        result_text = (
            f"✅ <b>解除禁言完成</b>\n\n"
            f"👤 用户：{display}\n"
            f"🆔 ID：<code>{uid}</code>\n"
            f"⏰ {_utc_now_str()} UTC"
        )
        await smart_edit(status, result_text)
    else:
        await smart_edit(status, "❌ 解除禁言失败，请检查权限")


@listener(
    is_plugin=True,
    outgoing=True,
    command="cache",
    description=(
        "查看管理群缓存。\n\n"
        f"`{_HELP_PREFIX}{alias_command('cache')}`：显示当前缓存状态\n"
        f"`{_HELP_PREFIX}{alias_command('refresh')}`：重新获取管理群列表"
    ),
)
async def cache_status(client, message: Message):
    try:
        cached_data = _groups_cache["data"]
        cache_ts = _groups_cache["timestamp"]

        if cached_data is None:
            cached_data, wall_ts = _read_persisted_groups()
            if cached_data is not None:
                cache_ts = 0.0
                age_wall = time.time() - wall_ts
                remaining = max(0, GROUPS_CACHE_TTL - age_wall)
                info = [
                    "🗃️ <b>缓存状态</b>（sqlite）",
                    f"📊 管理群组：{len(cached_data)} 个",
                    f"⏱️ 缓存已存活：{age_wall:.0f} 秒",
                    f"🔄 剩余有效期：{remaining:.0f} 秒",
                    f"⏰ 总有效期：{GROUPS_CACHE_TTL // 60} 分钟",
                ]
                await smart_edit(message, "\n".join(info), 30)
                return

        if cached_data is not None and cache_ts > 0:
            age = time.monotonic() - cache_ts
            remaining = max(0, GROUPS_CACHE_TTL - age)
            info = [
                "🗃️ <b>缓存状态</b>",
                f"📊 管理群组：{len(cached_data)} 个",
                f"⏱️ 缓存已存活：{age:.0f} 秒",
                f"🔄 剩余有效期：{remaining:.0f} 秒",
                f"⏰ 总有效期：{GROUPS_CACHE_TTL // 60} 分钟",
            ]
        else:
            info = [
                "🗃️ <b>缓存状态</b>",
                "📊 缓存为空（尚未建立）",
                f"💡 使用 <code>-{html.escape(alias_command('refresh'))}</code> 建立缓存",
            ]
        await smart_edit(message, "\n".join(info), 30)
    except Exception as e:
        await smart_edit(message, f"❌ 读取缓存状态失败：{html.escape(str(e))}")
