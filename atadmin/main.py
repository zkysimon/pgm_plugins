# -*- coding: utf-8 -*-
from telethon.tl.types import ChannelParticipantsAdmins

from pagermaid.listener import listener
from pagermaid.enums import Message


def _topic_id(message: Message) -> int | None:
    """返回消息所在话题 ID；普通群或 General 话题返回 None。"""
    reply = getattr(message, "reply_to", None)
    if reply is not None and getattr(reply, "forum_topic", False):
        topic_id = getattr(reply, "reply_to_top_id", None) or getattr(
            reply, "reply_to_msg_id", None
        )
        return topic_id if topic_id and topic_id != 1 else None
    return None


@listener(
    command="atadmin",
    description="提醒本群管理员（仅限群组）。",
    groups_only=True,
    parameters="[留言]",
)
async def at_admins(message: Message):
    admins = []

    try:
        async for user in message.client.iter_participants(
            message.chat_id, filter=ChannelParticipantsAdmins()
        ):
            if not user.bot and not user.deleted:
                admins.append(f"[{user.first_name}](tg://user?id={user.id})")
    except Exception:
        return await message.edit("❌ 获取管理员列表失败。")

    if not admins:
        return await message.edit("ℹ️ 未找到可提醒的管理员。")

    say = message.arguments or "召唤本群所有管理员"
    send_list = " , ".join(admins)
    send_kwargs = {}
    topic_id = _topic_id(message)

    if topic_id:
        send_kwargs["reply_to"] = topic_id
    elif hasattr(message, "reply_to_msg_id") and message.reply_to_msg_id:
        send_kwargs["reply_to"] = message.reply_to_msg_id

    await message.client.send_message(
        message.chat_id,
        f"{say}：\n\n{send_list}",
        **send_kwargs,
    )
    await message.delete()
