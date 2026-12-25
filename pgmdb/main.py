# -*- coding: utf-8 -*-
"""用 PagerMaid 自己的 SqliteDict 管理现有键，不执行任意 SQL。"""

import asyncio
import hashlib
import html
import json
import math
import pickle
import re
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass

from telethon.tl.types import MessageEntityBlockquote, MessageEntityCode

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.services import sqlite
from pagermaid.utils import alias_command

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

MESSAGE_LIMIT = 4000
# 给一条外层折叠引用留出一个实体，其余用于逐行复制。
MAX_CODE_LINES = 99
EDIT_CONFIRM_SECONDS = 120
DELETE_CONFIRM_SECONDS = 60
MAX_JSON = 3000
KEY_LIMIT = 160
SECRET_NAME = re.compile(
    r"(?i)(api[_ .-]*key|access[_ .-]*key|private[_ .-]*key|secret|token|password|"
    r"passwd|passphrase|cookie|credential|authorization|session|api[_ .-]*hash)"
)
SECRET_VALUE = re.compile(
    r"(?i)(-----BEGIN [^-\n]*PRIVATE KEY-----|\bbearer\s+\S+|"
    r"\bsk-[A-Za-z0-9_-]{12,}|\bAIza[A-Za-z0-9_-]{30,}|"
    r"https?://[^\s]+[?@][^\s]+)"
)
MISSING = object()


class InputError(Exception):
    def __init__(self, reason: str, *, command: str = ""):
        super().__init__(reason)
        self.command = command


@dataclass
class Pending:
    action: str
    key: str
    chat_id: int
    account_id: int
    code: str
    expires: float
    fingerprint: bytes
    new: object = None


pending: Pending | None = None
prompt_tasks: set[asyncio.Task] = set()


def _known_key(key):
    if not key or len(key) > KEY_LIMIT or any(c.isspace() or ord(c) < 32 for c in key):
        raise InputError("请输入一个有效的完整键名。")
    # get() 返回哨兵，避免把存在的 JSON null 和不存在的键混为一谈。
    value = sqlite.get(key, MISSING)
    if value is MISSING:
        raise InputError("找不到这个键。")
    return value


def _safe_json(value, *, hide, depth=0):
    """只处理 JSON 原生类型；秘密字段不显示，也不允许经聊天编辑。"""
    if depth >= 40:
        raise InputError("数据嵌套过深，不支持在这里操作。")
    if type(value) is dict:
        result = {}
        for key, child in value.items():
            if type(key) is not str:
                raise InputError("包含非字符串字段名，不支持在这里操作。")
            if SECRET_NAME.search(key):
                if not hide:
                    raise InputError("这项含敏感字段，请用对应插件的设置命令修改。")
                result[key] = "[已隐藏]"
            else:
                result[key] = _safe_json(child, hide=hide, depth=depth + 1)
        return result
    if type(value) is list:
        return [_safe_json(item, hide=hide, depth=depth + 1) for item in value]
    if type(value) is str:
        if SECRET_VALUE.search(value):
            if not hide:
                raise InputError("请勿通过此命令修改密钥、令牌或含凭据的 URL。")
            return "[已隐藏]"
        return value
    if type(value) in (bool, int, type(None)) or (type(value) is float and math.isfinite(value)):
        return value
    raise InputError("这项不是可安全显示或修改的 JSON 数据。")


def _parse_json(raw):
    if not raw or len(raw) > MAX_JSON:
        raise InputError(f"新值须为不超过 {MAX_JSON} 个字符的 JSON；文本请加双引号。")

    def unique_fields(items):
        result = {}
        for name, value in items:
            if name in result:
                raise InputError("JSON 对象不能有重复字段。")
            result[name] = value
        return result

    try:
        value = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise InputError("新值不是有效的 JSON；文本请加双引号。") from None
    return _safe_json(value, hide=False)


def _fingerprint(value):
    """只留内存指纹，用于拒绝确认期间已变更的键。"""
    return hashlib.sha256(pickle.dumps(value, protocol=4)).digest()


def _display(value):
    rendered = json.dumps(_safe_json(value, hide=True), ensure_ascii=False, indent=2)
    if len(rendered) > MAX_JSON:
        rendered = rendered[:MAX_JSON] + "\n…（其余省略）"
    return re.sub(r"[\ud800-\udfff]", lambda m: f"\\u{ord(m[0]):04x}", rendered)


