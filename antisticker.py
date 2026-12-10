# -*- coding: utf-8 -*-
from typing import Optional

from pagermaid.enums import Message
from pagermaid.listener import listener

# 缓存自己的 user id，避免每条被回复的消息都请求一次 get_me
_me_id = None  # type: Optional[int]


async def _get_me_id(client):
    global _me_id
    if _me_id is None:
        me = await client.get_me()
        if me is not None:
            _me_id = me.id
    return _me_id


@listener(
    # 只监听别人发来的消息；不写 outgoing=False 的话默认 outgoing=True，
    # 事件过滤器会变成「全部消息」，自己回复自己的贴纸也会被删掉
    incoming=True,
    outgoing=False,
    # 编辑旧消息不应该再次触发删除
    ignore_edited=True,
    description="别人回复本账号发出的贴纸时，自动撤回该贴纸。",
)
async def auto_del_sticker_listener(message: Message):
    """别人回复我发的贴纸时，自动删除那张贴纸。

    - 只处理 incoming（别人发的）消息，自己回复不触发
    - 被回复的消息必须是自己发的贴纸
    - 任何错误静默处理，避免在聊天里刷错误消息
    """
    # 1. 不是回复，直接跳过
    if not message.is_reply:
        return

    # 2. 转发来的消息不处理（部分 Modify 版本的 ignore_forwarded 参数未生效）
    if getattr(message, "fwd_from", None):
        return

    try:
        # 3. 回复者就是自己时再兜底拦一次（例如收藏夹、多客户端同账号）
        me_id = await _get_me_id(message.client)
        if me_id is None:
            return
        if message.sender_id is not None and message.sender_id == me_id:
            return

        # 4. 取出被回复的消息，必须是一张贴纸
        replied_message = await message.get_reply_message()
        if not replied_message or not replied_message.sticker:
            return

        # 5. 只删自己发的贴纸（匿名管理员等 sender_id 为空的情况一律跳过）
        if replied_message.sender_id != me_id:
            return

        # 6. 删除这张贴纸
        await replied_message.delete()

    except Exception:
        # 权限不足、消息已删除等情况不打扰聊天
        pass
