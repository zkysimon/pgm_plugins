# -*- coding: utf-8 -*-
import asyncio
import contextlib
import html
import json
import random
import time

from telethon import events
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

from telethon.tl.functions.contacts import BlockRequest
from telethon.tl.functions.folders import EditPeerFoldersRequest
from telethon.tl.functions.messages import DeleteHistoryRequest, GetCommonChatsRequest
from telethon.tl.types import (
    InputFolderPeer,
    Channel,
    Chat,
    ChatEmpty,
    UserEmpty,
)


CONFIG_KEY = "pmcaptcha.config"
APPROVED_KEY = "pmcaptcha.approved"
FAILED_KEY = "pmcaptcha.failed"
PENDING_PREFIX = "pmcaptcha.pending."
PENDING_USERS_KEY = "pmcaptcha.pending_users"

DEFAULT_CONFIG = {
    "enabled": True,
    "timeout": 60,
    "max_tries": 3,
    "archive_first": True,
    "unarchive_on_pass": True,
    "auto_block_on_timeout": True,
    "delete_dialog_on_timeout": True,
    "min_common_chats": 0,
    "min_history_messages": 0,
}

MAX_COMMON_CHAT_THRESHOLD = 100
MAX_HISTORY_MESSAGE_THRESHOLD = 500

# Telegram 官方系统账号可能使用普通私聊消息，不一定带 service/action 或 bot 标记。
# 服务 ID、VERIFY、OAUTH、REPLY_BOT 参照官方 Android 客户端 UserObject.java；
# 验证码和回复会话也在 Telegram Desktop 的 data_peer.cpp 中单独识别。
TELEGRAM_SERVICE_USER_IDS = frozenset({
    777000,      # Telegram 服务通知
    333000,      # 官方客户端兼容的服务账号 ID
    42777,       # 官方客户端兼容的服务账号 ID（并非按电话号码匹配）
    489000,      # Verification Codes
    489001,      # OAuth
    1271266957,  # Replies
})

DEFAULT_CHALLENGE_TEXT = (
    "私聊验证 / Anti-spam verification\n\n"
    "请在 {timeout} 秒内仅回复答案，否则会自动拉黑。\n"
    "Reply with the answer only within {timeout} seconds, or you will be blocked.\n\n"
    "{question}"
)

PASS_TEXT = "✅ 验证通过，已解除限制。"
FAIL_TEXT = "❌ 答案错误，请重新回答题目。"
BLOCK_TEXT = "⛔ 验证超时或失败次数过多，已自动拉黑。"

_user_locks = {}
_timeout_tasks = {}
_recovery_lock = None
_timeout_recovery_done = False
_verification_epoch = 0
_state_lock = None
_edited_event_registered = False


def ensure_edited_event_handler(client) -> None:
    """注册原生 MessageEdited 兜底监听。

    PagerMaid 的 listener 会把 NewMessage 和 MessageEdited 复用同一个 handler，
    并用 (chat_id, msg_id) 去重，导致 inline bot 消息的编辑事件被吃掉。
    这里单独注册一个 Telethon 原生 MessageEdited 事件，绕过 readContext 去重，
    确保 inline bot 消息编辑后的最终内容能进入验证逻辑。
    """
    global _edited_event_registered
    if _edited_event_registered:
        return

    async def pmcaptcha_edited_event_handler(event):
        message = getattr(event, "message", event)
        await _run_incoming_logic(message)

    try:
        client.add_event_handler(
            pmcaptcha_edited_event_handler,
            events.MessageEdited(incoming=True),
        )
        _edited_event_registered = True
        logs.debug("[PMCaptcha] registered Telethon MessageEdited handler")
    except Exception as e:
        logs.error(f"[PMCaptcha] failed to register MessageEdited handler: {e}")


def _get_state_lock() -> asyncio.Lock:
    """只保护 approved/failed 集合的读改写，不覆盖网络请求。"""
    global _state_lock
    if _state_lock is None:
        _state_lock = asyncio.Lock()
    return _state_lock


def _get_user_lock(user_id: int) -> asyncio.Lock:
    if user_id not in _user_locks:
        _user_locks[user_id] = asyncio.Lock()
    return _user_locks[user_id]


