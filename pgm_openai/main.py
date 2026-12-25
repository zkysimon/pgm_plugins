import asyncio
import html
import importlib
import base64
import io
import json
import secrets
import struct
from typing import Any, Optional

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.services import sqlite as db
from pagermaid.utils import alias_command, logs, pip_install

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = db.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

# Dependencies
for module, package in {
    "httpx": "httpx",
    "markdown": "markdown",
    "bs4": "beautifulsoup4",
    "PIL": "Pillow",
}.items():
    try:
        importlib.import_module(module)
    except ModuleNotFoundError:
        pip_install(package)

import httpx
import re
import time
import markdown
from bs4 import BeautifulSoup
from PIL import Image
from telethon.extensions import html as tg_html
from telethon.tl.tlobject import TLObject, TLRequest
from telethon.tl.types import MessageEntityBlockquote, MessageEntityBold, MessageEntityItalic, MessageEntityPre


class Config:
    PREFIX = "custom.openai."

    API_KEY = f"{PREFIX}api_key"
    BASE_URL = f"{PREFIX}base_url"
    CHAT_MODEL = f"{PREFIX}chat_model"
    IMAGE_MODEL = f"{PREFIX}image_model"
    MAX_TOKENS = f"{PREFIX}max_tokens"
    PROMPTS = f"{PREFIX}prompts"
    CHAT_ACTIVE_PROMPT = f"{PREFIX}chat_active_prompt"
    CONTEXT_ENABLED = f"{PREFIX}context_enabled"
    CHAT_HISTORY = f"{PREFIX}chat_history"
    RICH_MSG = f"{PREFIX}rich_msg"
    MCP_SERVERS = f"{PREFIX}mcp_servers"

    DEFAULT_CHAT_MODEL = "gpt-4o-mini"
    DEFAULT_IMAGE_MODEL = "gpt-image-2"
    DEFAULT_MAX_TOKENS = 1024
    HARD_MAX_TOKENS = 1024
    MAX_IMAGE_BYTES = 20 * 1024 * 1024
    MAX_TOTAL_IMAGE_BYTES = 60 * 1024 * 1024
    MAX_TEXT_FILE_BYTES = 500 * 1024
    MAX_EDIT_TEXT = 3500
    MAX_RICH_MARKDOWN = 60000
    MAX_REPLY_CHAIN = 50

    MAX_TOOL_ITERATIONS = 1
    MAX_MCP_SERVERS = 8
    MCP_CACHE_TTL = 600


def _command_html(*parts: str) -> str:
    command = " ".join(filter(None, (f"-{alias_command('openai')}", *parts)))
    return f"<code>{html.escape(command)}</code>"


async def _send_usage(message: Message, command: str, usage: str, *, note: str = ""):
    text = f"用法：{_command_html(command, usage)}"
    if note:
        text += f"\n{html.escape(note)}"
    await message.edit(text, parse_mode="html")


async def _safe_edit(message: Message, text: str, parse_mode: str = "html", link_preview: bool = False):
    if _get_utf16_length(text) > Config.MAX_EDIT_TEXT:
        suffix = "\n\n<i>……内容已截断</i>"
        budget = max(0, Config.MAX_EDIT_TEXT - _get_utf16_length(suffix) - 8)
        if parse_mode == "html":
            plain_text = BeautifulSoup(text, "html.parser").get_text("\n")
            text = f"<pre><code>{html.escape(_truncate_utf16(plain_text, budget).rstrip())}</code></pre>{suffix}"
        else:
            text = _truncate_utf16(text, budget).rstrip() + suffix
    await message.edit(text, parse_mode=parse_mode, link_preview=link_preview)


def _chunk_text(text: str, max_len: int) -> list[str]:
    if max_len <= 0 or _get_utf16_length(text) <= max_len:
        return [text]

    chunks = []
    remaining = text
    while _get_utf16_length(remaining) > max_len:
        limit = _utf16_index(remaining, max_len)
        split_at = remaining.rfind("\n\n", 0, limit)
        if split_at < limit // 3:
            split_at = remaining.rfind("\n", 0, limit)
        if split_at < limit // 3:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


async def _show_error(message: Message, text: str):
    await _safe_edit(message, f"❌ {html.escape(str(text))}")


async def _show_error_html(message: Message, html_text: str):
    await _safe_edit(message, f"<b>错误:</b>\n{html_text}")


def _get_utf16_length(text: str) -> int:
    return len(text.encode('utf-16-le')) // 2


def _utf16_index(text: str, max_units: int) -> int:
    """返回不超过 max_units 个 UTF-16 单元的最大字符下标。"""
    if max_units <= 0:
        return 0
    units = 0
    for index, char in enumerate(text):
        cost = 2 if ord(char) > 0xFFFF else 1
        if units + cost > max_units:
            return index
        units += cost
    return len(text)


def _truncate_utf16(text: str, max_units: int) -> str:
    return text[: _utf16_index(text, max_units)]


def _normalize_block_spacing_in_html(html_output: str) -> str:
    html_output = re.sub(r'\n+(?=<(?:blockquote|pre)\b)', '\n', html_output)
    html_output = re.sub(r'(</(?:blockquote|pre)>)\n+', r'\1\n', html_output)
    return html_output


def _format_text_for_telegram(text: str) -> str:
    raw_html = markdown.markdown(text, extensions=['fenced_code'])
    soup = BeautifulSoup(raw_html, "html.parser")
    block_container_tags = {'ul', 'ol', 'blockquote'}

    def _should_skip_whitespace_text(node) -> bool:
        return getattr(node.parent, 'name', None) in block_container_tags and not str(node).strip()

    def _is_list_item_paragraph(node) -> bool:
        return getattr(node.parent, 'name', None) == 'li'

    def _convert(node) -> str:
        if node.name is None:
            if _should_skip_whitespace_text(node):
                return ""
            return html.escape(str(node))

        tag = node.name

        if tag == 'pre':
            code_node = node.find('code')
            code_text = html.escape(node.get_text())
            lang = ''
            if code_node:
                for cls in code_node.get('class', []):
                    if cls.startswith('language-'):
                        lang = cls[len('language-'):]
                        break
            inner_tag = f'<code class="{html.escape(lang)}">' if lang else '<code>'
            return f'<pre>{inner_tag}{code_text}</code></pre>'

        inner = "".join(_convert(child) for child in node.children)

        if tag in ('b', 'strong'):
            return f"<b>{inner}</b>"
        if tag in ('i', 'em'):
            return f"<i>{inner}</i>"
        if tag in ('s', 'del', 'strike'):
            return f"<s>{inner}</s>"
        if tag == 'u':
            return f"<u>{inner}</u>"
        if tag == 'code':
            return f"<code>{inner}</code>"
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            return f"<b>{inner}</b>\n"
        if tag == 'p':
            if _is_list_item_paragraph(node):
                return inner
            return f"{inner}\n"
        if tag == 'br':
            return "\n"
        if tag == 'hr':
            return "\n——\n"
        if tag == 'a':
            href = html.escape(node.get('href', ''))
            return f'<a href="{href}">{inner}</a>'
        if tag in ('ul', 'ol'):
            return f"{inner}"
        if tag == 'li':
            return f"• {inner.strip()}\n"
        if tag == 'blockquote':
            return f"<blockquote>{inner}</blockquote>"
        return inner

    result = "".join(_convert(child) for child in soup.children)
    result = re.sub(r'\n{3,}', '\n\n', result)
    return result.strip()


def _build_response_message(prompt_text: str, html_output: str, powered_by: str) -> tuple[str, list]:
    final_text, entities = "", []
    collapsible = True
    html_output = _normalize_block_spacing_in_html(html_output)
    response_text_formatted, response_entities = tg_html.parse(html_output)

    if prompt_text:
        prompt_header = "👤提示：\n"
        entities.append(MessageEntityBold(offset=0, length=_get_utf16_length(prompt_header.strip())))
        final_text += prompt_header
        entities.append(
            MessageEntityBlockquote(
                offset=_get_utf16_length(final_text),
                length=_get_utf16_length(prompt_text),
                collapsed=collapsible,
            )
        )
        final_text += prompt_text + "\n"

    response_header = "🤖回复：\n"
    entities.append(
        MessageEntityBold(
            offset=_get_utf16_length(final_text),
            length=_get_utf16_length(response_header.strip()),
        )
    )
    final_text += response_header
    response_start_offset = _get_utf16_length(final_text)

    final_response_entities = []
    block_types = (MessageEntityPre, MessageEntityBlockquote)
    block_entities = sorted(
        [e for e in response_entities if isinstance(e, block_types)],
        key=lambda e: e.offset,
    )

    final_response_entities.extend(e for e in response_entities if not isinstance(e, block_types))
    final_response_entities.extend(block_entities)
    response_text_len = _get_utf16_length(response_text_formatted)

    if not block_entities:
        if response_text_len > 0:
            final_response_entities.append(
                MessageEntityBlockquote(offset=0, length=response_text_len, collapsed=collapsible)
            )
    else:
        first_block_offset = block_entities[0].offset
        if first_block_offset > 0:
            final_response_entities.append(
                MessageEntityBlockquote(offset=0, length=first_block_offset, collapsed=collapsible)
            )

        for i in range(len(block_entities) - 1):
            start = block_entities[i].offset + block_entities[i].length
            end = block_entities[i + 1].offset
            if end > start:
                final_response_entities.append(
                    MessageEntityBlockquote(offset=start, length=end - start, collapsed=collapsible)
                )

        last_block = block_entities[-1]
        start = last_block.offset + last_block.length
        if start < response_text_len:
            final_response_entities.append(
                MessageEntityBlockquote(offset=start, length=response_text_len - start, collapsed=collapsible)
            )

    final_text += response_text_formatted + "\n"

    for entity in final_response_entities:
        entity.offset += response_start_offset
    entities.extend(final_response_entities)

    entities.append(
        MessageEntityItalic(
            offset=_get_utf16_length(final_text),
            length=_get_utf16_length(powered_by),
        )
    )
    final_text += powered_by
    return final_text, entities


def _is_rich_msg_enabled() -> bool:
    return bool(db.get(Config.RICH_MSG, False))


