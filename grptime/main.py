# -*- coding: utf-8 -*-
import datetime
import html
from collections import defaultdict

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

from telethon.tl.functions.channels import GetParticipantRequest
from telethon.tl.types import ChannelParticipantAdmin, ChannelParticipantCreator


BEIJING_TZ = datetime.timezone(datetime.timedelta(hours=8))


def format_beijing_time(value: datetime.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(BEIJING_TZ).strftime('%Y-%m-%d %H:%M:%S')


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


@listener(
    command="grptime",
    description=(
        "查看当前群组的成员入群时间。\n\n"
        f"`{_HELP_PREFIX}{alias_command('grptime')}`：回复成员的消息可查其入群时间；不回复则查看最早的 5 名\n"
        f"`{_HELP_PREFIX}{alias_command('grptime')} <起始排名> <结束排名>`：按入群先后查看指定范围的成员"
    ),
    parameters="[起始排名] [结束排名]",
)
async def join_time(message: Message):
    """查询用户入群时间。"""
    if message.is_private:
        await message.edit("❌ 此命令仅限群组使用。")
        return

    args = message.parameter
    start = int(args[0]) if len(args) > 0 and args[0].isdigit() else 1
    end = int(args[1]) if len(args) > 1 and args[1].isdigit() else 5
    start = max(start, 1)
    end = max(end, start)

    replied = await message.get_reply_message() if _is_real_reply(message) else None

    if replied:
        user_id = replied.sender_id
        user_name = "用户"
        if replied.sender:
            user_name = html.escape(replied.sender.first_name or str(user_id))
        user_mention = f'<a href="tg://user?id={user_id}">{user_name}</a>'
        try:
            participant_req = await message.client(GetParticipantRequest(
                channel=message.chat_id,
                participant=user_id
            ))
            joined_date = participant_req.participant.date

            if joined_date:
                joined_datetime = format_beijing_time(joined_date)
                await message.edit(f"用户 {user_mention} 的入群时间为：<code>{joined_datetime}</code>",
                                   parse_mode='html')
            else:
                await message.edit(f"无法获取用户 {user_mention} 的入群时间。", parse_mode='html')
        except Exception:
            await message.edit(f"获取用户 {user_mention} 的入群时间时出错（可能已退群）。", parse_mode='html')
    else:
        await message.edit("⏳ 正在统计群成员入群时间…")
        join_month_counts = defaultdict(int)
        join_times = []

        try:
            async for member in message.client.iter_participants(message.chat_id):
                if hasattr(member, 'participant') and member.participant and hasattr(member.participant, 'date'):
                    joined_date = member.participant.date
                    if not joined_date:
                        continue
                    join_month_counts[format_beijing_time(joined_date)[:7]] += 1
                    join_times.append((joined_date, member))

            join_times.sort(key=lambda x: x[0])
            specified_members = join_times[start - 1:end]

            if join_month_counts:
                sorted_months = sorted(join_month_counts.keys())

                # 构建月份统计部分
                month_stats_list = []
                for month in sorted_months:
                    count = join_month_counts[month]
                    month_stats_list.append(f"• {month}: <b>{count}</b> 人")
                month_stats_text = "<blockquote>" + "\n".join(month_stats_list) + "</blockquote>"

                result = f"<b>本群成员入群时间分布：</b>\n{month_stats_text}"

                # 构建最早成员列表部分
                if specified_members:
                    member_list = []
                    for join_date, user in specified_members:
                        name = " ".join(filter(None, [user.first_name, user.last_name])) or str(user.id)
                        joined_datetime = format_beijing_time(join_date)

                        role = ""
                        if hasattr(user, 'participant'):
                            if isinstance(user.participant, ChannelParticipantCreator):
                                role = " (群主)"
                            elif isinstance(user.participant, ChannelParticipantAdmin):
                                role = " (管理员)"

                        member_list.append(f"• <code>{html.escape(name)}</code>{role} ({joined_datetime})")

                    result += f"\n\n<b>第 {start}-{end} 位进群的成员：</b>\n" + "\n".join(member_list)

                await message.edit(result, parse_mode='html')
            else:
                await message.edit("ℹ️ 未查到群成员入群时间。")
        except Exception as e:
            await message.edit(f"❌ <b>统计时发生错误：</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')
        return
