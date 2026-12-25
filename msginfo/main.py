# -*- coding: utf-8 -*-
import html
import os
import tempfile

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.utils import alias_command
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)


MAX_INLINE_LEN = 3500
MAX_REPR_LEN = 700
MAX_TEXT_LEN = 900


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


def _short(value, limit=MAX_REPR_LEN) -> str:
    try:
        text = repr(value)
    except Exception as e:
        text = f"<repr failed: {type(e).__name__}: {e}>"
    if len(text) > limit:
        text = text[:limit] + "...<truncated>"
    return text


def _safe_text(value, limit=MAX_TEXT_LEN) -> str:
    if value is None:
        return "None"
    text = str(value)
    if len(text) > limit:
        text = text[:limit] + "...<truncated>"
    return text


def _field(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception as e:
        return f"<getattr failed: {type(e).__name__}: {e}>"


def _object_attrs(obj, names) -> list[str]:
    if obj is None:
        return ["None"]
    lines = [f"class={obj.__class__.__module__}.{obj.__class__.__name__}"]
    for name in names:
        value = _field(obj, name)
        if value is not None:
            lines.append(f"{name}={_short(value)}")
    return lines


def _entity_summary(entity) -> list[str]:
    names = (
        "id",
        "access_hash",
        "bot",
        "contact",
        "mutual_contact",
        "verified",
        "deleted",
        "scam",
        "fake",
        "premium",
        "first_name",
        "last_name",
        "username",
        "usernames",
        "title",
        "broadcast",
        "megagroup",
        "gigagroup",
    )
    return _object_attrs(entity, names)


def _tl_summary(obj) -> list[str]:
    names = (
        "user_id",
        "chat_id",
        "channel_id",
        "bot_id",
        "business_connection_id",
        "reply_to_msg_id",
        "reply_to_top_id",
        "saved_from_msg_id",
    )
    return _object_attrs(obj, names)


def _message_summary(msg: Message) -> list[str]:
    names = (
        "id",
        "date",
        "chat_id",
        "sender_id",
        "out",
        "mentioned",
        "media_unread",
        "silent",
        "post",
        "from_scheduled",
        "legacy",
        "edit_hide",
        "pinned",
        "noforwards",
        "invert_media",
        "offline",
        "is_private",
        "is_group",
        "is_channel",
        "is_reply",
        "reply_to_msg_id",
        "via_bot_id",
        "via_business_bot_id",
        "views",
        "forwards",
        "edit_date",
        "grouped_id",
        "restriction_reason",
        "ttl_period",
        "quick_reply_shortcut_id",
        "effect",
        "factcheck",
    )
    lines = [f"class={msg.__class__.__module__}.{msg.__class__.__name__}"]
    for name in names:
        value = _field(msg, name)
        if value is not None:
            lines.append(f"{name}={_short(value)}")
    return lines


async def _build_report(command_msg: Message, target: Message) -> str:
    lines = []
    lines.append("# msginfo")
    lines.append("")
    lines.append("## target message")
    lines.extend(_message_summary(target))

    lines.append("")
    lines.append("## text")
    lines.append(f"raw_text={_safe_text(_field(target, 'raw_text'))}")
    lines.append(f"text={_safe_text(_field(target, 'text'))}")
    lines.append(f"message={_safe_text(_field(target, 'message'))}")

    lines.append("")
    lines.append("## peer_id")
    lines.extend(_tl_summary(_field(target, "peer_id")))

    lines.append("")
    lines.append("## from_id")
    lines.extend(_tl_summary(_field(target, "from_id")))

    lines.append("")
    lines.append("## via_bot")
    lines.append(f"via_bot={_short(_field(target, 'via_bot'))}")
    lines.append(f"via_bot_id={_short(_field(target, 'via_bot_id'))}")
    lines.append(f"via_business_bot_id={_short(_field(target, 'via_business_bot_id'))}")

    lines.append("")
    lines.append("## reply/fwd/action/markup")
    for name in ("reply_to", "fwd_from", "action", "service", "reply_markup", "buttons"):
        lines.append(f"{name}={_short(_field(target, name))}")

    lines.append("")
    lines.append("## media")
    for name in ("media", "photo", "document", "sticker", "video", "audio", "voice", "gif", "file"):
        lines.append(f"{name}={_short(_field(target, name))}")

    sender = _field(target, "sender")
    if sender is None:
        try:
            sender = await target.get_sender()
        except Exception as e:
            sender = f"<get_sender failed: {type(e).__name__}: {e}>"

    chat = _field(target, "chat")
    if chat is None:
        try:
            chat = await target.get_chat()
        except Exception as e:
            chat = f"<get_chat failed: {type(e).__name__}: {e}>"

    lines.append("")
    lines.append("## sender entity")
    lines.extend(_entity_summary(sender))

    lines.append("")
    lines.append("## chat entity")
    lines.extend(_entity_summary(chat))

    lines.append("")
    lines.append("## command message")
    lines.append(f"command_id={_short(_field(command_msg, 'id'))}")
    lines.append(f"command_chat_id={_short(_field(command_msg, 'chat_id'))}")
    lines.append(f"command_sender_id={_short(_field(command_msg, 'sender_id'))}")

    return "\n".join(lines)


async def _send_report(message: Message, report: str):
    escaped = html.escape(report)
    if len(escaped) <= MAX_INLINE_LEN:
        return await message.edit(f"<pre>{escaped}</pre>", parse_mode="html")

    path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as file:
            path = file.name
            file.write(report)
        await message.client.send_file(
            message.chat_id,
            path,
            caption="消息字段报告",
            reply_to=_topic_id(message) or getattr(message, "reply_to_msg_id", None),
        )
        await message.edit("ℹ️ 报告超过消息长度限制，已作为 TXT 文件发送。")
    finally:
        if path and os.path.exists(path):
            os.remove(path)


@listener(
    is_plugin=True,
    outgoing=True,
    command="msginfo",
    need_admin=True,
    description=(
        "查看 Telegram 消息字段。\n\n"
        f"`{_HELP_PREFIX}{alias_command('msginfo')}`：回复目标消息查看它的字段；不回复时查看命令消息本身"
    ),
)
async def msginfo(message: Message):
    target = None
    try:
        if _is_real_reply(message):
            target = await message.get_reply_message()
    except Exception:
        target = None

    if target is None:
        target = message

    report = await _build_report(message, target)
    await _send_report(message, report)
