# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
import html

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

# 导入 Telethon 的相关错误类型和底层函数
from telethon.errors.rpcerrorlist import ChatAdminRequiredError, UserAdminInvalidError, FloodWaitError
from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.types import ChannelParticipantCreator


@listener(
    command="getdel",
    groups_only=True,
    need_admin=True,
    parameters="[clean]",
    description=(
        "统计或移出本群中已注销的账号。\n\n"
        f"`{_HELP_PREFIX}{alias_command('getdel')}`：仅统计，不移出任何成员\n"
        f"`{_HELP_PREFIX}{alias_command('getdel')} clean`：移出已注销的账号；也可用「清理」，需有封禁成员权限"
    ),
)
async def get_del(message: Message):
    """获取并可选清理群组内的已注销账号"""

    args = [arg.casefold() for arg in (message.parameter or [])]
    if args not in ([], ["clean"], ["清理"]):
        command = html.escape(alias_command("getdel"))
        return await message.edit(
            f"❌ 参数不正确。统计：<code>-{command}</code>；清理：<code>-{command} clean</code>",
            parse_mode="html",
        )
    should_kick = bool(args)

    if should_kick:
        await message.edit("⏳ 正在检查清理权限...")
        try:
            me = await message.client.get_me()
            participant_info = await message.client(GetParticipantRequest(
                channel=message.chat_id,
                participant=me
            ))
            participant = participant_info.participant
            rights = getattr(participant, "admin_rights", None)
            if not (isinstance(participant, ChannelParticipantCreator) or getattr(rights, "ban_users", False)):
                return await message.edit(
                    "❌ <b>权限不足</b>\n我需要<b>封禁用户 (Ban Users)</b> 的权限才能执行清理操作。", parse_mode='html')
        except Exception as e:
            return await message.edit(
                f"❌ 无法验证我的权限，请确保我是本群组的管理员。\n\n<b>根本原因:</b> <code>{html.escape(repr(e))}</code>",
                parse_mode='html')

    await message.edit("⏳ 正在遍历群成员，请稍候...")
    member_count = 0
    kicked_count = 0
    failed_count = 0

    try:
        async for member in message.client.iter_participants(message.chat_id):
            if member.deleted:
                member_count += 1
                if should_kick:
                    try:
                        await message.client.edit_permissions(
                            message.chat_id,
                            member.id,
                            until_date=datetime.now() + timedelta(minutes=5),
                            view_messages=False
                        )
                        kicked_count += 1
                    except FloodWaitError as e:
                        return await message.edit(
                            f"⚠️ Telegram 限流，清理已停止。已移出 {kicked_count} 个，"
                            f"请等待 {e.seconds} 秒后再试。"
                        )
                    except (UserAdminInvalidError, ChatAdminRequiredError):
                        return await message.edit(
                            f"❌ 没有足够权限继续清理，已停止。已移出 {kicked_count} 个。"
                        )
                    except Exception:
                        failed_count += 1

        if should_kick:
            await message.edit(
                f"{'⚠️ 部分账号未能移出' if failed_count else '✅ 清理完毕'}\n\n"
                f"已注销账号：<code>{member_count}</code> 个；已移出：<code>{kicked_count}</code> 个；"
                f"失败：<code>{failed_count}</code> 个。",
                parse_mode='html')
        else:
            await message.edit(
                f"ℹ️ <b>已注销账号</b>\n\n本群共 <code>{member_count}</code> 个已注销账号。\n清理：<code>-{html.escape(alias_command('getdel'))} clean</code>",
                parse_mode='html')

    except ChatAdminRequiredError:
        await message.edit("❌ <b>权限不足</b>\n我需要管理员权限才能获取成员列表。", parse_mode='html')
    except Exception as e:
        await message.edit(f"❌ <b>发生错误</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')