def _escape_rich_details_inner(text: str) -> str:
    if not text:
        return ""
    return (
        text.replace("</details>", "&lt;/details&gt;")
        .replace("</summary>", "&lt;/summary&gt;")
        .replace("<details", "&lt;details")
        .replace("<summary", "&lt;summary")
    )


def _plain_summary(text: str, max_len: int = 80) -> str:
    line = (text or "").strip()
    if not line:
        return "…"
    line = re.split(r"\n\s*\n", line, maxsplit=1)[0]
    line = line.split("\n", 1)[0].strip()
    line = re.sub(r"^#{1,6}\s*", "", line)
    line = re.sub(r"^>\s*", "", line)
    line = re.sub(r"^[-*+]\s+", "", line)
    line = re.sub(r"^\d+\.\s+", "", line)
    line = re.sub(r"`+", "", line)
    line = re.sub(r"\*+|_+", "", line)
    line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
    line = re.sub(r"<[^>]+>", "", line)
    line = re.sub(r"\s+", " ", line).strip() or "…"
    if len(line) > max_len:
        line = line[: max_len - 1].rstrip() + "…"
    return line


def _split_summary_and_body(text: str) -> tuple[str, str]:
    text = (text or "").strip()
    if not text:
        return "…", ""
    parts = re.split(r"\n\s*\n", text, maxsplit=1)
    if len(parts) > 1:
        return parts[0].strip(), parts[1].strip()
    if "\n" in text:
        first, rest = text.split("\n", 1)
        return first.strip(), rest.strip()
    return text, ""


def _build_rich_details_block(text: str) -> str:
    first, rest = _split_summary_and_body(text)
    summary = _plain_summary(first)
    body = _escape_rich_details_inner(rest if rest else first)
    return f"<details>\n<summary>{summary}</summary>\n\n{body}\n</details>"


def _build_rich_markdown(prompt_text: str, response_markdown: str, powered_by: str, sources_markdown: str = "") -> str:
    parts = []
    if prompt_text and prompt_text.strip():
        parts.append(_build_rich_details_block(prompt_text))
    parts.append(_build_rich_details_block(response_markdown or "…"))
    if sources_markdown and sources_markdown.strip():
        body = _escape_rich_details_inner(sources_markdown.strip())
        parts.append(f"<details>\n<summary>🔎 搜索来源</summary>\n\n{body}\n</details>")
    if powered_by:
        safe = _escape_rich_details_inner(powered_by.replace("\n", " ").strip())
        parts.append(f"<footer>{safe}</footer>")
    return "\n\n".join(parts)


class InputRichMessageMarkdown(TLObject):
    CONSTRUCTOR_ID = 0x004B572C
    SUBCLASS_OF_ID = 0xA4B8C2D1

    def __init__(
        self,
        markdown: str,
        rtl: Optional[bool] = None,
        noautolink: Optional[bool] = None,
        files: Optional[list] = None,
    ):
        self.markdown = markdown
        self.rtl = rtl
        self.noautolink = noautolink
        self.files = files

    def _bytes(self):
        flags = (
            (0 if not self.rtl else 1)
            | (0 if not self.noautolink else 2)
            | (0 if not self.files else 4)
        )
        payload = [
            struct.pack("<I", self.CONSTRUCTOR_ID),
            struct.pack("<I", flags),
            self.serialize_bytes(self.markdown),
        ]
        if self.files:
            payload.append(b"\x15\xc4\xb5\x1c")
            payload.append(struct.pack("<i", len(self.files)))
            payload.extend(x._bytes() for x in self.files)
        return b"".join(payload)


class EditMessageRichRequest(TLRequest):
    """messages.editMessage with rich_message (layer newer than Telethon 1.43)."""

    CONSTRUCTOR_ID = 0xB106E66C
    SUBCLASS_OF_ID = 0x8AF52AAC

    def __init__(
        self,
        peer,
        id: int,
        no_webpage: Optional[bool] = None,
        invert_media: Optional[bool] = None,
        message: Optional[str] = None,
        media=None,
        reply_markup=None,
        entities=None,
        schedule_date=None,
        schedule_repeat_period: Optional[int] = None,
        quick_reply_shortcut_id: Optional[int] = None,
        rich_message=None,
    ):
        self.peer = peer
        self.id = id
        self.no_webpage = no_webpage
        self.invert_media = invert_media
        self.message = message
        self.media = media
        self.reply_markup = reply_markup
        self.entities = entities
        self.schedule_date = schedule_date
        self.schedule_repeat_period = schedule_repeat_period
        self.quick_reply_shortcut_id = quick_reply_shortcut_id
        self.rich_message = rich_message

    async def resolve(self, client, utils):
        self.peer = utils.get_input_peer(await client.get_input_entity(self.peer))
        if self.media:
            self.media = utils.get_input_media(self.media)

    def _bytes(self):
        flags = (
            (0 if not self.no_webpage else 2)
            | (0 if self.reply_markup is None else 4)
            | (0 if self.entities is None else 8)
            | (0 if self.message is None else 2048)
            | (0 if self.media is None else 16384)
            | (0 if self.schedule_date is None else 32768)
            | (0 if not self.invert_media else 65536)
            | (0 if self.quick_reply_shortcut_id is None else 131072)
            | (0 if self.schedule_repeat_period is None else 262144)
            | (0 if self.rich_message is None else 8388608)
        )
        parts = [
            struct.pack("<I", self.CONSTRUCTOR_ID),
            struct.pack("<I", flags),
            self.peer._bytes(),
            struct.pack("<i", self.id),
        ]
        if self.message is not None:
            parts.append(self.serialize_bytes(self.message))
        if self.media is not None:
            parts.append(self.media._bytes())
        if self.reply_markup is not None:
            parts.append(self.reply_markup._bytes())
        if self.entities is not None:
            parts.append(b"\x15\xc4\xb5\x1c")
            parts.append(struct.pack("<i", len(self.entities)))
            parts.extend(x._bytes() for x in self.entities)
        if self.schedule_date is not None:
            parts.append(self.serialize_datetime(self.schedule_date))
        if self.schedule_repeat_period is not None:
            parts.append(struct.pack("<i", self.schedule_repeat_period))
        if self.quick_reply_shortcut_id is not None:
            parts.append(struct.pack("<i", self.quick_reply_shortcut_id))
        if self.rich_message is not None:
            parts.append(self.rich_message._bytes())
        return b"".join(parts)


class SendMessageRichRequest(TLRequest):
    """messages.sendMessage with rich_message (layer newer than Telethon 1.43)."""

    CONSTRUCTOR_ID = 0xFEF48F62
    SUBCLASS_OF_ID = 0x8AF52AAC

    def __init__(
        self,
        peer,
        message: str = "",
        no_webpage: Optional[bool] = None,
        silent: Optional[bool] = None,
        background: Optional[bool] = None,
        clear_draft: Optional[bool] = None,
        noforwards: Optional[bool] = None,
        update_stickersets_order: Optional[bool] = None,
        invert_media: Optional[bool] = None,
        allow_paid_floodskip: Optional[bool] = None,
        reply_to=None,
        random_id: Optional[int] = None,
        reply_markup=None,
        entities=None,
        schedule_date=None,
        schedule_repeat_period: Optional[int] = None,
        send_as=None,
        quick_reply_shortcut=None,
        effect: Optional[int] = None,
        allow_paid_stars: Optional[int] = None,
        suggested_post=None,
        rich_message=None,
    ):
        self.peer = peer
        self.message = message or ""
        self.no_webpage = no_webpage
        self.silent = silent
        self.background = background
        self.clear_draft = clear_draft
        self.noforwards = noforwards
        self.update_stickersets_order = update_stickersets_order
        self.invert_media = invert_media
        self.allow_paid_floodskip = allow_paid_floodskip
        self.reply_to = reply_to
        self.random_id = secrets.randbits(63) if random_id is None else random_id
        self.reply_markup = reply_markup
        self.entities = entities
        self.schedule_date = schedule_date
        self.schedule_repeat_period = schedule_repeat_period
        self.send_as = send_as
        self.quick_reply_shortcut = quick_reply_shortcut
        self.effect = effect
        self.allow_paid_stars = allow_paid_stars
        self.suggested_post = suggested_post
        self.rich_message = rich_message

    async def resolve(self, client, utils):
        self.peer = utils.get_input_peer(await client.get_input_entity(self.peer))
        if self.send_as:
            self.send_as = utils.get_input_peer(await client.get_input_entity(self.send_as))
        if self.reply_to and hasattr(self.reply_to, "resolve"):
            await self.reply_to.resolve(client, utils)

    def _bytes(self):
        flags = (
            (0 if self.reply_to is None else 1)
            | (0 if not self.no_webpage else 2)
            | (0 if self.reply_markup is None else 4)
            | (0 if self.entities is None else 8)
            | (0 if not self.silent else 32)
            | (0 if not self.background else 64)
            | (0 if not self.clear_draft else 128)
            | (0 if self.schedule_date is None else 1024)
            | (0 if self.send_as is None else 8192)
            | (0 if not self.noforwards else 16384)
            | (0 if not self.update_stickersets_order else 32768)
            | (0 if not self.invert_media else 65536)
            | (0 if self.quick_reply_shortcut is None else 131072)
            | (0 if self.effect is None else 262144)
            | (0 if not self.allow_paid_floodskip else 524288)
            | (0 if self.allow_paid_stars is None else 2097152)
            | (0 if self.suggested_post is None else 4194304)
            | (0 if self.rich_message is None else 8388608)
            | (0 if self.schedule_repeat_period is None else 16777216)
        )
        parts = [
            struct.pack("<I", self.CONSTRUCTOR_ID),
            struct.pack("<I", flags),
            self.peer._bytes(),
        ]
        if self.reply_to is not None:
            parts.append(self.reply_to._bytes())
        parts.append(self.serialize_bytes(self.message))
        parts.append(struct.pack("<q", self.random_id))
        if self.reply_markup is not None:
            parts.append(self.reply_markup._bytes())
        if self.entities is not None:
            parts.append(b"\x15\xc4\xb5\x1c")
            parts.append(struct.pack("<i", len(self.entities)))
            parts.extend(x._bytes() for x in self.entities)
        if self.schedule_date is not None:
            parts.append(self.serialize_datetime(self.schedule_date))
        if self.schedule_repeat_period is not None:
            parts.append(struct.pack("<i", self.schedule_repeat_period))
        if self.send_as is not None:
            parts.append(self.send_as._bytes())
        if self.quick_reply_shortcut is not None:
            parts.append(self.quick_reply_shortcut._bytes())
        if self.effect is not None:
            parts.append(struct.pack("<q", self.effect))
        if self.allow_paid_stars is not None:
            parts.append(struct.pack("<q", self.allow_paid_stars))
        if self.suggested_post is not None:
            parts.append(self.suggested_post._bytes())
        if self.rich_message is not None:
            parts.append(self.rich_message._bytes())
        return b"".join(parts)