def _get_recovery_lock() -> asyncio.Lock:
    global _recovery_lock
    if _recovery_lock is None:
        _recovery_lock = asyncio.Lock()
    return _recovery_lock


def _cancel_timeout_task(user_id: int, skip_task=None) -> None:
    task = _timeout_tasks.get(user_id)
    if task is skip_task:
        _timeout_tasks.pop(user_id, None)
        return
    task = _timeout_tasks.pop(user_id, None)
    if task:
        task.cancel()


def _load_json_set(key: str) -> set[int]:
    try:
        raw = sqlite.get(key, "[]")
        return {int(x) for x in json.loads(raw)}
    except Exception:
        return set()


def _save_json_set(key: str, values: set[int]) -> None:
    sqlite[key] = json.dumps(sorted(values))


def get_config() -> dict:
    config = DEFAULT_CONFIG.copy()
    stored = sqlite.get(CONFIG_KEY)
    if isinstance(stored, dict):
        config.update(stored)
    elif isinstance(stored, str):
        try:
            config.update(json.loads(stored))
        except Exception:
            pass
    return config


def save_config(config: dict) -> None:
    sqlite[CONFIG_KEY] = config.copy()


def config_int(config: dict, key: str, default: int, minimum: int = 1) -> int:
    """读取整数配置；脏数据回落到默认值，并保证不低于最小值。"""
    try:
        value = int(config.get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, value)


def get_approved() -> set[int]:
    return _load_json_set(APPROVED_KEY)


def save_approved(values: set[int]) -> None:
    _save_json_set(APPROVED_KEY, values)


def get_failed() -> set[int]:
    return _load_json_set(FAILED_KEY)


def save_failed(values: set[int]) -> None:
    _save_json_set(FAILED_KEY, values)


def get_pending_users() -> set[int]:
    users = _load_json_set(PENDING_USERS_KEY)
    keys_method = getattr(sqlite, "keys", None)

    if callable(keys_method):
        with contextlib.suppress(Exception):
            for key in keys_method():
                key = str(key)
                if not key.startswith(PENDING_PREFIX):
                    continue
                suffix = key[len(PENDING_PREFIX):]
                if suffix.isdigit():
                    users.add(int(suffix))
            return users

    with contextlib.suppress(Exception):
        for key in sqlite:
            key = str(key)
            if not key.startswith(PENDING_PREFIX):
                continue
            suffix = key[len(PENDING_PREFIX):]
            if suffix.isdigit():
                users.add(int(suffix))

    return users


def save_pending_users(values: set[int]) -> None:
    _save_json_set(PENDING_USERS_KEY, values)


def pending_key(user_id: int) -> str:
    return f"{PENDING_PREFIX}{user_id}"


def get_pending(user_id: int) -> dict | None:
    raw = sqlite.get(pending_key(user_id))
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return None


def set_pending(user_id: int, data: dict) -> None:
    sqlite[pending_key(user_id)] = json.dumps(data)
    pending_users = get_pending_users()
    pending_users.add(user_id)
    save_pending_users(pending_users)


def clear_pending(user_id: int, skip_timeout_task=None) -> None:
    key = pending_key(user_id)
    if key in sqlite:
        del sqlite[key]
    pending_users = get_pending_users()
    if user_id in pending_users:
        pending_users.discard(user_id)
        save_pending_users(pending_users)
    _cancel_timeout_task(user_id, skip_task=skip_timeout_task)


def _active(epoch: int) -> bool:
    # 即使很快重新开启，关闭前已在等待网络的操作也不能继续。
    return epoch == _verification_epoch and get_config().get("enabled", True)


def _discard_challenges() -> None:
    """只清本地待验证状态；关闭时不向 Telegram 发送任何清理请求。"""
    global _verification_epoch
    _verification_epoch += 1
    for user_id in list(_timeout_tasks):
        _cancel_timeout_task(user_id)
    for user_id in get_pending_users():
        key = pending_key(user_id)
        if key in sqlite:
            del sqlite[key]
    save_pending_users(set())


