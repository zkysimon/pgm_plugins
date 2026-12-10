# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
from asyncio import sleep
import html

from pagermaid.listener import listener
from pagermaid.utils import alias_command
from pagermaid.enums import Message

# 导入 Telethon 的相关错误类型和底层函数
from telethon.errors.rpcerrorlist import ChatAdminRequiredError, UserAdminInvalidError, FloodWaitError
from telethon.tl.functions.channels import GetParticipantRequest


@listener(
    command="getdel",
    groups_only=True,
    need_admin=True,
    parameters="[可选: clean]",
    description="获取当前群组的死号（已注销账号）数量，可选进行清理。",
)
async def get_del(message: Message):
    """获取并可选清理群组内的已注销账号"""

    kick_keyword = ' '.join(message.parameter).lower()
    should_kick = "clean" in kick_keyword or "清理" in kick_keyword

    if should_kick:
        await message.edit("⏳ 正在检查清理权限...")
        try:
            me = await message.client.get_me()
            participant_info = await message.client(GetParticipantRequest(
                channel=message.chat_id,
                participant=me
            ))
            participant = participant_info.participant
            if not (hasattr(participant,
                            'admin_rights') and participant.admin_rights and participant.admin_rights.ban_users):
                # 【代码修正处】
                return await message.edit(
                    "❌ <b>权限不足</b>\n我需要<b>封禁用户 (Ban Users)</b> 的权限才能执行清理操作。", parse_mode='html')
        except Exception as e:
            return await message.edit(
                f"❌ 无法验证我的权限，请确保我是本群组的管理员。\n\n<b>根本原因:</b> <code>{html.escape(repr(e))}</code>",
                parse_mode='html')

    await message.edit("⏳ 正在遍历群成员，请稍候...")
    member_count = 0
    kicked_count = 0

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
                        await message.edit(
                            f"🕒 <b>操作频繁</b>\nTelegram 服务器限制了此操作，请等待 {e.seconds} 秒后再试。",
                            parse_mode='html')
                        await sleep(e.seconds)
                    except (UserAdminInvalidError, ChatAdminRequiredError):
                        # 【代码修正处】
                        return await message.edit("❌ <b>权限丢失</b>\n在操作过程中失去了封禁权限，清理已中止。",
                                                  parse_mode='html')
                    except Exception:
                        pass

        if should_kick:
            await message.edit(
                f"✅ <b>清理完毕</b>\n\n此群组共有死号 <code>{member_count}</code> 个，已成功移出 <code>{kicked_count}</code> 个。",
                parse_mode='html')
        else:
            await message.edit(
                f"ℹ️ <b>统计完毕</b>\n\n此群组的死号数量为: <code>{member_count}</code>。\n如需清理，请使用 <code>-{html.escape(alias_command('getdel'))} clean</code> 命令。",
                parse_mode='html')

    except ChatAdminRequiredError:
        await message.edit("❌ <b>权限不足</b>\n我需要管理员权限才能获取成员列表。", parse_mode='html')
    except Exception as e:
        await message.edit(f"❌ <b>发生错误</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')