def _list_keys(prefix):
    entries = sorted(key for key in sqlite.keys() if isinstance(key, str) and key.startswith(prefix))
    lines = [json.dumps(key, ensure_ascii=False)
             if not key or key != key.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in key) else key
             for key in entries]
    return f"键名 · {len(entries)} 项", "\n".join(lines)


def _utf16(value):
    return len(value.encode("utf-16-le")) // 2


def _quote_parts(title, content, *, code_lines=False):
    """超出消息长度或格式数量预算时自动续发，优先在整行断开。"""
    heading = title + "\n"
    start = 0
    while start < len(content):
        bound = MESSAGE_LIMIT - _utf16(heading)
        stop, used = start, 0
        last_break = start
        line_count = 0
        while stop < len(content):
            char = content[stop]
            size = 2 if ord(char) > 0xffff else 1
            if used + size > bound:
                break
            used += size
            if char == "\n" and stop > start:
                if code_lines:
                    line_count += 1
                    if line_count == MAX_CODE_LINES:
                        break
                last_break = stop
            stop += 1
        if stop < len(content) and content[stop] != "\n" and last_break > start:
            stop = last_break
        body = content[start:stop]
        start = stop + (stop < len(content) and content[stop] == "\n")
        quoted = body.rstrip()
        offset = _utf16(heading)
        entities = []
        if quoted:
            entities.append(MessageEntityBlockquote(
                offset=offset, length=_utf16(quoted), collapsed=True,
            ))
        if code_lines:
            for line in quoted.split("\n"):
                size = _utf16(line)
                if size:
                    entities.append(MessageEntityCode(offset=offset, length=size))
                offset += size + 1  # 换行留在代码实体外，只复制本行键名。
        yield heading + body, entities
        heading = ""


async def _send_quote(message, title, content, *, edit_first, code_lines=False):
    for body, entities in _quote_parts(title, content, code_lines=code_lines):
        options = {"formatting_entities": entities, "link_preview": False}
        if edit_first:
            await message.edit(body, **options)
            edit_first = False
        else:
            await message.client.send_message("me", body, **options)


def _mutate(action, key, raw, chat_id, account_id, command):
    global pending
    now = time.monotonic()
    if pending and pending.expires <= now:
        pending = None
    if raw.startswith("confirm "):
        code = raw.split(maxsplit=1)[1].strip()
        if not re.fullmatch(r"[0-9a-f]{8}", code):
            raise InputError("确认码无效或已过期，请重新发起操作。")
        change = pending
        if not change or (change.action, change.key, change.chat_id, change.account_id) != (
            action, key, chat_id, account_id
        ) or not secrets.compare_digest(change.code, code):
            raise InputError("确认码无效或已过期，请重新发起操作。")
        pending = None
        if _fingerprint(_known_key(key)) != change.fingerprint:
            raise InputError("这个键已被其他操作修改，请重新查看后再试。")
        if action == "del":
            del sqlite[key]
            return "已删除。"
        sqlite[key] = change.new
        return "已修改。"

    if action == "del" and raw:
        raise InputError("删除参数不正确。", command=f"{command} del <键名>")
    current = _known_key(key)
    new = None
    if action == "edit":
        if SECRET_NAME.search(key):
            raise InputError("此键可能含敏感信息，请用对应插件的设置命令修改。")
        _safe_json(current, hide=False)
        new = _parse_json(raw)
        if type(current) != type(new):
            raise InputError(f"新值须保持原类型（{type(current).__name__}）。")
        if _fingerprint(current) == _fingerprint(new):
            return "值没有变化，未写入。"

    code = secrets.token_hex(4)
    seconds = DELETE_CONFIRM_SECONDS if action == "del" else EDIT_CONFIRM_SECONDS
    pending = Pending(
        action, key, chat_id, account_id, code, now + seconds,
        _fingerprint(current), new,
    )
    verb = "删除" if action == "del" else "修改"
    cmd = html.escape(f"{command} {action} {key} confirm {code}")
    return f"⚠️ 请在 {seconds // 60} 分钟内于此聊天确认{verb}：\n<code>{cmd}</code>"