async def delete_challenge_message(client, user_id: int, pending: dict | None = None) -> None:
    pending = pending or get_pending(user_id)
    if not pending:
        return

    msg_id = pending.get("challenge_message_id")
    if not msg_id:
        return

    with contextlib.suppress(Exception):
        await client.delete_messages(user_id, [int(msg_id)])


def build_challenge() -> tuple[str, str, str]:
    kind = random.choice(["min", "max", "sum"])
    if kind == "sum":
        a = random.randint(10, 49)
        b = random.randint(10, 49)
        question = f"请仅回复结果：{a} + {b}\nReply with the result only: {a} + {b}"
        answer = str(a + b)
        return kind, question, answer

    nums = random.sample(range(10, 99), 3)
    if kind == "min":
        joined = ' '.join(map(str, nums))
        question = f"请仅回复最小的数字：{joined}\nReply with the smallest number only: {joined}"
        answer = str(min(nums))
    else:
        joined = ' '.join(map(str, nums))
        question = f"请仅回复最大的数字：{joined}\nReply with the largest number only: {joined}"
        answer = str(max(nums))
    return kind, question, answer


def is_service_message(message: Message) -> bool:
    """服务事件和 Telegram 官方系统私聊均不参与验证。"""
    return bool(
        getattr(message, "action", None)
        or getattr(message, "service", None)
        or get_current_private_target(message) in TELEGRAM_SERVICE_USER_IDS
    )


def is_bot_user_entity(entity) -> bool:
    return bool(
        entity
        and getattr(entity, "bot", False)
        and not isinstance(entity, (Channel, Chat, ChatEmpty, UserEmpty))
    )


def is_private_user_message(message: Message) -> bool:
    if not getattr(message, "is_private", False):
        return False
    if not get_current_private_target(message):
        return False
    return True


def is_bot_generated_message(message: Message) -> bool:
    # 用户通过 bot 私聊时，消息会带上 via_bot / via_bot_id。
    # 这类消息不应该被当成验证答案，也不能让它绕过验证。
    return bool(
        getattr(message, "via_bot_id", None)
        or getattr(message, "via_bot", None)
        or getattr(message, "via_business_bot_id", None)
        or getattr(message, "reply_markup", None)
    )


async def is_own_outgoing_private_message(message: Message) -> bool:
    if not getattr(message, "is_private", False):
        return False
    if not get_current_private_target(message):
        return False
    if not getattr(message, "out", False):
        return False
    sender_id = getattr(message, "sender_id", None)
    try:
        me = await message.client.get_me()
    except Exception:
        return False
    return sender_id == getattr(me, "id", None)


async def is_self_initiated_private_message(message: Message) -> bool:
    if not await is_own_outgoing_private_message(message):
        return False
    if is_bot_generated_message(message):
        return False
    if getattr(message, "fwd_from", None):
        return False
    text = (getattr(message, "raw_text", None) or getattr(message, "text", None) or "").strip()
    if text.startswith("-"):
        return False
    return True


def is_forwarded_message(message: Message) -> bool:
    return bool(getattr(message, "fwd_from", None))


def is_private_command_message(message: Message) -> bool:
    """PagerMaid 普通命令以 - 开头，sudo 命令以 / 开头。"""
    text = (getattr(message, "raw_text", None) or getattr(message, "text", None) or "").strip()
    return text.startswith(("-", "/"))


def is_sudo_user(user_id) -> bool:
    """判断发送者是否为 sudo 用户，避免把 sudo 命令当成验证答案。"""
    if not user_id:
        return False
    try:
        sudo_list = sqlite.get("sudo_list", [])
    except Exception:
        return False
    return user_id in sudo_list if isinstance(sudo_list, (list, tuple, set)) else False


async def is_known_user(client, user_id: int) -> bool:
    if user_id in get_approved():
        return True

    try:
        chat = await client.get_entity(user_id)
    except Exception:
        chat = None

    if not chat:
        return False

    if is_bot_user_entity(chat):
        return True
    if getattr(chat, "contact", False):
        return True
    if getattr(chat, "mutual_contact", False):
        return True
    return False


async def is_target_a_bot(client, user_id: int) -> bool:
    """判断目标 peer 本身是不是 bot。如果是 bot 私聊，直接跳过。"""
    try:
        entity = await client.get_entity(user_id)
    except Exception:
        return False
    return is_bot_user_entity(entity)


