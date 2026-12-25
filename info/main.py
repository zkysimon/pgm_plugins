# -*- coding: utf-8 -*-
import html
from telethon import types, functions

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


# --- 辅助函数 ---

async def get_chat_info(chat) -> str:
    """获取群组/聊天的详细信息"""
    try:
        info = "<b>🏢 群组信息</b>\n"
        if hasattr(chat, 'id'): info += f"• <b>ID：</b> <code>{chat.id}</code>\n"
        if hasattr(chat, 'title') and chat.title: info += f"• <b>标题：</b> {html.escape(chat.title)}\n"

        chat_type = "未知"
        if isinstance(chat, types.User):
            chat_type = "私聊"
        elif isinstance(chat, types.Chat):
            chat_type = "普通群组"
        elif isinstance(chat, types.Channel):
            chat_type = "频道" if chat.broadcast else "超级群组"

        info += f"• <b>类型：</b> {chat_type}\n"
        if hasattr(chat, 'participants_count') and chat.participants_count:
            info += f"• <b>成员数：</b> {chat.participants_count:,}\n"
        if hasattr(chat, 'about') and chat.about:
            description = chat.about[:100] + "..." if len(chat.about) > 100 else chat.about
            info += f"• <b>描述：</b> {html.escape(description)}\n"
        if hasattr(chat, 'username') and chat.username:
            info += f"• <b>用户名：</b> @{chat.username}\n"
            info += f"• <b>链接：</b> https://t.me/{chat.username}\n"
        if hasattr(chat, 'restricted') and chat.restricted: info += f"• <b>受限状态：</b> ⚠️ 受限\n"
        if hasattr(chat, 'verified') and chat.verified: info += f"• <b>认证状态：</b> ✅ 已认证\n"
        return info + "\n"
    except Exception as e:
        return f"<b>❌ 群组信息获取失败：</b> {html.escape(str(e))}\n\n"


async def get_user_info(client, user) -> str:
    """获取用户的详细信息"""
    try:
        info = f"<b>👤 用户信息</b>\n"
        if hasattr(user, 'id'): info += f"• <b>ID：</b> <code>{user.id}</code>\n"
        if hasattr(user, 'username') and user.username:
            info += f"• <b>用户名：</b> @{user.username}\n"
        else:
            info += f"• <b>用户名：</b> 无\n"

        full_name = (user.first_name or "") + (" " + user.last_name if user.last_name else "")
        if full_name: info += f"• <b>全名：</b> {html.escape(full_name)}\n"

        # 【功能增加】获取 DC
        if hasattr(user, 'photo') and user.photo and hasattr(user.photo, 'dc_id'):
            info += f"• <b>数据中心：</b> DC {user.photo.dc_id}\n"

        # 【功能增加】获取手机号 (仅对联系人可见)
        if hasattr(user, 'phone') and user.phone:
            info += f"• <b>手机号：</b> <code>+{user.phone}</code>\n"

        info += f"• <b>机器人：</b> {'✅ 是' if user.bot else '❌ 否'}\n"
        info += f"• <b>Premium：</b> {'✅ 是' if user.premium else '❌ 否'}\n"
        info += f"• <b>认证：</b> {'✅ 已认证' if user.verified else '❌ 未认证'}\n"
        info += f"• <b>受限：</b> {'⚠️ 是' if user.restricted else '✅ 否'}\n"
        info += f"• <b>状态：</b> {'❌ 已删除' if user.deleted else '✅ 正常'}\n"

        try:
            full_user = await client.get_entity(user.id)
            if hasattr(full_user, 'about') and full_user.about:
                bio = full_user.about[:50] + "..." if len(full_user.about) > 50 else full_user.about
                info += f"• <b>简介：</b> {html.escape(bio)}\n"
        except Exception:
            pass
        return info + "\n"
    except Exception as e:
        return f"<b>❌ 用户信息获取失败：</b> {html.escape(str(e))}\n\n"


async def get_common_chats_info(client, user) -> str:
    """获取与用户的共同群组信息"""
    try:
        if not hasattr(user, 'id'): return ""
        result = await client(functions.messages.GetCommonChatsRequest(user_id=user.id, max_id=0, limit=100))
        common_chats = getattr(result, 'chats', [])
        if not common_chats: return "<b>🔗 共同群组：</b> 0个\n\n"

        info = f"<b>🔗 共同群组 ({len(common_chats)}个)</b>\n"
        for i, chat in enumerate(common_chats[:5], 1):
            title = html.escape(getattr(chat, 'title', '未知群组')[:30])
            info += f"• {i}. {title}\n"
        if len(common_chats) > 5: info += f"• ... 等 {len(common_chats) - 5} 个群组\n"
        return info + "\n"
    except Exception:
        return "<b>🔗 共同群组：</b> ❌ 获取失败 (可能对方设置了隐私)\n\n"


# --- 主命令监听器 ---

@listener(
    command="info",
    description=(
        "查看当前聊天或被回复用户的 Telegram 资料。\n\n"
        f"`{_HELP_PREFIX}{alias_command('info')}`：直接发送查看当前聊天；回复消息则查看发件人的资料与共同群组"
    ),
)
async def handle_info(message: Message):
    """处理 info 命令"""
    await message.edit("⏳ 正在查询信息…")
    try:
        replied = await message.get_reply_message()
        reply_user = replied.sender if replied and replied.sender else None

        info_message = "<b>📊 信息查询结果</b>\n"
        info_message += "——————————————\n\n"

        if reply_user:
            info_message += await get_user_info(message.client, reply_user)
            info_message += await get_common_chats_info(message.client, reply_user)
        else:
            chat = await message.get_chat()
            info_message += await get_chat_info(chat)

        await message.edit(info_message, parse_mode='html', link_preview=False)
    except Exception as e:
        await message.edit(f"❌ <b>获取信息失败</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')