async def _edit_rich_markdown(message: Message, markdown_text: str):
    peer = message.input_chat
    if peer is None:
        peer = await message.get_input_chat()
    rich = InputRichMessageMarkdown(markdown=markdown_text, noautolink=True)
    await message.client(
        EditMessageRichRequest(
            peer=peer,
            id=message.id,
            no_webpage=True,
            rich_message=rich,
        )
    )


async def _reply_rich_markdown(message: Message, markdown_text: str):
    from telethon.tl.types import InputReplyToMessage

    peer = message.input_chat
    if peer is None:
        peer = await message.get_input_chat()
    rich = InputRichMessageMarkdown(markdown=markdown_text, noautolink=True)
    reply_kwargs = {"reply_to_msg_id": message.id}
    topic_id = _topic_id(message)
    if topic_id:
        reply_kwargs["top_msg_id"] = topic_id
    await message.client(
        SendMessageRichRequest(
            peer=peer,
            message="",
            no_webpage=True,
            reply_to=InputReplyToMessage(**reply_kwargs),
            rich_message=rich,
        )
    )


async def _send_response_entities(message: Message, prompt_text: str, html_output: str, powered_by: str):
    final_text, entities = _build_response_message(prompt_text, html_output, powered_by)
    if _get_utf16_length(final_text) <= Config.MAX_EDIT_TEXT:
        await message.edit(final_text, formatting_entities=entities, link_preview=False)
        return

    raw_parts = _chunk_text(
        html.unescape(BeautifulSoup(html_output, "html.parser").get_text("\n")),
        max(800, Config.MAX_EDIT_TEXT - 800),
    )
    first_html = _format_text_for_telegram(raw_parts[0]) if raw_parts else html_output
    first_text, first_entities = _build_response_message(prompt_text, first_html, powered_by)
    await message.edit(first_text, formatting_entities=first_entities, link_preview=False)

    for index, chunk in enumerate(raw_parts[1:], start=2):
        suffix = f"（续 {index - 1}/{len(raw_parts) - 1}）"
        await message.reply(
            _format_text_for_telegram(f"{suffix}\n\n{chunk}"),
            parse_mode="html",
            link_preview=False,
        )


