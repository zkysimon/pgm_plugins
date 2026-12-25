# -*- coding: utf-8 -*-
import hashlib
import html
import json
import secrets
import time

from telethon.extensions import html as tg_html

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.services import sqlite
from pagermaid.utils import alias_command

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)


NOTE_DB_KEY = "note.data"
CLEAR_CONFIRM_SECONDS = 60
_pending_clear: tuple[int, int, float, str, bytes] | None = None


def load_notes() -> dict:
    """从数据库加载全部笔记。"""
    try:
        data = json.loads(sqlite.get(NOTE_DB_KEY, "{}"))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def save_notes(notes: dict) -> None:
    """保存全部笔记到数据库。"""
    sqlite[NOTE_DB_KEY] = json.dumps(notes, ensure_ascii=False)


def split_name_and_content(text: str) -> tuple[str, str]:
    """把 `名称 内容` 拆成两段，内容允许包含空格。"""
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        return "", ""
    return parts[0].strip(), parts[1].strip()


async def get_reply_text(message: Message) -> str:
    """获取回复消息中的文本，保留原有格式（转为 HTML 存储）。"""
    replied = await message.get_reply_message()
    if not replied:
        return ""

    raw = (getattr(replied, "raw_text", None) or "").strip()
    if not raw:
        return ""

    return tg_html.unparse(replied.raw_text, replied.entities or []).strip()


@listener(
    command="note",
    description=(
        "保存、读取或删除个人笔记。\n\n"
        f"`{_HELP_PREFIX}{alias_command('note')} list`：列出笔记名\n"
        f"`{_HELP_PREFIX}{alias_command('note')} &lt;笔记名&gt;`：读取对应笔记\n"
        f"`{_HELP_PREFIX}{alias_command('note')} add &lt;笔记名&gt; [内容]`：保存笔记；省略内容时须回复一条消息\n"
        f"`{_HELP_PREFIX}{alias_command('note')} del &lt;笔记名&gt;`：删除指定笔记\n"
        f"`{_HELP_PREFIX}{alias_command('note')} delall`：清空所有笔记；须本人在同一聊天 1 分钟内按提示确认"
    ),
    parameters="[笔记名或子命令] [参数]",
)
async def note(message: Message):
    global _pending_clear
    args = message.parameter or []
    cmd = html.escape(alias_command("note"))

    if not args:
        return await message.edit(
            "ℹ️ <b>笔记</b>\n\n"
            f"<code>-{cmd} add &lt;笔记名&gt; &lt;内容&gt;</code>：保存新笔记\n"
            f"<code>-{cmd} add &lt;笔记名&gt;</code>：回复消息时保存其内容\n"
            f"<code>-{cmd} del &lt;笔记名&gt;</code>：删除笔记\n"
            f"<code>-{cmd} delall</code>：清空全部笔记（需确认）\n"
            f"<code>-{cmd} list</code>：列出笔记名\n"
            f"<code>-{cmd} &lt;笔记名&gt;</code>：读取笔记",
            parse_mode="html"
        )

    action = args[0].lower()
    notes = load_notes()

    if action == "list":
        if not notes:
            return await message.edit("ℹ️ 暂无笔记。")

        names = "\n".join(f"• <code>{html.escape(name)}</code>" for name in sorted(notes))
        return await message.edit(f"<b>已保存的笔记</b>\n{names}", parse_mode="html")

    if action == "add":
        raw_text = " ".join(args[1:]).strip()
        note_name, note_content = split_name_and_content(raw_text)

        if raw_text and not note_content:
            note_name = raw_text
            note_content = await get_reply_text(message)
        else:
            # 命令参数直接输入的内容按纯文本转义存储
            note_content = html.escape(note_content)

        if not note_name or not note_content:
            return await message.edit(
                f"❌ 缺少笔记名或内容。\n用法：<code>-{cmd} add &lt;笔记名&gt; &lt;内容&gt;</code>\n也可回复消息后发送 <code>-{cmd} add &lt;笔记名&gt;</code>",
                parse_mode="html"
            )

        notes[note_name] = note_content
        save_notes(notes)
        return await message.edit(
            f"✅ 已保存笔记 <code>{html.escape(note_name)}</code>",
            parse_mode="html"
        )

    if action == "del":
        note_name = " ".join(args[1:]).strip()
        if not note_name:
            return await message.edit(
                f"❌ 缺少笔记名。\n用法：<code>-{cmd} del &lt;笔记名&gt;</code>",
                parse_mode="html"
            )

        if note_name not in notes:
            return await message.edit(
                f"❌ 笔记不存在：<code>{html.escape(note_name)}</code>",
                parse_mode="html"
            )

        del notes[note_name]
        save_notes(notes)
        return await message.edit(
            f"✅ 已删除笔记 <code>{html.escape(note_name)}</code>",
            parse_mode="html"
        )

    if action == "delall":
        # 清空全部笔记只能由本人发起和确认，不接受转发或 sudo 代用。
        if not message.out or message.fwd_from is not None or not message.sender_id:
            return
        me = await message.client.get_me()
        if me is None or message.sender_id != me.id or message.chat_id is None:
            return
        notes = load_notes()
        if not notes:
            return await message.edit("ℹ️ 暂无笔记。")

        fingerprint = hashlib.sha256(json.dumps(notes, sort_keys=True).encode()).digest()
        now = time.monotonic()
        if len(args) == 1:
            code = secrets.token_hex(4)
            _pending_clear = (
                message.sender_id, message.chat_id, now + CLEAR_CONFIRM_SECONDS, code, fingerprint,
            )
            return await message.edit(
                f"⚠️ 将清空全部 {len(notes)} 条笔记。\n"
                f"如确认，请在 1 分钟内在此聊天发送 <code>-{cmd} delall confirm {code}</code>",
                parse_mode="html",
            )

        if len(args) == 3 and args[1] == "confirm":
            pending = _pending_clear
            if (
                pending is not None
                and pending[:2] == (message.sender_id, message.chat_id)
                and now < pending[2]
                and len(args[2]) == 8 and args[2].isascii()
                and secrets.compare_digest(args[2], pending[3])
            ):
                _pending_clear = None
                if pending[4] == fingerprint:
                    save_notes({})
                    return await message.edit("✅ 已清空全部笔记。")
            return await message.edit(
                f"❌ 确认无效、已过期或笔记有变动。请重新发送 <code>-{cmd} delall</code>。",
                parse_mode="html",
            )
        return await message.edit(f"用法：<code>-{cmd} delall</code>", parse_mode="html")

    note_name = " ".join(args).strip()
    if note_name not in notes:
        return await message.edit(
            f"❌ 笔记不存在：<code>{html.escape(note_name)}</code>",
            parse_mode="html"
        )

    content = notes[note_name]
    try:
        return await message.edit(content, parse_mode="html")
    except Exception:
        # 兼容旧版保存的纯文本笔记
        return await message.edit(html.escape(content), parse_mode="html")
