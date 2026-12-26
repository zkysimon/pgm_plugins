# -*- coding: utf-8 -*-
import html
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.types import MessageEntityMentionName

from pagermaid.listener import listener
from pagermaid.enums import Message


@listener(
    command='dc',
    description="获取指定用户或当前群组的 DC。",
    parameters="<可选: @用户/ID>"
)
async def dc_checker(message: Message):
    """获取用户或群组的 DC"""

    # 检查是否有参数或回复，以判断是查询用户还是群组
    is_user_query = bool(message.parameter or message.reply_to_msg_id)

    # --- 逻辑 1: 查询单个用户 ---
    if is_user_query:
        await message.edit("🔍 正在查询用户 DC...")
        target_user = None
        user_info = None
        try:
            if message.reply_to_msg_id:
                reply_message = await message.get_reply_message()
                if not reply_message or not reply_message.sender_id:
                    return await message.edit("❌ 无法获取被回复的用户信息。")
                user_id = reply_message.sender_id
                # 对于用户，使用 GetFullUserRequest 获取更完整的信息
                target_user_full = await message.client(GetFullUserRequest(user_id))
                user_info = target_user_full.users[0]
            else:
                user_entity = await message.client.get_entity(message.parameter[0])
                target_user_full = await message.client(GetFullUserRequest(user_entity.id))
                user_info = target_user_full.users[0]

        except Exception as e:
            return await message.edit(f"❌ <b>查询用户失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')

        if not user_info or not hasattr(user_info, 'photo') or not user_info.photo:
            return await message.edit("ℹ️ <b>无法查询</b>\n对方可能没有设置头像，或者头像对我不可见。")

        user_name = html.escape(user_info.first_name or "该用户")
        dc_id = user_info.photo.dc_id
        return await message.edit(f"👤 <b>{user_name}</b> 所在的数据中心为: <b>DC {dc_id}</b>", parse_mode='html')

    # --- 逻辑 2: 查询当前群组 ---
    else:
        if message.is_private:
            return await message.edit("ℹ️ 在私聊中，请回复一位用户或提供其ID来查询。")

        await message.edit("🔍 正在查询当前群组的 DC...")
        try:
            chat = await message.get_chat()
            if not hasattr(chat, 'photo') or not chat.photo:
                return await message.edit("ℹ️ <b>无法查询</b>\n当前群组没有设置头像。")

            dc_id = chat.photo.dc_id
            chat_title = html.escape(chat.title)
            await message.edit(f"🏢 <b>{chat_title}</b> 所在的数据中心为: <b>DC {dc_id}</b>", parse_mode='html')

        except Exception as e:
            await message.edit(f"❌ <b>查询群组信息失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')