async def _send_response_rich(message: Message, prompt_text: str, response_markdown: str, powered_by: str, sources_markdown: str = ""):
    markdown_text = _build_rich_markdown(prompt_text, response_markdown, powered_by, sources_markdown)
    if _get_utf16_length(markdown_text) <= Config.MAX_RICH_MARKDOWN:
        await _edit_rich_markdown(message, markdown_text)
        return

    parts = _chunk_text(response_markdown, max(2000, Config.MAX_RICH_MARKDOWN // 2))
    first = _build_rich_markdown(prompt_text, parts[0] if parts else response_markdown, powered_by)
    await _edit_rich_markdown(message, first)
    for index, chunk in enumerate(parts[1:], start=2):
        suffix = f"（续 {index - 1}/{len(parts) - 1}）"
        is_last = index == len(parts)
        await _reply_rich_markdown(
            message,
            _build_rich_markdown("", f"{suffix}\n\n{chunk}", powered_by, sources_markdown if is_last else ""),
        )


async def _send_response(
    message: Message,
    prompt_text: str,
    html_output: str,
    powered_by: str,
    response_markdown: str | None = None,
    sources_markdown: str = "",
):
    if _is_rich_msg_enabled():
        md = response_markdown
        if md is None:
            md = BeautifulSoup(html_output, "html.parser").get_text("\n") if html_output else ""
        try:
            await _send_response_rich(message, prompt_text, md, powered_by, sources_markdown)
            return
        except Exception as e:
            try:
                logs.error(f"openai rich_msg failed, fallback entities: {e}")
            except Exception:
                pass
    await _send_response_entities(message, prompt_text, html_output, powered_by)


def _censor_url(url: str | None) -> str:
    if not url:
        return "默认"
    try:
        import re
        return re.sub(r'(?<=//)[^/]+', '***', url)
    except Exception:
        return "已设置"


def _get_api_key() -> str | None:
    api_key = db.get(Config.API_KEY)
    return api_key.strip() if isinstance(api_key, str) and api_key.strip() else None


def _get_base_url() -> str:
    base_url = db.get(Config.BASE_URL)
    if isinstance(base_url, str) and base_url.strip():
        return base_url.strip().rstrip("/")
    return "https://api.openai.com/v1"


def _topic_id(message: Message) -> int | None:
    """返回消息所在话题 ID；普通群或 General 话题返回 None。"""
    reply = getattr(message, "reply_to", None)
    if reply is not None and getattr(reply, "forum_topic", False):
        topic_id = getattr(reply, "reply_to_top_id", None) or getattr(
            reply, "reply_to_msg_id", None
        )
        return topic_id if topic_id and topic_id != 1 else None
    return None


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


def _history_key(chat_id: int, topic_id: int | None = None) -> str:
    # 非话题群和 General 继续沿用旧 key，老上下文不受影响
    scope = f"{chat_id}.{topic_id}" if topic_id else str(chat_id)
    return f"{Config.CHAT_HISTORY}.{scope}"


def _load_history(chat_id: int, topic_id: int | None = None) -> list[dict]:
    """读取当前聊天/话题的上下文，历史数据只保留消息对象。"""
    history = db.get(_history_key(chat_id, topic_id), [])
    if not isinstance(history, list):
        return []
    return [item for item in history if isinstance(item, dict)]


def _save_history(chat_id: int, history: list[dict], topic_id: int | None = None) -> None:
    db[_history_key(chat_id, topic_id)] = history[-40:]


def _clear_history(chat_id: int, topic_id: int | None = None) -> None:
    _save_history(chat_id, [], topic_id)
    # 旧版把所有聊天存在一个 list 里，升级后不再使用，顺手清掉。
    if isinstance(db.get(Config.CHAT_HISTORY), list):
        del db[Config.CHAT_HISTORY]


def _get_mcp_servers() -> dict[str, dict]:
    servers = db.get(Config.MCP_SERVERS, {})
    if not isinstance(servers, dict):
        return {}
    cleaned = {}
    for name, item in servers.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if isinstance(item, str):
            item = {"url": item, "enabled": True}
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        cleaned[name] = {"url": url.strip(), "enabled": bool(item.get("enabled", True))}
    return cleaned


def _save_mcp_servers(servers: dict[str, dict]):
    db[Config.MCP_SERVERS] = servers


def _sanitize_mcp_name(name: str) -> str:
    name = re.sub(r"[^0-9A-Za-z_-]+", "_", (name or "").strip())
    return name.strip("_") or "mcp"


def _is_mcp_enabled() -> bool:
    return any(item.get("enabled") for item in _get_mcp_servers().values())


def _build_headers() -> dict[str, str] | None:
    api_key = _get_api_key()
    if not api_key:
        return None
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


MCP_SEARCH_GUIDANCE = (
    "你正处于即时聊天环境，回复必须快，用户等待时间越短越好。"
    "调用外部工具（联网搜索、X/Twitter 搜索等）会显著增加延迟，因此：默认直接凭已有知识回答；"
    "仅当问题依赖实时信息、最新事件、舆情或你确实不确定时才调用相关工具，"
    f"且整个回答中最多调用 {Config.MAX_TOOL_ITERATIONS} 次。"
    "调用后立即给出简洁结论，不要反复检索，不要长篇思考，控制篇幅。"
)


def _format_sources(results: list[dict]) -> str:
    lines = []
    seen = set()
    for item in results:
        url = (item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        title = re.sub(r"[\[\]()]", "", (item.get("title") or url).strip()).strip() or url
        lines.append(f"- [{title}]({url})")
    return "\n".join(lines)


def _extract_source_items(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []

    items: list[dict] = []
    seen = set()

    def _walk(node):
        if isinstance(node, dict):
            url = node.get("url")
            if isinstance(url, str) and url.startswith("http") and url not in seen:
                seen.add(url)
                title = node.get("title") or node.get("text") or node.get("author") or url
                items.append({"url": url, "title": str(title)[:80]})
            for value in node.values():
                _walk(value)
        elif isinstance(node, list):
            for value in node:
                _walk(value)

    _walk(data)
    return items


_MCP_TOOLS_CACHE: dict[str, tuple[float, list[dict]]] = {}
_MCP_INITIALIZED: set[str] = set()


def _parse_mcp_payload(text: str) -> dict | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass

    # 兼容 text/event-stream 响应：逐条解析 data: 行
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        chunk = line[len("data:"):].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            data = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    return None


async def _mcp_rpc(url: str, method: str, params: dict, request_id: int = 1, notify: bool = False) -> dict | None:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
    if not notify:
        payload["id"] = request_id
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    }
    try:
        async with httpx.AsyncClient(timeout=90, follow_redirects=True) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            data = _parse_mcp_payload(response.text)
    except Exception:
        return None

    if not isinstance(data, dict):
        return None
    if "error" in data and data["error"]:
        return None
    return data.get("result")


async def _mcp_initialize(url: str):
    if url in _MCP_INITIALIZED:
        return
    await _mcp_rpc(
        url,
        "initialize",
        {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pagermaid-openai", "version": "1.0.0"},
        },
    )
    await _mcp_rpc(url, "notifications/initialized", {}, notify=True)
    _MCP_INITIALIZED.add(url)


_MCP_TOOL_ROUTES: dict[str, tuple[str, str, str]] = {}


async def _fetch_mcp_tools(url: str) -> list[dict]:
    await _mcp_initialize(url)
    result = await _mcp_rpc(url, "tools/list", {})
    tools = result.get("tools") if isinstance(result, dict) else None
    if not isinstance(tools, list):
        return []

    normalized = []
    for tool in tools:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
        normalized.append(
            {
                "type": "function",
                "function": {
                    "name": str(tool["name"]),
                    "description": str(tool.get("description") or "")[:1024],
                    "parameters": schema,
                },
            }
        )
    return normalized


async def _get_mcp_tools(force: bool = False) -> list[dict]:
    servers = {name: info for name, info in _get_mcp_servers().items() if info.get("enabled")}
    if not servers:
        _MCP_TOOL_ROUTES.clear()
        return []

    now = time.monotonic()
    all_tools: list[dict] = []
    routes: dict[str, tuple[str, str, str]] = {}

    for server_name, info in servers.items():
        url = info["url"]
        cached = _MCP_TOOLS_CACHE.get(url)
        if cached and not force and now - cached[0] < Config.MCP_CACHE_TTL:
            server_tools = cached[1]
        else:
            server_tools = await _fetch_mcp_tools(url)
            _MCP_TOOLS_CACHE[url] = (now, server_tools)

        for tool in server_tools:
            original = tool["function"]["name"]
            exposed = f"{_sanitize_mcp_name(server_name)}__{original}"[:64]
            if exposed in routes:
                continue
            routes[exposed] = (server_name, original, url)
            spec = json.loads(json.dumps(tool))
            spec["function"]["name"] = exposed
            all_tools.append(spec)

    _MCP_TOOL_ROUTES.clear()
    _MCP_TOOL_ROUTES.update(routes)
    return all_tools


def _extract_mcp_text(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    content = result.get("content")
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                parts.append(str(item["text"]))
        if parts:
            return "\n".join(parts)
    if isinstance(content, str):
        return content
    return json.dumps(result, ensure_ascii=False)


async def _call_mcp_tool(name: str, arguments: Any) -> str:
    route = _MCP_TOOL_ROUTES.get(name)
    if not route:
        return json.dumps({"error": f"未知工具: {name}"}, ensure_ascii=False)
    _, tool_name, url = route

    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}

    await _mcp_initialize(url)
    result = await _mcp_rpc(url, "tools/call", {"name": tool_name, "arguments": arguments})
    if result is None:
        return json.dumps({"error": f"MCP 工具 {tool_name} 调用失败。"}, ensure_ascii=False)
    text = _extract_mcp_text(result)
    if isinstance(result, dict) and result.get("isError"):
        return json.dumps({"error": text or "MCP 工具返回错误。"}, ensure_ascii=False)
    return text


async def _require_api_key(message: Message) -> dict[str, str] | None:
    headers = _build_headers()
    if headers:
        return headers
    await message.edit(
        f"<b>未设置 OpenAI API 密钥。</b> 请使用 <code>-{html.escape(alias_command('openai'))} set_api_key [your_api_key]</code> 进行设置。",
        parse_mode="html",
    )
    return None


def _detect_image_mime(data: bytes) -> str | None:
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data.startswith(b'GIF87a') or data.startswith(b'GIF89a'):
        return 'image/gif'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


def _normalize_image_bytes(data: bytes) -> tuple[bytes, str] | None:
    """把 WebP 等兼容性较差的图片（如静态贴纸）转成 PNG。"""
    try:
        with Image.open(io.BytesIO(data)) as img:
            if getattr(img, "is_animated", False):
                img.seek(0)
            converted = img.convert("RGBA")
        buffer = io.BytesIO()
        converted.save(buffer, format="PNG")
        return buffer.getvalue(), "image/png"
    except Exception:
        return None


async def _download_message_image(target_message: Message) -> tuple[bytes, str] | None:
    try:
        if not target_message or not target_message.media or target_message.web_preview:
            return None

        file_obj = getattr(target_message, "file", None)
        mime_type = getattr(file_obj, "mime_type", None)
        is_sticker = bool(getattr(target_message, "sticker", None))

        if not is_sticker and mime_type and not mime_type.startswith("image/"):
            return None

        if getattr(file_obj, "size", 0) and file_obj.size > Config.MAX_IMAGE_BYTES:
            raise ValueError("图片过大，超过 20MB 限制。")

        media_bytes = await target_message.download_media(bytes)
        if not media_bytes or not isinstance(media_bytes, bytes):
            return None
        if len(media_bytes) > Config.MAX_IMAGE_BYTES:
            raise ValueError("图片过大，超过 20MB 限制。")

        mime_type = mime_type or _detect_image_mime(media_bytes)
        if is_sticker or mime_type in {"image/webp", "image/gif"}:
            normalized = _normalize_image_bytes(media_bytes)
            if normalized:
                return normalized
        if not mime_type or not mime_type.startswith("image/"):
            return None
        return media_bytes, mime_type
    except ValueError:
        raise
    except Exception:
        return None


async def _extract_image_part(target_message: Message):
    try:
        downloaded = await _download_message_image(target_message)
        if not downloaded:
            return None
        media_bytes, mime_type = downloaded
        b64 = base64.b64encode(media_bytes).decode("utf-8")
        data_url = f"data:{mime_type};base64,{b64}"
        return {
            "type": "image_url",
            "image_url": {"url": data_url},
        }
    except ValueError:
        raise
    except Exception:
        return None


TEXT_MIME_TYPES = {
    "text/plain",
    "text/markdown",
    "text/x-markdown",
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-javascript",
    "text/html",
    "text/css",
    "text/javascript",
    "text/xml",
}

TEXT_FILE_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".json", ".xml", ".yaml", ".yml",
    ".csv", ".log", ".ini", ".conf", ".config", ".env",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp",
    ".h", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift",
    ".kt", ".kts", ".scala", ".sh", ".bash", ".zsh", ".fish",
    ".sql", ".html", ".htm", ".css", ".scss", ".less",
    ".vue", ".svelte", ".pl", ".pm", ".lua", ".r", ".m", ".mm",
    ".bat", ".cmd", ".ps1", ".dockerfile", ".gitignore",
}


def _is_text_file(file_name: str | None, mime_type: str | None) -> bool:
    if mime_type:
        if mime_type.startswith("text/"):
            return True
        if mime_type in TEXT_MIME_TYPES:
            return True
    if file_name:
        lower = file_name.lower()
        if any(lower.endswith(ext) for ext in TEXT_FILE_EXTENSIONS):
            return True
        base_name = lower.lstrip(".")
        if "." not in base_name and base_name in {"dockerfile", "makefile", "rakefile", "gemfile"}:
            return True
    return False


def _decode_text_bytes(data: bytes) -> str | None:
    for encoding in ("utf-8", "utf-8-sig", "gb18030", "gbk", "gb2312", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


async def _extract_text_file_content(target_message: Message) -> tuple[str | None, str | None]:
    """从消息的文件中提取文本内容，返回 (文件说明, 文本内容)。"""
    try:
        if not target_message or not target_message.media or target_message.web_preview:
            return None, None

        file_obj = getattr(target_message, "file", None)
        file_name = getattr(file_obj, "name", None) or "文件"
        mime_type = getattr(file_obj, "mime_type", None)

        if not _is_text_file(file_name, mime_type):
            return None, None

        if getattr(file_obj, "size", 0) and file_obj.size > Config.MAX_TEXT_FILE_BYTES:
            return None, None

        media_bytes = await target_message.download_media(bytes)
        if not media_bytes:
            return None, None
        if len(media_bytes) > Config.MAX_TEXT_FILE_BYTES:
            return None, None

        text = _decode_text_bytes(media_bytes)
        if not text:
            return None, None
        return file_name, text
    except Exception:
        return None, None


def _parse_chat_args(args: str) -> str:
    return args.strip() if args else ""


async def _collect_reply_chain(message: Message) -> list[Message]:
    replies = []
    seen = set()

    if not _is_real_reply(message):
        return replies

    try:
        current = await message.get_reply_message()
    except Exception:
        current = None

    while current and len(replies) < Config.MAX_REPLY_CHAIN:
        key = (getattr(current, "chat_id", None), getattr(current, "id", None))
        if key in seen:
            break
        seen.add(key)
        replies.append(current)

        try:
            current = await current.get_reply_message()
        except Exception:
            break

    return replies


async def _get_reply_text(reply: Message | None) -> str:
    if reply and reply.text and not reply.sticker:
        return reply.text.strip()
    return ""


async def _resolve_prompt_text(message: Message, args: str, has_image: bool = False, image_default_prompt: str = "请描述这张图片。", reply_chain: list[Message] | None = None) -> str:
    prompt_text = _parse_chat_args(args)
    if prompt_text:
        return prompt_text

    if reply_chain is None:
        reply_chain = await _collect_reply_chain(message)

    for reply in reply_chain:
        reply_text = await _get_reply_text(reply)
        if reply_text:
            return reply_text
    if has_image:
        return image_default_prompt
    return ""


async def _get_prompt_text(message: Message, args: str, image_default_prompt: str = "请描述这张图片。") -> str:
    reply_chain = await _collect_reply_chain(message)
    has_image = bool(
        (message.media and not message.web_preview) or any(reply.media and not reply.web_preview for reply in reply_chain)
    )
    return await _resolve_prompt_text(message, args, has_image=has_image, image_default_prompt=image_default_prompt, reply_chain=reply_chain)


async def _collect_album_messages(target_message: Message) -> list[Message]:
    if not target_message:
        return []

    grouped_id = getattr(target_message, "grouped_id", None)
    if not grouped_id:
        return [target_message]

    collected = []
    try:
        min_id = max(0, target_message.id - 20)
        max_id = target_message.id + 20
        async for msg in target_message.client.iter_messages(
            target_message.chat_id,
            min_id=min_id,
            max_id=max_id,
            reverse=True,
        ):
            if getattr(msg, "grouped_id", None) == grouped_id:
                collected.append(msg)
    except Exception:
        collected = []

    if not collected:
        return [target_message]

    collected.sort(key=lambda x: getattr(x, "id", 0))
    return collected


async def _extract_message_image_parts(target_message: Message | None) -> list[dict]:
    if not target_message or not target_message.media or target_message.web_preview:
        return []

    messages = await _collect_album_messages(target_message)
    image_parts = []
    for msg in messages:
        if not msg or not msg.media or msg.web_preview:
            continue
        image_part = await _extract_image_part(msg)
        if image_part:
            image_parts.append(image_part)
    return image_parts


async def _extract_message_text_files(target_message: Message | None) -> list[tuple[str, str]]:
    """从消息中提取所有文本文件，返回 [(文件名, 内容), ...]。"""
    if not target_message or not target_message.media or target_message.web_preview:
        return []

    try:
        messages = await _collect_album_messages(target_message)
    except Exception:
        messages = [target_message]

    results = []
    seen_names = set()
    for msg in messages:
        if not msg or not msg.media or msg.web_preview:
            continue
        file_name, text = await _extract_text_file_content(msg)
        if not file_name or not text:
            continue
        unique_name = file_name
        counter = 1
        while unique_name in seen_names:
            counter += 1
            base, dot, ext = file_name.rpartition(".")
            unique_name = f"{base}_{counter}{dot}{ext}" if dot else f"{file_name}_{counter}"
        seen_names.add(unique_name)
        results.append((unique_name, text))
    return results


def _estimate_image_parts_size(image_parts: list[dict]) -> int:
    total_bytes = 0
    for part in image_parts:
        image_url = ((part or {}).get("image_url") or {}).get("url", "")
        if ";base64," in image_url:
            b64_data = image_url.split(";base64,", 1)[1]
            total_bytes += len(b64_data) * 3 // 4
    return total_bytes


def _build_user_content(text: str, image_parts: list[dict]) -> str | list[dict]:
    if not image_parts:
        return text
    return [
        {"type": "text", "text": text},
        *image_parts,
    ]


def _format_text_attachments(text_attachments: list[tuple[str, str]]) -> str:
    if not text_attachments:
        return ""
    parts = []
    for file_name, content in text_attachments:
        parts.append(f"📄 附件文件：{file_name}\n```\n{content}\n```")
    return "\n\n".join(parts)


async def _extract_unique_message_image_parts(target_message: Message | None, seen_media_groups: set) -> list[dict]:
    if not target_message or not target_message.media or target_message.web_preview:
        return []

    grouped_id = getattr(target_message, "grouped_id", None)
    if grouped_id and grouped_id in seen_media_groups:
        return []
    if grouped_id:
        seen_media_groups.add(grouped_id)
    return await _extract_message_image_parts(target_message)


async def _build_user_messages(message: Message, args: str, image_default_prompt: str = "请描述这张图片。"):
    reply_chain = await _collect_reply_chain(message)
    prompt_text = _parse_chat_args(args)
    seen_media_groups = set()
    messages = []
    total_image_bytes = 0

    current_image_parts = await _extract_unique_message_image_parts(message, seen_media_groups)
    current_text_files = await _extract_message_text_files(message)
    total_image_bytes += _estimate_image_parts_size(current_image_parts)

    reply_items = []
    for reply in reversed(reply_chain):
        reply_text = await _get_reply_text(reply)
        reply_image_parts = await _extract_unique_message_image_parts(reply, seen_media_groups)
        reply_text_files = await _extract_message_text_files(reply)
        total_image_bytes += _estimate_image_parts_size(reply_image_parts)
        if reply_text or reply_image_parts or reply_text_files:
            reply_items.append((reply_text, reply_image_parts, reply_text_files))

    if total_image_bytes > Config.MAX_TOTAL_IMAGE_BYTES:
        raise ValueError("图片总体积过大，请减少图片数量或压缩后再试。")

    if prompt_text:
        for reply_text, reply_image_parts, reply_text_files in reply_items:
            text = reply_text or ("参考图片。" if reply_image_parts else "")
            text = _build_message_text(text, reply_text_files)
            if not text and not reply_image_parts:
                continue
            messages.append({"role": "user", "content": _build_user_content(text, reply_image_parts)})
        focus_text = _build_message_text(prompt_text, current_text_files)
        messages.append({"role": "user", "content": _build_user_content(focus_text, current_image_parts)})
        return messages

    if reply_items:
        for reply_text, reply_image_parts, reply_text_files in reply_items[:-1]:
            text = reply_text or ("参考图片。" if reply_image_parts else "")
            text = _build_message_text(text, reply_text_files)
            if not text and not reply_image_parts:
                continue
            messages.append({"role": "user", "content": _build_user_content(text, reply_image_parts)})

        focus_text, focus_image_parts, focus_text_files = reply_items[-1]
        focus_image_parts = [*focus_image_parts, *current_image_parts]
        focus_text_files = [*focus_text_files, *current_text_files]
        focus_text = _build_message_text(focus_text or (image_default_prompt if focus_image_parts else ""), focus_text_files)
        if focus_text or focus_image_parts:
            messages.append({"role": "user", "content": _build_user_content(focus_text, focus_image_parts)})
        return messages or None

    focus_text = _build_message_text(image_default_prompt if current_image_parts else "", current_text_files)
    if not focus_text and not current_image_parts:
        return None
    return [{"role": "user", "content": _build_user_content(focus_text, current_image_parts)}]


def _build_message_text(text: str, text_files: list[tuple[str, str]]) -> str:
    if not text_files:
        return text
    attachment_text = _format_text_attachments(text_files)
    if not text:
        return attachment_text
    return f"{text}\n\n{attachment_text}"


def _extract_response_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") in {"text", "output_text"} and part.get("text"):
                    chunks.append(str(part.get("text")))
            else:
                text = getattr(part, "text", None)
                part_type = getattr(part, "type", None)
                if text and part_type in {None, "text", "output_text"}:
                    chunks.append(str(text))
        return "\n".join(x for x in chunks if x)
    text = getattr(content, "text", None)
    return str(text) if text else str(content)


def _message_text_only(user_message: dict) -> dict | None:
    content = (user_message or {}).get("content")
    if isinstance(content, str):
        text = content.strip()
    else:
        text = _extract_response_text(content).strip()
    if not text:
        return None
    return {"role": user_message.get("role", "user"), "content": text}


def _extract_response_image_payload(content: Any) -> str:
    parts: list[str] = []

    def _walk(node: Any):
        if node is None:
            return

        if isinstance(node, dict):
            image_url = node.get("image_url")
            if isinstance(image_url, dict):
                url = image_url.get("url")
                if isinstance(url, str) and url.strip():
                    parts.append(url.strip())

            url = node.get("url")
            if isinstance(url, str) and url.strip():
                url = url.strip()
                if url.startswith(("http://", "https://", "data:image/")):
                    parts.append(url)

            b64_data = node.get("b64_json") or node.get("base64") or node.get("data")
            mime_type = node.get("mime_type") or node.get("mime") or "image/png"
            if isinstance(b64_data, str) and b64_data.strip():
                compact = re.sub(r'\s+', '', b64_data)
                if compact and re.fullmatch(r'[A-Za-z0-9+/=]+', compact):
                    parts.append(f"data:{mime_type};base64,{compact}")

            for value in node.values():
                if value is image_url or value is url or value is b64_data:
                    continue
                _walk(value)
            return

        if isinstance(node, list):
            for item in node:
                _walk(item)
            return

        for attr in ("image_url", "url", "b64_json", "base64", "data"):
            value = getattr(node, attr, None)
            if isinstance(value, str) and value.strip():
                value = value.strip()
                if attr == "url" and value.startswith(("http://", "https://", "data:image/")):
                    parts.append(value)
                elif attr == "image_url":
                    _walk(value)
                else:
                    compact = re.sub(r'\s+', '', value)
                    if not re.fullmatch(r'[A-Za-z0-9+/=]+', compact):
                        continue
                    mime_type = getattr(node, "mime_type", None) or getattr(node, "mime", None) or "image/png"
                    parts.append(f"data:{mime_type};base64,{compact}")

        if hasattr(node, "__dict__"):
            _walk(vars(node))

    _walk(content)

    unique_parts = []
    seen = set()
    for part in parts:
        if part not in seen:
            seen.add(part)
            unique_parts.append(part)
    return "\n".join(unique_parts)


def _extract_image_urls(text: str) -> list[str]:
    urls = []
    if not text:
        return urls

    markdown_matches = re.findall(r'!\[[^\]]*\]\((https?://[^)\s]+)\)', text, flags=re.IGNORECASE)
    urls.extend(markdown_matches)

    plain_matches = re.findall(r'https?://[^\s<>"]+', text, flags=re.IGNORECASE)
    for url in plain_matches:
        lower = url.lower().rstrip(').,]')
        if any(ext in lower for ext in ['.png', '.jpg', '.jpeg', '.webp', '.gif']):
            urls.append(url.rstrip(').,]'))

    unique_urls = []
    seen = set()
    for url in urls:
        if url not in seen:
            seen.add(url)
            unique_urls.append(url)
    return unique_urls


def _extract_base64_image(text: str) -> tuple[bytes | None, str | None]:
    if not text:
        return None, None

    # data URL
    match = re.search(r'data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)', text, flags=re.IGNORECASE)
    if match:
        mime_type = match.group(1).lower()
        b64_data = re.sub(r'\s+', '', match.group(2))
        try:
            return base64.b64decode(b64_data, validate=False), mime_type
        except Exception:
            return None, None

    # bare base64 image body
    compact = re.sub(r'\s+', '', text)
    if len(compact) < 256:
        return None, None
    if not re.fullmatch(r'[A-Za-z0-9+/=]+', compact):
        return None, None
    try:
        data = base64.b64decode(compact, validate=False)
    except Exception:
        return None, None

    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return data, 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return data, 'image/jpeg'
    if data.startswith(b'GIF87a') or data.startswith(b'GIF89a'):
        return data, 'image/gif'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return data, 'image/webp'
    return None, None


async def _download_image_bytes(url: str) -> tuple[bytes | None, str | None]:
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=60) as client:
            response = await client.get(url)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "application/octet-stream")
            data = response.content
            if len(data) > Config.MAX_IMAGE_BYTES:
                raise ValueError("返回图片过大，超过 20MB 限制。")
            return data, content_type
    except Exception:
        return None, None


def _image_suffix(content_type: str | None) -> str:
    if not content_type:
        return ".png"
    lowered = content_type.lower()
    if "jpeg" in lowered or "jpg" in lowered:
        return ".jpg"
    if "webp" in lowered:
        return ".webp"
    if "gif" in lowered:
        return ".gif"
    return ".png"


async def _collect_reference_image_files(message: Message) -> list[tuple[bytes, str]]:
    reply_chain = await _collect_reply_chain(message)
    seen_media_groups: set = set()
    files: list[tuple[bytes, str]] = []
    total_bytes = 0

    async def _from_msg(msg: Message | None):
        nonlocal total_bytes
        if not msg or not msg.media or msg.web_preview:
            return
        grouped_id = getattr(msg, "grouped_id", None)
        if grouped_id and grouped_id in seen_media_groups:
            return
        if grouped_id:
            seen_media_groups.add(grouped_id)
        for item in await _collect_album_messages(msg):
            downloaded = await _download_message_image(item)
            if not downloaded:
                continue
            data, mime = downloaded
            total_bytes += len(data)
            if total_bytes > Config.MAX_TOTAL_IMAGE_BYTES:
                raise ValueError("图片总体积过大，请减少图片数量或压缩后再试。")
            files.append((data, mime))

    await _from_msg(message)
    for reply in reply_chain:
        await _from_msg(reply)
    return files


def _parse_images_api_result(data: Any) -> tuple[bytes | None, str | None, str | None]:
    items = data.get("data") if isinstance(data, dict) else None
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            b64_data = item.get("b64_json")
            if isinstance(b64_data, str) and b64_data.strip():
                try:
                    image_bytes = base64.b64decode(re.sub(r"\s+", "", b64_data), validate=False)
                except Exception:
                    image_bytes = b""
                if image_bytes:
                    url = item.get("url")
                    return (
                        image_bytes,
                        _detect_image_mime(image_bytes) or "image/png",
                        url.strip() if isinstance(url, str) and url.strip() else None,
                    )
            url = item.get("url")
            if isinstance(url, str) and url.strip():
                return None, None, url.strip()

    payload = _extract_response_image_payload(data)
    image_bytes, content_type = _extract_base64_image(payload)
    if image_bytes:
        return image_bytes, content_type, None
    image_urls = _extract_image_urls(payload)
    if image_urls:
        return None, None, image_urls[0]
    return None, None, None


async def _post_with_retry(client: httpx.AsyncClient, url: str, *, attempts: int = 3, **kwargs) -> httpx.Response:
    last_error: str | None = None
    for attempt in range(attempts):
        try:
            response = await client.post(url, **kwargs)
        except Exception as e:
            last_error = f"请求失败: {e}"
        else:
            if response.status_code < 500:
                return response
            last_error = f"HTTP {response.status_code}: {response.text[:300]}"
        if attempt < attempts - 1:
            await asyncio.sleep(2 * (attempt + 1))
    raise RuntimeError(last_error or "请求图像接口失败。")


async def _image_api_complete(
    prompt: str,
    reference_images: list[tuple[bytes, str]],
    image_model: str,
    error_out: list[str] | None = None,
) -> tuple[bytes | None, str | None, str | None]:
    def _fail(reason: str) -> tuple[None, None, None]:
        if error_out is not None:
            error_out.append(reason)
        return None, None, None

    headers = _build_headers()
    if not headers:
        return _fail("未设置 API 密钥。")

    base_url = _get_base_url()
    try:
        async with httpx.AsyncClient(timeout=600) as client:
            if reference_images:
                auth_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                form = {"model": image_model, "prompt": prompt}
                if len(reference_images) == 1:
                    img_bytes, mime = reference_images[0]
                    files: Any = {"image": (f"image{_image_suffix(mime)}", img_bytes, mime)}
                else:
                    files = [
                        ("image[]", (f"image_{i}{_image_suffix(mime)}", img_bytes, mime))
                        for i, (img_bytes, mime) in enumerate(reference_images)
                    ]
                response = await _post_with_retry(
                    client,
                    f"{base_url}/images/edits",
                    headers=auth_headers,
                    data=form,
                    files=files,
                )
            else:
                response = await _post_with_retry(
                    client,
                    f"{base_url}/images/generations",
                    headers=headers,
                    json={"model": image_model, "prompt": prompt},
                )
            response.raise_for_status()
            data = response.json()
    except Exception as e:
        return _fail(str(e))

    image_bytes, content_type, image_url = _parse_images_api_result(data)
    if image_bytes:
        return image_bytes, content_type, image_url
    if image_url:
        downloaded, downloaded_type = await _download_image_bytes(image_url)
        if downloaded:
            return downloaded, downloaded_type, image_url
    return _fail("图像接口返回内容中未解析到图片。")


async def _send_generated_image(
    message: Message,
    image_bytes: bytes,
    content_type: str | None,
    image_model: str,
    image_url: str | None = None,
) -> bool:
    file_obj = io.BytesIO(image_bytes)
    file_obj.name = f"openai_image{_image_suffix(content_type)}"
    try:
        await message.client.send_file(
            message.chat_id,
            file=file_obj,
            force_document=False,
            caption=f"<i>Powered by {html.escape(image_model)}</i>",
            parse_mode="html",
            reply_to=_topic_id(message) or message.id,
        )
        await message.delete()
        return True
    except Exception as e:
        link_html = f"\n\n<b>图片链接：</b> <code>{html.escape(image_url)}</code>" if image_url else ""
        await _safe_edit(
            message,
            f"<b>图片已生成，但发送到 Telegram 失败：</b> <code>{html.escape(str(e))}</code>{link_html}",
        )
        return False


def _get_system_prompt() -> str:
    prompts = db.get(Config.PROMPTS, {})
    active_name = db.get(Config.CHAT_ACTIVE_PROMPT)
    if active_name and active_name in prompts:
        return prompts[active_name]
    return "你是一个乐于助人的人工智能助手。"


async def _chat_complete(message: Message, user_messages: dict | list[dict], *, use_context: bool = True, system_prompt: str | None = None, max_tokens_override: int | None = None, model_override: str | None = None, allow_non_text_response: bool = False, enable_web_search: bool = False, sources_out: list[dict] | None = None):
    headers = await _require_api_key(message)
    if not headers:
        return None

    model_name = model_override or db.get(Config.CHAT_MODEL, Config.DEFAULT_CHAT_MODEL)
    configured_max_tokens = max_tokens_override if max_tokens_override is not None else db.get(Config.MAX_TOKENS, Config.DEFAULT_MAX_TOKENS)
    try:
        configured_max_tokens = int(configured_max_tokens)
    except (TypeError, ValueError):
        configured_max_tokens = Config.DEFAULT_MAX_TOKENS
    if configured_max_tokens <= 0:
        max_tokens = Config.DEFAULT_MAX_TOKENS
    else:
        max_tokens = min(configured_max_tokens, Config.HARD_MAX_TOKENS)
    context_enabled = db.get(Config.CONTEXT_ENABLED, False) if use_context else False
    topic_id = _topic_id(message)
    history = _load_history(message.chat_id, topic_id) if context_enabled else []

    system_text = system_prompt or _get_system_prompt()
    mcp_tools = await _get_mcp_tools() if enable_web_search else []
    use_mcp_tool = bool(mcp_tools)
    if use_mcp_tool:
        system_text = f"{system_text}\n\n{MCP_SEARCH_GUIDANCE}"

    messages = [{"role": "system", "content": system_text}]
    messages.extend(history)
    if isinstance(user_messages, list):
        messages.extend(user_messages)
    else:
        messages.append(user_messages)

    mcp_tool_names = {spec["function"]["name"] for spec in mcp_tools}

    payload: dict[str, Any] = {
        "model": model_name,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if mcp_tools:
        payload["tools"] = mcp_tools
        payload["tool_choice"] = "auto"

    used_sources: list[dict] = []
    text = ""
    finish_reason = ""

    def _pick_text(assistant_message: dict) -> str:
        candidate = _extract_response_text(assistant_message.get("content")).strip()
        if not candidate:
            candidate = str(assistant_message.get("reasoning_content") or "").strip()
        if not candidate and allow_non_text_response:
            candidate = _extract_response_image_payload(assistant_message.get("content")).strip()
        return candidate

    try:
        async with httpx.AsyncClient(timeout=600) as client:
            for iteration in range(Config.MAX_TOOL_ITERATIONS + 1):
                if iteration == Config.MAX_TOOL_ITERATIONS:
                    payload.pop("tools", None)
                    payload.pop("tool_choice", None)
                response = await _post_with_retry(
                    client,
                    f"{_get_base_url()}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                raw_text = response.text
                response.raise_for_status()
                data = response.json()

                choices = data.get("choices") or []
                choice = (choices[0] or {}) if choices else {}
                assistant_message = choice.get("message") or {}
                finish_reason = str(choice.get("finish_reason") or "")
                tool_calls = assistant_message.get("tool_calls") or []

                if tool_calls and use_mcp_tool and iteration < Config.MAX_TOOL_ITERATIONS:
                    messages.append(
                        {
                            "role": "assistant",
                            "content": assistant_message.get("content") or "",
                            "tool_calls": tool_calls,
                        }
                    )
                    for tool_call in tool_calls:
                        function = (tool_call or {}).get("function") or {}
                        name = function.get("name") or ""
                        try:
                            args = json.loads(function.get("arguments") or "{}")
                        except json.JSONDecodeError:
                            args = {}
                        if not isinstance(args, dict):
                            args = {}

                        if name in mcp_tool_names:
                            tool_content = await _call_mcp_tool(name, args)
                            used_sources.extend(_extract_source_items(tool_content))
                        else:
                            tool_content = json.dumps({"error": f"不支持的工具: {name}"}, ensure_ascii=False)

                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tool_call.get("id", ""),
                                "content": tool_content,
                            }
                        )
                    payload["messages"] = messages
                    continue

                text = _pick_text(assistant_message)
                break

        if not text:
            preview = html.escape((raw_text or "")[:300]) if 'raw_text' in locals() else ""
            await _show_error_html(
                message,
                "模型未返回文本内容。"
                f"<br/><br/><b>finish_reason:</b> <code>{html.escape(finish_reason or 'unknown')}</code>"
                f"<br/><b>返回预览:</b><pre><code>{preview}</code></pre>",
            )
            return None

        if context_enabled:
            if isinstance(user_messages, list):
                history.extend(item for item in (_message_text_only(msg) for msg in user_messages) if item)
            else:
                text_only_message = _message_text_only(user_messages)
                if text_only_message:
                    history.append(text_only_message)
            history.append({"role": "assistant", "content": text})
            _save_history(message.chat_id, history, topic_id)

        if sources_out is not None:
            sources_out.clear()
            sources_out.extend(used_sources)
        return text
    except json.JSONDecodeError:
        preview = html.escape((raw_text or "")[:300]) if 'raw_text' in locals() else ""
        await _show_error_html(message, f"服务端返回了非 JSON 内容。<br/><br/><b>返回预览:</b><pre><code>{preview}</code></pre>")
        return None
    except Exception as e:
        err = str(e)
        if "Expecting value: line 1 column 1 (char 0)" in err:
            await _show_error(message, "服务端返回空内容或无效的 JSON，请检查接口地址后重试。")
        else:
            await _show_error(message, f"调用 OpenAI API 时出错: {e}")
        return None


async def _handle_set_api_key(message: Message, args: str):
    if not args:
        await _send_usage(message, "set_api_key", "<密钥>")
        return
    db[Config.API_KEY] = args.strip()
    await message.edit("<b>OpenAI API 密钥已设置。</b>", parse_mode="html")


async def _handle_set_base_url(message: Message, args: str):
    url = args.strip()
    if not url:
        db[Config.BASE_URL] = ""
        await message.edit("<b>基础 URL 已清除，将使用官方默认地址。</b>", parse_mode="html")
        return
    db[Config.BASE_URL] = url
    await message.edit("<b>基础 URL 已设置。</b>", parse_mode="html")


async def _handle_settings(message: Message, _):
    settings = {
        "基础 URL": _censor_url(db.get(Config.BASE_URL)),
        "聊天模型": db.get(Config.CHAT_MODEL, Config.DEFAULT_CHAT_MODEL),
        "生图模型": db.get(Config.IMAGE_MODEL, Config.DEFAULT_IMAGE_MODEL),
        "生成 Token 最大数量": f"{min(max(int(db.get(Config.MAX_TOKENS, Config.DEFAULT_MAX_TOKENS) or Config.DEFAULT_MAX_TOKENS), 1), Config.HARD_MAX_TOKENS)} (硬上限 {Config.HARD_MAX_TOKENS})",
        "当前聊天提示": db.get(Config.CHAT_ACTIVE_PROMPT, "默认"),
        "上下文已启用": db.get(Config.CONTEXT_ENABLED, False),
        "富文本 rich_msg": "开启" if _is_rich_msg_enabled() else "关闭",
        "MCP 服务数": len(_get_mcp_servers()),
        "MCP 工具": "开启" if _is_mcp_enabled() else "关闭",
        "折叠引用": True,
    }
    text = "<b>OpenAI 设置:</b>\n\n" + "\n".join(
        f"<b>· {k}:</b> <code>{html.escape(str(v))}</code>" for k, v in settings.items()
    )
    await _safe_edit(message, text)


async def _handle_rich_msg(message: Message, args: str):
    arg = args.strip().lower()
    if arg in {"on", "1", "true", "enable", "yes"}:
        db[Config.RICH_MSG] = True
        await message.edit(
            "<b>富文本 rich_msg 已启用。</b>\n"
            "<i>需 Telegram 大会员；失败时自动回退到普通实体格式。</i>",
            parse_mode="html",
        )
        return
    if arg in {"off", "0", "false", "disable", "no"}:
        db[Config.RICH_MSG] = False
        await message.edit("<b>富文本 rich_msg 已关闭。</b>", parse_mode="html")
        return
    status = "开启" if _is_rich_msg_enabled() else "关闭"
    await message.edit(
        f"ℹ️ 富文本当前状态：<code>{status}</code>\n"
        f"用法：{_command_html('rich_msg', '<on|off>')}",
        parse_mode="html",
    )


def _mcp_usage(message: Message) -> str:
    return (
        "ℹ️ <b>MCP 管理</b>\n\n"
        f"{_command_html('mcp list')}：查看已添加的 MCP 服务\n"
        f"{_command_html('mcp add', '<名称> <URL>')}：添加 MCP 服务\n"
        f"{_command_html('mcp del', '<名称>')}：删除 MCP 服务\n"
        f"{_command_html('mcp on|off', '<名称>')}：启用或禁用 MCP 服务\n"
        f"{_command_html('mcp tools', '[名称]')}：查看服务提供的工具\n"
        f"{_command_html('mcp refresh')}：刷新工具缓存"
    )


async def _handle_mcp(message: Message, args: str):
    parts = args.split(maxsplit=2)
    action = parts[0].strip().lower() if parts else ""
    name = parts[1].strip() if len(parts) > 1 else ""
    rest = parts[2].strip() if len(parts) > 2 else ""
    servers = _get_mcp_servers()

    if action == "add":
        if not name or not rest:
            await _send_usage(message, "mcp add", "<名称> <URL>")
            return
        safe_name = _sanitize_mcp_name(name)
        if safe_name not in servers and len(servers) >= Config.MAX_MCP_SERVERS:
            await _show_error(message, f"最多只能添加 {Config.MAX_MCP_SERVERS} 个 MCP 服务。")
            return
        servers[safe_name] = {"url": rest, "enabled": True}
        _save_mcp_servers(servers)
        _MCP_TOOLS_CACHE.pop(rest, None)
        _MCP_INITIALIZED.discard(rest)
        await message.edit(f"<b>MCP 服务 '{html.escape(safe_name)}' 已添加。</b>", parse_mode="html")
        return

    if action == "del":
        if not name:
            await _send_usage(message, "mcp del", "<名称>")
            return
        safe_name = _sanitize_mcp_name(name)
        if safe_name not in servers:
            await _show_error(message, f"未找到 MCP 服务 '{name}'。")
            return
        removed = servers.pop(safe_name)
        _save_mcp_servers(servers)
        _MCP_TOOLS_CACHE.pop(removed.get("url", ""), None)
        _MCP_TOOL_ROUTES.clear()
        await message.edit(f"<b>MCP 服务 '{html.escape(safe_name)}' 已删除。</b>", parse_mode="html")
        return

    if action in {"on", "off"}:
        if not name:
            await _send_usage(message, f"mcp {action}", "<名称>")
            return
        safe_name = _sanitize_mcp_name(name)
        if safe_name not in servers:
            await _show_error(message, f"未找到 MCP 服务 '{name}'。")
            return
        servers[safe_name]["enabled"] = action == "on"
        _save_mcp_servers(servers)
        _MCP_TOOL_ROUTES.clear()
        await message.edit(
            f"<b>MCP 服务 '{html.escape(safe_name)}' 已{'启用' if action == 'on' else '禁用'}。</b>",
            parse_mode="html",
        )
        return

    if action == "refresh":
        _MCP_TOOLS_CACHE.clear()
        _MCP_TOOL_ROUTES.clear()
        tools = await _get_mcp_tools(force=True)
        await message.edit(f"<b>MCP 工具缓存已刷新，共 {len(tools)} 个工具。</b>", parse_mode="html")
        return

    if action == "tools":
        prefix = ""
        if name:
            safe_name = _sanitize_mcp_name(name)
            if safe_name not in servers:
                await _show_error(message, f"未找到 MCP 服务 '{name}'。")
                return
            prefix = f"{safe_name}__"
        tools = await _get_mcp_tools(force=True)
        if prefix:
            tools = [tool for tool in tools if tool["function"]["name"].startswith(prefix)]
        if not tools:
            await message.edit("<b>未获取到 MCP 工具。</b> 请确认服务地址可用。", parse_mode="html")
            return
        text = "<b>MCP 工具:</b>\n\n" + "\n".join(
            f"• <code>{html.escape(tool['function']['name'])}</code>: {html.escape(tool['function'].get('description') or '')}"
            for tool in tools
        )
        await _safe_edit(message, text)
        return

    if action == "list":
        if not servers:
            await message.edit(f"<b>尚未添加 MCP 服务。</b>\n\n{_mcp_usage(message)}", parse_mode="html")
            return
        lines = []
        for server_name, info in servers.items():
            state = "开启" if info.get("enabled") else "关闭"
            lines.append(
                f"• <code>{html.escape(server_name)}</code> [{state}]\n"
                f"  <code>{html.escape(info.get('url', ''))}</code>"
            )
        await _safe_edit(message, "<b>MCP 服务:</b>\n\n" + "\n".join(lines))
        return

    await message.edit(_mcp_usage(message), parse_mode="html")


async def _handle_max_tokens(message: Message, args: str):
    if not args:
        await _send_usage(message, "max_tokens", "<数量>", note=f"范围：1 到 {Config.HARD_MAX_TOKENS}。")
        return
    try:
        value = int(args)
        if value <= 0:
            await _show_error(message, f"最大 token 数必须在 1 到 {Config.HARD_MAX_TOKENS} 之间。")
            return
        final_value = min(value, Config.HARD_MAX_TOKENS)
        db[Config.MAX_TOKENS] = final_value
        await message.edit(
            f"<b>最大输出 token 限制已设置为 {final_value}</b><b>。</b>",
            parse_mode="html",
        )
    except ValueError:
        await _show_error(message, "无效的 token 数。")


async def _handle_model(message: Message, args: str):
    parts = args.split(maxsplit=1)
    action = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""

    if action == "set":
        set_parts = rest.split(maxsplit=1)
        if len(set_parts) == 1:
            model_type = "chat"
            model_name = set_parts[0].strip()
        elif len(set_parts) == 2:
            model_type, model_name = set_parts[0].strip(), set_parts[1].strip()
        else:
            await _send_usage(message, "model set", "[chat|image] <模型名>")
            return

        if not model_name:
            await _send_usage(message, "model set", "[chat|image] <模型名>")
            return

        if model_type == "chat":
            db[Config.CHAT_MODEL] = model_name
            await message.edit(
                f"<b>OpenAI 聊天模型已设置为:</b> <code>{html.escape(model_name)}</code>",
                parse_mode="html",
            )
            return
        if model_type == "image":
            db[Config.IMAGE_MODEL] = model_name
            await message.edit(
                f"<b>OpenAI 生图模型已设置为:</b> <code>{html.escape(model_name)}</code>",
                parse_mode="html",
            )
            return

        await _send_usage(message, "model set", "[chat|image] <模型名>")
        return

    if action == "list":
        headers = await _require_api_key(message)
        if not headers:
            return
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                response = await client.get(
                    f"{_get_base_url()}/models",
                    headers=headers,
                )
                raw_text = response.text
                response.raise_for_status()
                data = response.json()
            names = sorted(item.get("id", "") for item in (data.get("data") or []) if item.get("id"))
            if not names:
                await message.edit("<b>没有获取到可用模型。</b>", parse_mode="html")
                return
            display_names = names[:300]
            text = "<b>可用模型:</b>\n\n" + "\n".join(
                f"<code>{html.escape(name)}</code>" for name in display_names
            )
            if len(names) > len(display_names):
                text += f"\n\n<i>已省略剩余 {len(names) - len(display_names)} 个模型</i>"
            await _safe_edit(message, text)
        except json.JSONDecodeError:
            preview = html.escape((raw_text or "")[:300]) if 'raw_text' in locals() else ""
            await _show_error_html(message, f"模型列表接口返回了非 JSON 内容。<br/><br/><b>返回预览:</b><pre><code>{preview}</code></pre>")
        except Exception as e:
            await _show_error(message, f"获取模型列表失败: {e}")
        return

    await _send_usage(message, "model", "[set|list]")


async def _prompt_add(message: Message, args: str, prompts: dict):
    parts = args.split(maxsplit=1)
    reply = await message.get_reply_message()

    if len(parts) >= 2:
        name, text = parts
    elif len(parts) == 1 and reply and reply.file:
        name = parts[0]
        file_name = getattr(reply.file, "name", "") or ""
        mime_type = getattr(reply.file, "mime_type", "") or ""
        if not (file_name.lower().endswith(".md") or mime_type in {"text/markdown", "text/plain"}):
            await _show_error(message, "回复的文件不是 Markdown/TXT 文件。")
            return
        file_bytes = await reply.download_media(bytes)
        if not file_bytes:
            await _show_error(message, "读取回复文件失败。")
            return
        try:
            text = file_bytes.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = file_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                await _show_error(message, "文件编码无法识别，请使用 UTF-8。")
                return
    else:
        await message.edit(
            f"❌ 请提供名称和提示词，或回复一个 Markdown/TXT 文件。\n"
            f"用法：{_command_html('prompt add', '<名称> <提示词>')}\n"
            f"回复文件时：{_command_html('prompt add', '<名称>')}",
            parse_mode="html",
        )
        return

    prompts[name] = text
    db[Config.PROMPTS] = prompts
    await message.edit(f"<b>系统提示 '{html.escape(name)}' 已添加。</b>", parse_mode="html")


async def _prompt_del(message: Message, args: str, prompts: dict):
    name = args.strip()
    if not name:
        await _send_usage(message, "prompt del", "<名称>")
        return
    if name not in prompts:
        await _show_error(message, f"未找到系统提示 '{name}'。")
        return
    del prompts[name]
    db[Config.PROMPTS] = prompts
    await message.edit(f"<b>系统提示 '{html.escape(name)}' 已删除。</b>", parse_mode="html")


async def _prompt_list(message: Message, _: str, prompts: dict):
    if not prompts:
        await message.edit("<b>未保存任何系统提示。</b>", parse_mode="html")
        return
    text = "<b>可用的系统提示:</b>\n\n" + "<br/>".join(
        f"• <code>{html.escape(name)}</code>:<br/><pre><code>{html.escape(content)}</code></pre>"
        for name, content in prompts.items()
    )
    await _safe_edit(message, text)


async def _prompt_set(message: Message, args: str, prompts: dict):
    name = args.strip()
    if not name:
        await _send_usage(message, "prompt set", "<名称>")
        return
    if name not in prompts:
        await _show_error(message, f"未找到系统提示 '{name}'。")
        return
    db[Config.CHAT_ACTIVE_PROMPT] = name
    await message.edit(f"<b>当前聊天系统提示已设置为:</b> <code>{html.escape(name)}</code>", parse_mode="html")


async def _handle_prompt(message: Message, args: str):
    parts = args.split(maxsplit=1)
    action = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    prompts = db.get(Config.PROMPTS, {})

    if action == "add":
        await _prompt_add(message, rest, prompts)
    elif action == "del":
        await _prompt_del(message, rest, prompts)
    elif action == "list":
        await _prompt_list(message, rest, prompts)
    elif action == "set":
        await _prompt_set(message, rest, prompts)
    else:
        await _send_usage(message, "prompt", "[add|del|list|set]")


async def _handle_context(message: Message, args: str):
    arg = args.strip()
    topic_id = _topic_id(message)
    if arg in {"on", "off"}:
        db[Config.CONTEXT_ENABLED] = arg == "on"
        await message.edit(
            f"<b>对话上下文已{'启用' if arg == 'on' else '禁用'}。</b>\n"
            "<i>每个聊天/话题的历史独立保存，互不影响。</i>",
            parse_mode="html",
        )
        return
    if arg == "clear":
        _clear_history(message.chat_id, topic_id)
        await message.edit("<b>当前聊天/话题的对话历史已清除。</b>", parse_mode="html")
        return
    if arg == "show":
        history = _load_history(message.chat_id, topic_id)
        if not history:
            await message.edit("<b>当前聊天/话题的对话历史为空。</b>", parse_mode="html")
            return
        text = "<b>当前聊天/话题的对话历史:</b>\n\n" + "<br/>".join(
            f"<b>{html.escape(str(item.get('role', 'unknown')))}:</b><br/><pre><code>{html.escape(str(item.get('content', '')))}</code></pre>"
            for item in history[-20:]
        )
        await _safe_edit(message, text)
        return
    await _send_usage(message, "context", "[on|off|clear|show]")


async def _handle_chat(message: Message, args: str):
    try:
        user_messages = await _build_user_messages(message, args)
    except ValueError as e:
        await _show_error(message, str(e))
        return
    if not user_messages:
        await _send_usage(message, "", "<问题>", note="也可回复一条文字或图片消息。")
        return

    prompt_text = await _get_prompt_text(message, args)
    model_name = db.get(Config.CHAT_MODEL, Config.DEFAULT_CHAT_MODEL)
    await _send_response(
        message,
        prompt_text,
        _format_text_for_telegram("思考中"),
        f"Powered by {model_name}",
        response_markdown="思考中",
    )

    tool_sources: list[dict] = []
    output_text = await _chat_complete(message, user_messages, enable_web_search=True, sources_out=tool_sources)
    if output_text is None:
        return

    sources_markdown = _format_sources(tool_sources) if tool_sources else ""
    html_output = _format_text_for_telegram(output_text)
    await _send_response(
        message,
        prompt_text,
        html_output,
        f"Powered by {model_name}",
        response_markdown=output_text,
        sources_markdown=sources_markdown,
    )


async def _handle_image(message: Message, args: str):
    default_prompt = "请基于这张参考图片生成图片。"
    try:
        reference_images = await _collect_reference_image_files(message)
    except ValueError as e:
        await _show_error(message, str(e))
        return

    prompt_text = await _get_prompt_text(message, args, image_default_prompt=default_prompt)
    if not prompt_text and not reference_images:
        await _send_usage(message, "image", "[prompt]")
        return
    if not prompt_text:
        prompt_text = default_prompt

    if not await _require_api_key(message):
        return

    await message.edit("⏳ 正在生成图片…", parse_mode="html")
    image_model = db.get(Config.IMAGE_MODEL, Config.DEFAULT_IMAGE_MODEL)
    image_errors: list[str] = []
    image_bytes, content_type, image_url = await _image_api_complete(
        prompt_text, reference_images, image_model, error_out=image_errors
    )
    if not image_bytes:
        reason = html.escape(image_errors[0]) if image_errors else "未知原因"
        await _safe_edit(message, f"<b>图像接口失败：</b> <code>{reason}</code>")
        return
    await _send_generated_image(message, image_bytes, content_type, image_model, image_url)


@listener(
    command="openai",
    description=(
        "通过 OpenAI 兼容接口聊天、识图、生图，管理模型、工具和上下文。\n\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} [问题]`：发送文字提问；随图或回复消息可结合图片和回复链提问\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} image [提示词]`：生成图片，支持随图或回复参考图\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} settings`：查看配置\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} set_api_key &lt;密钥&gt;`：设置模型服务密钥\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} set_base_url [URL]`：设置接口地址，留空恢复默认\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} max_tokens &lt;数量&gt;`：设置最大输出 token 数，范围 1～1024\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} rich_msg [on|off]`：查看或开关 Telegram 大会员富文本，失败时回退\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} model list`：列出服务端提供的模型\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} model set [chat|image] &lt;模型名&gt;`：设置聊天或生图模型，省略类型时设置聊天模型\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} mcp list`：列出已添加的 MCP 服务\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} mcp add &lt;名称&gt; &lt;URL&gt;`：添加服务\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} mcp del &lt;名称&gt;`：删除服务\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} mcp on &lt;名称&gt;`：启用服务\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} mcp off &lt;名称&gt;`：停用服务\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} mcp tools [名称]`：查看可用工具\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} mcp refresh`：刷新工具缓存\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} prompt list`：列出提示词\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} prompt add &lt;名称&gt; [提示词]`：保存提示词；省略提示词时须回复 Markdown 或 TXT 文件\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} prompt del &lt;名称&gt;`：删除提示词\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} prompt set &lt;名称&gt;`：选用已保存的提示词\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} context &lt;on|off&gt;`：开关上下文，历史按聊天和话题分开保存\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} context show`：查看当前聊天或话题的历史\n"
        f"`{_HELP_PREFIX}{alias_command('openai')} context clear`：清除当前聊天或话题的历史"
    ),
    parameters="[问题或子命令] [参数]",
)
async def openai_plugin(message: Message):
    parts = message.arguments.split(maxsplit=1)
    sub_command = parts[0] if parts else None
    args = parts[1] if len(parts) > 1 else ""

    handlers = {
        "set_api_key": _handle_set_api_key,
        "set_base_url": _handle_set_base_url,
        "settings": _handle_settings,
        "max_tokens": _handle_max_tokens,
        "rich_msg": _handle_rich_msg,
        "model": _handle_model,
        "prompt": _handle_prompt,
        "context": _handle_context,
        "mcp": _handle_mcp,
        "image": _handle_image,
    }

    try:
        if sub_command in handlers:
            await handlers[sub_command](message, args)
        else:
            await _handle_chat(message, message.arguments)
    except Exception as exc:
        logs.error("OpenAI 插件处理失败：%s", type(exc).__name__)
        try:
            await message.edit("❌ 处理请求时遇到意外错误，请稍后重试。", parse_mode="html")
        except Exception:
            pass
