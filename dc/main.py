"""通过 Telegram 头像信息查询用户或当前群组的 DC。"""
import html

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.services import sqlite
from pagermaid.utils import alias_command
from telethon.tl.functions.users import GetFullUserRequest

_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)


async def show(message, text):
    return await message.edit(text, parse_mode="html", link_preview=False)


@listener(
    command="dc",
    description=(
        "查询头像文件所在的 Telegram 数据中心（DC）。\n\n"
        f"`{_HELP_PREFIX}{alias_command('dc')}`：回复用户消息查询其头像 DC；不回复则查询当前群组\n"
        f"`{_HELP_PREFIX}{alias_command('dc')} <用户名>`：按用户名查询用户头像 DC"
    ),
    parameters="[用户名]",
)
async def dc_checker(message: Message):
    if message.parameter or message.reply_to_msg_id:
        await show(message, "⏳ 正在查询用户头像的 DC…")
        try:
            if message.reply_to_msg_id:
                reply = await message.get_reply_message()
                if not reply or not reply.sender_id:
                    return await show(message, "❌ 无法获取所回复消息的发送者。")
                user_id = reply.sender_id
            else:
                entity = await message.client.get_entity(message.parameter[0])
                user_id = entity.id
            result = await message.client(GetFullUserRequest(user_id))
            user = result.users[0]
            dc_id = getattr(getattr(user, "photo", None), "dc_id", None)
            if dc_id is None:
                return await show(message, "ℹ️ 无法查询 DC：对方没有头像，或头像不可见。")
            return await show(message, f"ℹ️ {html.escape(user.first_name or '该用户')} 的头像数据中心：<code>DC {int(dc_id)}</code>")
        except Exception as error:
            return await show(message, f"❌ 查询用户 DC 失败（{html.escape(type(error).__name__)}）。")

    if message.is_private:
        usage = html.escape(f"{_HELP_PREFIX}{alias_command('dc')} <用户名>")
        return await show(message, f"ℹ️ 私聊中请回复一条用户消息，或指定用户。\n用法：<code>{usage}</code>")
    await show(message, "⏳ 正在查询群组头像的 DC…")
    try:
        chat = await message.get_chat()
        dc_id = getattr(getattr(chat, "photo", None), "dc_id", None)
        if dc_id is None:
            return await show(message, "ℹ️ 无法查询 DC：当前群组没有可见头像。")
        return await show(message, f"ℹ️ {html.escape(chat.title)} 的头像数据中心：<code>DC {int(dc_id)}</code>")
    except Exception as error:
        return await show(message, f"❌ 查询群组 DC 失败（{html.escape(type(error).__name__)}）。")
