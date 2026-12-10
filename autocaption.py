from pagermaid.listener import listener
from pagermaid.enums import Message
from telethon.tl.types import (
    MessageMediaDocument,
    DocumentAttributeFilename,
    DocumentAttributeImageSize,
    DocumentAttributeAudio,
    DocumentAttributeSticker,
    DocumentAttributeVideo,
    DocumentAttributeAnimated,
)


def unit_convert(byte: int) -> str:
    """将字节数转换为可读格式。"""
    units = ['B', 'KB', 'MB', 'GB']
    idx = 0
    while byte >= 1024 and idx < len(units) - 1:
        byte /= 1024
        idx += 1
    return f"{round(byte, 2)} {units[idx]}"


def duration_convert(duration) -> str:
    """将秒数转换为 HH:MM:SS 格式。"""
    duration = int(duration)
    hours, remainder = divmod(duration, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


# 自动处理转发媒体，不提供手动命令。
@listener(is_plugin=True, outgoing=True, incoming=False, ignore_edited=True)
async def auto_caption_file(context: Message):
    if not context.media or not isinstance(context.media, MessageMediaDocument):
        return

    doc = context.media.document
    lines = []

    for attr in doc.attributes:
        # 过滤 sticker / 动画 / 圆形视频
        if isinstance(attr, (DocumentAttributeSticker, DocumentAttributeAnimated)):
            return
        if isinstance(attr, DocumentAttributeVideo) and attr.round_message:
            return

        if isinstance(attr, DocumentAttributeFilename):
            lines.append(f"文件名：`{attr.file_name}`")
        elif isinstance(attr, DocumentAttributeImageSize):
            lines.append(f"图片尺寸：`{attr.w}x{attr.h}`")
        elif isinstance(attr, DocumentAttributeAudio):
            if attr.title:
                lines.append(f"歌曲名：`{attr.title}`")
            if attr.performer:
                lines.append(f"歌手：`{attr.performer}`")
            label = "语音时长" if attr.voice else "音乐时长"
            lines.append(f"{label}：`{duration_convert(attr.duration)}`")
        elif isinstance(attr, DocumentAttributeVideo):
            lines.append(f"视频尺寸：`{attr.w}x{attr.h}`")
            lines.append(f"视频时长：`{duration_convert(attr.duration)}`")
            lines.append(f"应用内播放：`{'是' if attr.supports_streaming else '否'}`")

    lines.append(f"文件类型：`{doc.mime_type}`")
    lines.append(f"文件大小：`{unit_convert(doc.size)}`")
    lines.append(f"DC：`{doc.dc_id}`")

    info = "\n".join(lines)
    if context.text:
        text = f"{context.text}\n`=============`\n{info}"
    else:
        text = info

    await context.edit(text)