async def _remove_delete_prompt(message, change):
    global pending
    await asyncio.sleep(max(0, change.expires - time.monotonic()))
    if pending is change:
        pending = None
    # 只撤掉显示确认码的那条消息，不在超时时操作数据库。
    with suppress(Exception):
        await message.delete()


@listener(
    command="pgmdb",
    description=(
        "查看或管理 PagerMaid 的 SQLite 键值，仅本人可操作。\n\n"
        f"`{_HELP_PREFIX}{alias_command('pgmdb')} list [键名前缀]`：在任意聊天列出匹配键名，结果只发收藏夹\n"
        f"`{_HELP_PREFIX}{alias_command('pgmdb')} show &lt;键名&gt;`：仅在收藏夹查看单项；敏感键值隐藏\n"
        f"`{_HELP_PREFIX}{alias_command('pgmdb')} edit &lt;键名&gt; &lt;JSON&gt;`：仅在收藏夹修改；新值类型须不变，并按提示确认\n"
        f"`{_HELP_PREFIX}{alias_command('pgmdb')} del &lt;键名&gt;`：可在任意聊天发起；须在同一聊天 1 分钟内确认"
    ),
    parameters="[list|show|edit|del] [参数]",
    is_plugin=True,
    outgoing=True,
    ignore_edited=True,
    diagnostics=False,
)
async def pgmdb(message: Message):
    # Modify 也会注册 sudo 入口。由账号自己发出之外的消息一律静默忽略。
    if not message.out or message.fwd_from is not None or not message.sender_id:
        return
    delete_prompt = None
    try:
        me = await message.client.get_me()
        if me is None or message.sender_id != me.id:
            return
        saved = message.is_private and message.chat_id == me.id
        args = " ".join(message.parameter or []).strip().split(maxsplit=2)
        action = args[0].lower() if args else ""
        command = "-" + alias_command("pgmdb")
        if action in ("show", "edit") and not saved:
            return await message.edit("❌ 此子命令仅限收藏夹使用。")
        if action == "list":
            title, keys = _list_keys(" ".join(args[1:]))
            await _send_quote(
                message, title, keys or "没有匹配的键。", edit_first=saved, code_lines=bool(keys),
            )
            if saved:
                return
            body = "✅ 键名已发到收藏夹。"
        elif action == "show" and len(args) == 2:
            key = args[1]
            current = _known_key(key)
            value = "[已隐藏]" if SECRET_NAME.search(key) else _display(current)
            return await _send_quote(message, key, value, edit_first=True)
        elif action in ("edit", "del") and len(args) >= 2:
            previous = pending
            body = _mutate(
                action, args[1], args[2] if len(args) == 3 else "", message.chat_id, me.id, command,
            )
            if action == "del" and pending is not None and pending is not previous:
                delete_prompt = pending
        else:
            cmd = html.escape(command)
            body = (
                "ℹ️ <b>SQLite 键值管理</b>\n\n"
                f"<code>{cmd} list [键名前缀]</code>：列全部匹配键名，结果只进收藏夹\n"
                f"<code>{cmd} show &lt;键名&gt;</code>：在收藏夹查看单项\n"
                f"<code>{cmd} edit &lt;键名&gt; &lt;JSON&gt;</code>：在收藏夹修改\n"
                f"<code>{cmd} del &lt;键名&gt;</code>：删除单项\n"
                "修改和删除需二次确认。请勿把密钥粘到 Telegram。"
            )
    except InputError as exc:
        body = "❌ " + html.escape(str(exc))
        if exc.command:
            body += f"\n用法：<code>{html.escape(exc.command)}</code>"
    except Exception:
        command = html.escape("-" + alias_command("pgmdb"))
        body = f"❌ 操作未能完成。请在收藏夹用 <code>{command} show &lt;键名&gt;</code> 核对，不要重复确认。"
    try:
        await message.edit(body, parse_mode="html", link_preview=False)
    except Exception:
        # 不让上游诊断把包含编辑值的原始命令带进日志。
        return
    if delete_prompt is not None:
        task = asyncio.create_task(_remove_delete_prompt(message, delete_prompt))
        prompt_tasks.add(task)
        task.add_done_callback(prompt_tasks.discard)