async def set_dialog_folder(client, user_id: int, folder_id: int, epoch: int | None) -> None:
    peer = await client.get_input_entity(user_id)
    if epoch is not None and not _active(epoch):
        return
    await client(EditPeerFoldersRequest([InputFolderPeer(peer=peer, folder_id=folder_id)]))


async def clear_dialog(client, user_id: int, epoch: int) -> None:
    peer = await client.get_input_entity(user_id)
    if not _active(epoch):
        return
    await client(DeleteHistoryRequest(
        peer=peer,
        max_id=0,
        just_clear=False,
        revoke=False,
    ))


async def punish_user(client, user_id: int, clear_dialog_first: bool, epoch: int) -> None:
    if user_id in TELEGRAM_SERVICE_USER_IDS or not _active(epoch):
        return
    try:
        peer = await client.get_input_entity(user_id)
        if not _active(epoch):
            return
        await client(BlockRequest(id=peer))
    except Exception as e:
        logs.error(f"[PMCaptcha] failed to block user {user_id}: {e}")
    if clear_dialog_first and _active(epoch):
        try:
            await clear_dialog(client, user_id, epoch)
        except Exception as e:
            logs.error(f"[PMCaptcha] failed to clear dialog for {user_id}: {e}")


async def approve_user(client, user_id: int, epoch: int | None) -> bool:
    """自动批准必须属于当前验证轮次；仅管理员手动 add 传入 None。"""
    if epoch is not None and not _active(epoch):
        return False
    pending = get_pending(user_id)
    await delete_challenge_message(client, user_id, pending)
    async with _get_state_lock():
        if epoch is not None and not _active(epoch):
            return False
        approved = get_approved()
        approved.add(user_id)
        save_approved(approved)
        failed = get_failed()
        if user_id in failed:
            failed.discard(user_id)
            save_failed(failed)
        clear_pending(user_id)
    if get_config().get("unarchive_on_pass", True):
        with contextlib.suppress(Exception):
            await set_dialog_folder(client, user_id, 0, epoch)
    return epoch is None or _active(epoch)


def build_status_text() -> str:
    config = get_config()
    approved = len(get_approved())
    failed = len(get_failed())
    return (
        "**PMCaptcha 状态**\n\n"
        f"• 启用：`{'是' if config.get('enabled', True) else '否'}`\n"
        f"• 超时：`{config_int(config, 'timeout', 60, minimum=10)} 秒`\n"
        f"• 尝试次数：`{config_int(config, 'max_tries', 3)}`\n"
        f"• 共同群组免验证：`{config.get('min_common_chats', 0)}` 个\n"
        f"• 聊天记录免验证：`{config.get('min_history_messages', 0)}` 条\n"
        f"• 通过后取消归档：`{'是' if config.get('unarchive_on_pass', True) else '否'}`\n"
        f"• 超时清理会话：`{'是' if config.get('delete_dialog_on_timeout', True) else '否'}`\n"
        f"• 已通过验证：`{approved}`\n"
        f"• 未通过验证：`{failed}`"
    )


def build_help_text() -> str:
    command = html.escape(alias_command("pmcaptcha"))
    return (
        "ℹ️ <b>私聊验证</b>\n\n"
        f"<code>-{command} help</code>："
        "显示这份帮助。\n\n"
        f"<code>-{command} status</code>："
        "查看当前插件状态、统计和配置。\n\n"
        f"<code>-{command} on</code>："
        "开启私聊验证。\n\n"
        f"<code>-{command} off</code>："
        "关闭私聊验证。\n\n"
        f"<code>-{command} add</code>："
        "在目标用户私聊中使用，直接将当前对话对象标记为已通过验证，后续免验证。\n\n"
        f"<code>-{command} del</code>："
        "在目标用户私聊中使用，清除当前对话对象的验证状态和统计记录，不拉黑；下次私聊会重新验证。\n\n"
        f"<code>-{command} timeout &lt;秒&gt;</code>："
        "设置验证超时时间，最小 10 秒。\n\n"
        f"<code>-{command} tries &lt;次数&gt;</code>："
        "设置最大答错次数，最小 1 次。\n\n"
        f"<code>-{command} common &lt;数量&gt;</code>："
        f"设置共同群组免验证阈值，0 表示关闭该规则，最大 {MAX_COMMON_CHAT_THRESHOLD}。\n\n"
        f"<code>-{command} history &lt;数量&gt;</code>："
        f"设置聊天记录免验证阈值，0 表示关闭该规则，最大 {MAX_HISTORY_MESSAGE_THRESHOLD}。达到该消息数时直接免验证。"
    )


