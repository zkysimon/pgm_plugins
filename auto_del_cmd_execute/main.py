# -*- coding: utf-8 -*-
import contextlib

from pagermaid.enums import Message
from pagermaid.listener import listener

@listener(
    # 监听所有发出的消息
    outgoing=True,
    # 不监听收到的消息
    incoming=False
)
async def auto_del_slash_cmd(message: Message):
    """自动删除以 / 开头的已发送命令。"""
    # 使用 contextlib.suppress 忽略可能发生的错误（如消息已被删除）
    with contextlib.suppress(Exception):
        if message.text and message.text.strip().startswith("/"):
            # 删除消息
            await message.delete()