async def get_common_chat_count(client, user_id: int, limit: int) -> int:
    try:
        result = await client(GetCommonChatsRequest(
            user_id=await client.get_input_entity(user_id),
            max_id=0,
            limit=max(1, min(int(limit), MAX_COMMON_CHAT_THRESHOLD))
        ))
        return len(getattr(result, "chats", []) or [])
    except Exception as e:
        logs.error(f"[PMCaptcha] failed to get common chats for {user_id}: {e}")
        return 0


async def should_bypass_by_common_chats(client, user_id: int) -> bool:
    threshold = config_int(get_config(), "min_common_chats", 0, minimum=0)
    if threshold <= 0:
        return False
    count = await get_common_chat_count(client, user_id, threshold)
    return count >= threshold


async def get_history_message_count(message: Message, user_id: int, limit: int) -> int:
    count = 0
    try:
        fetch_limit = max(1, min(int(limit) + 1, MAX_HISTORY_MESSAGE_THRESHOLD))
        async for item in message.client.iter_messages(user_id, limit=fetch_limit):
            if getattr(item, "id", None) == getattr(message, "id", None):
                continue
            count += 1
            if count >= limit:
                break
    except Exception as e:
        logs.error(f"[PMCaptcha] failed to count history messages for {user_id}: {e}")
    return count


async def should_bypass_by_history(message: Message, user_id: int) -> bool:
    threshold = config_int(get_config(), "min_history_messages", 0, minimum=0)
    if threshold <= 0:
        return False
    count = await get_history_message_count(message, user_id, threshold)
    return count >= threshold


async def _timeout_worker(client, user_id: int, expires_at: int) -> None:
    try:
        delay = max(0, expires_at - int(time.time()))
        if delay > 0:
            await asyncio.sleep(delay)

        async with _get_user_lock(user_id):
            pending = get_pending(user_id)
            if not pending:
                return
            if int(pending.get("expires_at", 0)) != int(expires_at):
                return
            if pending.get("expires_at", 0) > int(time.time()):
                return
            if not get_config().get("auto_block_on_timeout", True):
                clear_pending(user_id)
                return
            await timeout_and_block(client, user_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logs.error(f"[PMCaptcha] timeout worker failed for {user_id}: {e}")
    finally:
        current_task = _timeout_tasks.get(user_id)
        if current_task is asyncio.current_task():
            _timeout_tasks.pop(user_id, None)


def schedule_timeout(client, user_id: int, expires_at: int) -> None:
    _cancel_timeout_task(user_id)
    _timeout_tasks[user_id] = asyncio.create_task(_timeout_worker(client, user_id, expires_at))


async def restore_timeout_tasks(client) -> None:
    global _timeout_recovery_done
    if _timeout_recovery_done:
        return

    expired = []
    async with _get_recovery_lock():
        if _timeout_recovery_done:
            return

        if not get_config().get("enabled", True):
            _discard_challenges()
            _timeout_recovery_done = True
            return
        epoch = _verification_epoch
        for user_id in sorted(get_pending_users()):
            # 兼容旧版本误建的验证记录；只清本地状态，不操作服务通知会话。
            if user_id in TELEGRAM_SERVICE_USER_IDS:
                clear_pending(user_id)
                continue

            pending = get_pending(user_id)
            if not pending:
                clear_pending(user_id)
                continue

            expires_at = int(pending.get("expires_at", 0) or 0)
            if expires_at <= 0:
                clear_pending(user_id)
                continue

            # 插件加载/恢复时，如果已经超时，先记下来，稍后统一处理。
            if expires_at <= int(time.time()):
                expired.append(user_id)
                continue

            schedule_timeout(client, user_id, expires_at)

        _timeout_recovery_done = True

    # 不在恢复锁内做网络请求，避免一个用户阻塞其他用户的恢复。
    for user_id in expired:
        try:
            async with _get_user_lock(user_id):
                if not _active(epoch):
                    return
                pending = get_pending(user_id)
                if not pending:
                    continue
                if int(pending.get("expires_at", 0)) > int(time.time()):
                    continue
                if get_config().get("auto_block_on_timeout", True):
                    await timeout_and_block(client, user_id)
                else:
                    clear_pending(user_id)
        except Exception as e:
            logs.error(f"[PMCaptcha] failed to restore timeout for {user_id}: {e}")


async def start_challenge(message: Message, user_id: int, epoch: int) -> None:
    if user_id in TELEGRAM_SERVICE_USER_IDS or not _active(epoch):
        return
    config = get_config()
    now = int(time.time())
    timeout = config_int(config, "timeout", 60, minimum=10)
    expires_at = now + timeout
    kind, question, answer = build_challenge()

    if config.get("archive_first", True):
        with contextlib.suppress(Exception):
            await set_dialog_folder(message.client, user_id, 1, epoch)

    if not _active(epoch):
        return
    challenge_message = await message.client.send_message(
        user_id,
        DEFAULT_CHALLENGE_TEXT.format(
            timeout=timeout,
            question=html.escape(question),
        ),
        parse_mode="html"
    )

    if not _active(epoch):
        return
    set_pending(user_id, {
        "kind": kind,
        "answer": answer,
        "created_at": now,
        "expires_at": expires_at,
        "tries": 0,
        "challenge_message_id": challenge_message.id,
    })
    schedule_timeout(message.client, user_id, expires_at)


async def timeout_and_block(client, user_id: int) -> None:
    epoch = _verification_epoch
    if user_id in TELEGRAM_SERVICE_USER_IDS or not _active(epoch):
        clear_pending(user_id, skip_timeout_task=asyncio.current_task())
        return
    pending = get_pending(user_id)
    if not pending:
        return
    if pending.get("expires_at", 0) > int(time.time()):
        return

    await delete_challenge_message(client, user_id, pending)
    async with _get_state_lock():
        if not _active(epoch):
            return
        clear_pending(user_id, skip_timeout_task=asyncio.current_task())
        failed = get_failed()
        failed.add(user_id)
        save_failed(failed)
    should_clear_dialog = get_config().get("delete_dialog_on_timeout", True)
    with contextlib.suppress(Exception):
        await client.send_message(user_id, BLOCK_TEXT)
    if should_clear_dialog:
        await asyncio.sleep(1)
    await punish_user(client, user_id, should_clear_dialog, epoch)


async def ensure_not_expired(client, user_id: int) -> bool:
    pending = get_pending(user_id)
    if not pending:
        return True
    if pending.get("expires_at", 0) > int(time.time()):
        return True

    if get_config().get("auto_block_on_timeout", True):
        await timeout_and_block(client, user_id)
    else:
        clear_pending(user_id)
    return False


def get_current_private_target(message: Message) -> int | None:
    if not getattr(message, "is_private", False):
        return None
    peer = getattr(message, "peer_id", None)
    user_id = getattr(peer, "user_id", None) if peer else None
    if not user_id:
        user_id = getattr(message, "chat_id", None)
    if not user_id or user_id <= 0:
        return None
    return int(user_id)


async def _run_incoming_logic(message: Message):
    """处理 incoming 私聊消息：验证、答案校验、超时、归档等。"""
    epoch = _verification_epoch
    await restore_timeout_tasks(message.client)
    if not _active(epoch):
        return
    config = get_config()
    # 服务消息直接忽略；via_bot/reply_markup 仍然要触发验证，不能直接跳过。
    if is_service_message(message):
        return

    if not is_private_user_message(message):
        return

    # sudo 用户的命令不参与验证；普通用户带命令前缀的消息仍然要验证，
    # 否则陌生人只要以 "-" 开头就能绕过私聊验证。
    if is_private_command_message(message) and is_sudo_user(message.sender_id):
        return

    user_id = get_current_private_target(message)
    if not user_id:
        return

    # 目标 peer 本身是 bot，直接跳过。
    if await is_target_a_bot(message.client, user_id):
        return

    async with _get_user_lock(user_id):
        if await is_known_user(message.client, user_id):
            return

        if not _active(epoch) or not await ensure_not_expired(message.client, user_id):
            return

        pending = get_pending(user_id)
        if pending:
            if is_bot_generated_message(message) or is_forwarded_message(message):
                return

            answer = (message.raw_text or message.text or "").strip()
            if answer == str(pending.get("answer", "")).strip():
                if not await approve_user(message.client, user_id, epoch):
                    return
                with contextlib.suppress(Exception):
                    await message.reply(PASS_TEXT)
                return

            pending["tries"] = int(pending.get("tries", 0)) + 1
            set_pending(user_id, pending)

            if pending["tries"] >= config_int(config, "max_tries", 3):
                await delete_challenge_message(message.client, user_id, pending)
                async with _get_state_lock():
                    if not _active(epoch):
                        return
                    clear_pending(user_id)
                    failed = get_failed()
                    failed.add(user_id)
                    save_failed(failed)
                with contextlib.suppress(Exception):
                    await message.reply(BLOCK_TEXT)
                should_clear_dialog = get_config().get("delete_dialog_on_timeout", True)
                if should_clear_dialog:
                    await asyncio.sleep(1)
                await punish_user(message.client, user_id, should_clear_dialog, epoch)
                return

            with contextlib.suppress(Exception):
                await message.reply(FAIL_TEXT)
            return

        if await should_bypass_by_common_chats(message.client, user_id):
            await approve_user(message.client, user_id, epoch)
            return

        if not _active(epoch):
            return
        if await should_bypass_by_history(message, user_id):
            await approve_user(message.client, user_id, epoch)
            return

        try:
            await start_challenge(message, user_id, epoch)
        except Exception as e:
            logs.error(f"[PMCaptcha] failed to start challenge for {user_id}: {e}")


async def _run_outgoing_logic(message: Message):
    """处理自己主动发起的私聊消息：把对方加入白名单。"""
    epoch = _verification_epoch
    await restore_timeout_tasks(message.client)
    if not _active(epoch):
        return

    if is_service_message(message):
        return
    if is_bot_generated_message(message):
        return

    if not await is_self_initiated_private_message(message) or not _active(epoch):
        return

    user_id = get_current_private_target(message)
    if not user_id:
        return

    async with _get_user_lock(user_id):
        if not await is_known_user(message.client, user_id):
            await approve_user(message.client, user_id, epoch)


@listener(
    is_plugin=False,
    incoming=True,
    outgoing=False,
    privates_only=True,
    ignore_edited=False,
    ignore_forwarded=False,
    support_inline=True,
)
async def pmcaptcha_incoming_handler(message: Message):
    ensure_edited_event_handler(message.client)
    await _run_incoming_logic(message)


@listener(
    is_plugin=False,
    incoming=False,
    outgoing=True,
    privates_only=True,
    ignore_edited=True,
    ignore_forwarded=False,
)
async def pmcaptcha_outgoing_handler(message: Message):
    ensure_edited_event_handler(message.client)
    # 首条私聊消息若是关闭命令，交给管理监听器处理，不抢先恢复过期任务。
    parts = (getattr(message, "raw_text", None) or getattr(message, "text", None) or "").split()
    if (len(parts) >= 2 and parts[1].lower() == "off"
            and parts[0].lower() in {"-pmcaptcha", f"-{alias_command('pmcaptcha')}".lower()}):
        return
    await _run_outgoing_logic(message)


@listener(
    is_plugin=True,
    outgoing=True,
    need_admin=True,
    command="pmcaptcha",
    description=(
        "管理陌生人私聊验证及免验证规则。\n\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} status`：查看开关、配置和验证统计\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} on`：开启验证\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} off`：关闭验证并取消待处理挑战\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} add`：在目标私聊中将对方标记为已通过\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} del`：在目标私聊中重置验证记录，不拉黑\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} timeout &lt;秒&gt;`：设置验证超时，最少 10 秒\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} tries &lt;次数&gt;`：设置最多答错次数，至少 1 次\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} common &lt;数量&gt;`：设置按共同群组数免验证，0 为关闭\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} history &lt;数量&gt;`：设置按历史消息数免验证，0 为关闭\n"
        f"`{_HELP_PREFIX}{alias_command('pmcaptcha')} help`：查看详细规则"
    ),
    parameters="[子命令] [参数]",
)
async def pmcaptcha_command(message: Message):
    args = message.parameter or []
    if args and args[0].lower() == "off":
        config = get_config()
        config["enabled"] = False
        save_config(config)
        _discard_challenges()
        return await message.edit("✅ PMCaptcha 已关闭，待验证任务已取消。")

    await restore_timeout_tasks(message.client)
    if not args:
        return await message.edit(build_help_text(), parse_mode="html")

    sub = args[0].lower()
    config = get_config()

    if sub == "on":
        config["enabled"] = True
        save_config(config)
        return await message.edit("✅ PMCaptcha 已开启。")

    if sub == "timeout":
        if len(args) < 2 or not str(args[1]).isdigit():
            return await message.edit(f"❌ 参数无效。\n用法：<code>-{html.escape(alias_command('pmcaptcha'))} timeout &lt;秒&gt;</code>", parse_mode="html")
        value = max(10, int(args[1]))
        config["timeout"] = value
        save_config(config)
        return await message.edit(f"✅ 验证超时已设置为 `{value}` 秒。", parse_mode="markdown")

    if sub == "tries":
        if len(args) < 2 or not str(args[1]).isdigit():
            return await message.edit(f"❌ 参数无效。\n用法：<code>-{html.escape(alias_command('pmcaptcha'))} tries &lt;次数&gt;</code>", parse_mode="html")
        value = max(1, int(args[1]))
        config["max_tries"] = value
        save_config(config)
        return await message.edit(f"✅ 最大尝试次数已设置为 `{value}`。", parse_mode="markdown")

    if sub == "common":
        if len(args) < 2 or not str(args[1]).isdigit():
            return await message.edit(f"❌ 参数无效。\n用法：<code>-{html.escape(alias_command('pmcaptcha'))} common &lt;数量&gt;</code>", parse_mode="html")
        value = min(MAX_COMMON_CHAT_THRESHOLD, max(0, int(args[1])))
        config["min_common_chats"] = value
        save_config(config)
        return await message.edit(f"✅ 共同群组免验证阈值已设置为 `{value}`。", parse_mode="markdown")

    if sub == "history":
        if len(args) < 2 or not str(args[1]).isdigit():
            return await message.edit(f"❌ 参数无效。\n用法：<code>-{html.escape(alias_command('pmcaptcha'))} history &lt;数量&gt;</code>", parse_mode="html")
        value = min(MAX_HISTORY_MESSAGE_THRESHOLD, max(0, int(args[1])))
        config["min_history_messages"] = value
        save_config(config)
        return await message.edit(f"✅ 聊天记录免验证阈值已设置为 `{value}`。", parse_mode="markdown")

    if sub == "status":
        return await message.edit(build_status_text(), parse_mode="markdown")

    if sub == "help":
        return await message.edit(build_help_text(), parse_mode="html")

    if sub == "add":
        user_id = get_current_private_target(message)
        if not user_id:
            return await message.edit("❌ 请在目标用户私聊中使用此命令。")
        async with _get_user_lock(user_id):
            await approve_user(message.client, user_id, None)
        return await message.edit(f"✅ 已将用户 `{user_id}` 标记为已通过验证。", parse_mode="markdown")

    if sub == "del":
        user_id = get_current_private_target(message)
        if not user_id:
            return await message.edit("❌ 请在目标用户私聊中使用此命令。")
        async with _get_user_lock(user_id):
            await delete_challenge_message(message.client, user_id)
            async with _get_state_lock():
                approved = get_approved()
                approved.discard(user_id)
                save_approved(approved)
                failed = get_failed()
                if user_id in failed:
                    failed.discard(user_id)
                    save_failed(failed)
                clear_pending(user_id)
        return await message.edit(f"✅ 已重置用户 `{user_id}` 的验证状态。", parse_mode="markdown")

    return await message.edit("❌ 未知子命令。")
