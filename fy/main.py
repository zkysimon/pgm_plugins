# -*- coding: utf-8 -*-
import json
import asyncio
import html
from collections import OrderedDict
from json.decoder import JSONDecodeError

from telethon.tl.types import MessageEntityBlockquote

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.hook import Hook
from pagermaid.services import sqlite
from pagermaid.utils import logs, pip_install, alias_command

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

try:
    import httpx
except ModuleNotFoundError:
    pip_install("httpx")
    import httpx

# 复用 pgm_openai 插件的配置键
OPENAI_API_KEY = "custom.openai.api_key"
OPENAI_BASE_URL = "custom.openai.base_url"
OPENAI_CHAT_MODEL = "custom.openai.chat_model"

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"

LANG_NAMES = {
    "zh": "简体中文",
    "zh-cn": "简体中文",
    "zh-tw": "繁体中文",
    "zh-hant": "繁体中文",
    "en": "英语",
    "ja": "日语",
    "jp": "日语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "ru": "俄语",
    "pt": "葡萄牙语",
    "it": "意大利语",
    "ar": "阿拉伯语",
    "th": "泰语",
    "vi": "越南语",
    "hi": "印地语",
}

SYSTEM_PROMPT = (
    "你是一个专业的翻译引擎。将用户提供的文本翻译为目标语言。"
    "只输出译文本身，不要输出原文、解释、拼音、注音或任何多余内容；"
    "保留原文的换行与语气，不要添加引号或前后缀。"
)


def _get_api_key() -> str | None:
    api_key = sqlite.get(OPENAI_API_KEY)
    if isinstance(api_key, str) and api_key.strip():
        return api_key.strip()
    return None


def _get_base_url() -> str:
    base_url = sqlite.get(OPENAI_BASE_URL)
    if isinstance(base_url, str) and base_url.strip():
        return base_url.strip().rstrip("/")
    return DEFAULT_BASE_URL


def _get_model() -> str:
    model = sqlite.get("fy.model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    fallback = sqlite.get(OPENAI_CHAT_MODEL)
    if isinstance(fallback, str) and fallback.strip():
        return fallback.strip()
    return DEFAULT_MODEL


def _lang_display(target_lang: str) -> str:
    return LANG_NAMES.get((target_lang or "").strip().lower(), target_lang)


def _clean_output(text: str) -> str:
    text = (text or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'“”‘’":
        text = text[1:-1].strip()
    return text


async def translate_ai(text: str, target_lang: str) -> tuple[str | None, str | None]:
    """调用 OpenAI 兼容接口进行翻译，返回 (译文, 错误信息)。"""
    text = (text or "").strip()
    if not text:
        return None, "没有可翻译的文本。"

    api_key = _get_api_key()
    if not api_key:
        return None, "未设置 API 密钥（与 openai 插件共用 custom.openai.api_key）。"

    payload = {
        "model": _get_model(),
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"目标语言：{_lang_display(target_lang)}\n\n{text}",
            },
        ],
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
            response = await client.post(
                f"{_get_base_url()}/chat/completions", headers=headers, json=payload
            )
            response.raise_for_status()
            data = response.json()
    except Exception as e:
        logs.error(f"fy: AI 翻译请求失败: {e}")
        return None, str(e)

    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None, "接口未返回有效的翻译结果。"
    reply = choices[0].get("message")
    content = reply.get("content") if isinstance(reply, dict) else None
    if isinstance(content, list):
        content = "".join(
            part["text"] for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    result = _clean_output(content if isinstance(content, str) else "")
    if not result:
        return None, "模型未返回文本内容。"
    return result, None


async def _notify_and_delete(message: Message, text: str):
    """发送提示并在 5 秒后删除消息。"""
    await message.edit(text, parse_mode='html')
    await asyncio.sleep(5)
    await message.delete()


def _load_ids(key: str) -> list:
    data = sqlite.get(key, "[]")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except JSONDecodeError:
            return []
    return data if isinstance(data, list) else []


def _load_scope_states() -> dict[str, bool]:
    """读取“聊天/话题 -> 开关”的显式覆盖表。"""
    data = sqlite.get("fy.scope_states")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except JSONDecodeError:
            data = None
    if isinstance(data, dict):
        return {str(key): bool(value) for key, value in data.items()}

    # 兼容旧版按群的 fy.chat_ids：列表里的聊天视为显式开启
    states: dict[str, bool] = {}
    for item in _load_ids("fy.chat_ids"):
        states[str(item)] = True
    return states


def _save_scope_states(states: dict[str, bool]) -> None:
    sqlite["fy.scope_states"] = json.dumps(states, ensure_ascii=False)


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


def _scope_key(chat_id: int, topic_id: int | None = None) -> str:
    # 非话题群/General 用 chat_id，话题用 "chat_id:topic_id"
    return f"{chat_id}:{topic_id}" if topic_id else str(chat_id)


def _is_enabled(chat_id: int, topic_id: int | None = None) -> bool:
    key = _scope_key(chat_id, topic_id)
    states = _load_scope_states()
    if key in states:
        # 显式设置优先：全局开启时也能单独关掉某个话题
        return states[key]
    return bool(sqlite.get("fy.global_enabled", False))


def _set_enabled(chat_id: int, topic_id: int | None, enabled: bool) -> None:
    states = _load_scope_states()
    states[_scope_key(chat_id, topic_id)] = enabled
    _save_scope_states(states)


@listener(
    command="fy",
    description=(
        "翻译文字、回复的消息，或自动翻译自己发送的消息。\n\n"
        f"`{_HELP_PREFIX}{alias_command('fy')} &lt;文字&gt;`：翻译为设定的目标语言\n"
        f"`{_HELP_PREFIX}{alias_command('fy')}`：回复消息则译为中文；未回复则切换当前聊天或话题的自动翻译\n"
        f"`{_HELP_PREFIX}{alias_command('fy')} all &lt;on|off&gt;`：设置全局自动翻译开关，单独设置过的聊天或话题优先\n"
        f"`{_HELP_PREFIX}{alias_command('fy')} set &lt;语言代码&gt;`：设置目标语言，例如 en、ja 或 zh-CN\n"
        f"`{_HELP_PREFIX}{alias_command('fy')} model [模型名|reset]`：查看、设置或恢复翻译模型\n"
        f"`{_HELP_PREFIX}{alias_command('fy')} status`：查看当前配置"
    ),
    parameters="[文字或子命令]",
)
async def handle_fy_command(message: Message):
    """处理翻译插件的控制命令。"""
    chat_id = message.chat_id
    topic_id = _topic_id(message)
    args = message.parameter

    # 查看状态
    if len(args) == 1 and args[0] == "status":
        to_lang = sqlite.get("fy.to_lang", "en")
        global_enabled = sqlite.get("fy.global_enabled", False)
        chat_enabled = _is_enabled(chat_id, topic_id)
        explicit = _scope_key(chat_id, topic_id) in _load_scope_states()
        scope = f"当前话题 #{topic_id}" if topic_id else "当前聊天"
        status_text = (
            f"<b>翻译插件状态</b>\n\n"
            f"全局翻译：<code>{'已开启' if global_enabled else '已关闭'}</code>\n"
            f"{scope}翻译：<code>{'已开启' if chat_enabled else '已关闭'}</code>"
            f"{'（单独设置）' if explicit else ''}\n"
            f"目标语言：<code>{html.escape(to_lang)}</code>\n"
            f"翻译模型：<code>{html.escape(_get_model())}</code>"
        )
        await message.edit(status_text, parse_mode='html')
        return

    # 查看/设置模型
    if args and args[0] == "model":
        if len(args) == 1:
            await message.edit(
                f"当前翻译模型：<code>{html.escape(_get_model())}</code>\n"
                f"设置：<code>-{html.escape(alias_command('fy'))} model &lt;模型名&gt;</code>\n"
                f"恢复默认：<code>-{html.escape(alias_command('fy'))} model reset</code>",
                parse_mode='html',
            )
            return
        new_model = args[1].strip()
        if new_model.lower() in ("reset", "default", "clear"):
            sqlite["fy.model"] = ""
            await _notify_and_delete(message, "<b>翻译模型已恢复默认。</b>")
        else:
            sqlite["fy.model"] = new_model
            await _notify_and_delete(
                message, f"翻译模型已设置为: <b>{html.escape(new_model)}</b>"
            )
        return

    # 全局翻译开关
    if len(args) == 2 and args[0] == "all" and args[1] in ["on", "off"]:
        global_enabled = (args[1] == "on")
        sqlite["fy.global_enabled"] = global_enabled
        status = "开启" if global_enabled else "关闭"
        await _notify_and_delete(
            message,
            f"全局翻译已 <b>{status}</b>。\n"
            "<i>单独设置过的话题/聊天不受全局开关影响。</i>",
        )
        return

    # 语言设置
    if len(args) == 2 and args[0] == "set":
        new_to_lang = args[1]
        sqlite["fy.to_lang"] = new_to_lang
        await _notify_and_delete(
            message, f"翻译目标语言已设置为: <b>{html.escape(new_to_lang)}</b>"
        )
        return

    target_lang = sqlite.get("fy.to_lang", "en")

    if args:
        text = " ".join(args).strip()
        translated_text, error = await translate_ai(text, target_lang)
        if translated_text:
            await message.edit(f"<blockquote>{html.escape(translated_text)}</blockquote>", parse_mode='html')
        else:
            await message.edit(
                f"❌ <b>翻译失败</b>: <code>{html.escape(error or '未知错误')}</code>",
                parse_mode='html',
            )
        return

    if _is_real_reply(message):
        reply = await message.get_reply_message()
        reply_text = (reply.raw_text or "").strip() if reply and not reply.sticker else ""
        if not reply_text:
            await message.edit("ℹ️ 回复的消息没有可翻译的文字，自动翻译设置未改变。")
            return
        translated_text, error = await translate_ai(reply_text, "zh-CN")
        if translated_text:
            await message.edit(f"<blockquote>{html.escape(translated_text)}</blockquote>", parse_mode='html')
        else:
            await message.edit(
                f"❌ <b>翻译失败</b>: <code>{html.escape(error or '未知错误')}</code>",
                parse_mode='html',
            )
        return

    # 单独聊天/话题翻译开关
    enabled = not _is_enabled(chat_id, topic_id)
    _set_enabled(chat_id, topic_id, enabled)
    action = "开启" if enabled else "关闭"
    scope = "此话题" if topic_id else "此聊天"
    await _notify_and_delete(message, f"已在{scope}中 <b>{action}</b> 自动翻译。")


def _utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


_AUTO_DEBOUNCE = 0.65
_AUTO_MAX_PENDING = 64
_AUTO_CACHE_SIZE = 512
_auto_tasks = {}
_auto_generated = OrderedDict()
_auto_seen = OrderedDict()
_auto_ignored = OrderedDict()
_auto_slots = asyncio.Semaphore(4)


def _remember(cache, key, value):
    cache[key] = value
    cache.move_to_end(key)
    if len(cache) > _AUTO_CACHE_SIZE:
        cache.popitem(last=False)


def _snapshot(message):
    return message.raw_text or "", message.edit_date, tuple(message.entities or ())


def _auto_candidate(message, account_id):
    return bool(message and message.out and message.sender_id == account_id
                and message.fwd_from is None)


def _without_old_translation(key, text, entities):
    """只去掉明确属于本插件、完整保留在末尾的旧译文。"""
    generated = _auto_generated.get(key)
    if not generated:
        return text, entities
    _, old_translation = generated
    if not old_translation:
        return text, entities
    suffix = "\n\n" + old_translation
    if not text.endswith(suffix):
        return text, entities
    original = text[:-len(suffix)]
    boundary = _utf16_length(original)
    quote_offset = boundary + 2
    quote_size = _utf16_length(old_translation)
    if not any(isinstance(e, MessageEntityBlockquote)
               and e.offset == quote_offset and e.length == quote_size for e in entities):
        return text, entities
    # 用户的格式跨过分界时不猜测其意图。
    if any(e.offset < boundary < e.offset + e.length for e in entities):
        return text, entities
    return original, tuple(e for e in entities if e.offset + e.length <= boundary)


async def _translate_latest(message, key):
    chat_id, message_id = key
    try:
        me = await message.client.get_me()
        if not me or not _auto_candidate(message, me.id):
            return
        # 一次任务至多发起四次请求；同一条消息在原请求完成前不并发扣费。
        for _ in range(4):
            await asyncio.sleep(_AUTO_DEBOUNCE)
            async with _auto_slots:
                latest = await message.client.get_messages(chat_id, ids=message_id)
                if not _auto_candidate(latest, me.id) or key in _auto_ignored:
                    return
                topic_id = _topic_id(latest)
                if not _is_enabled(chat_id, topic_id):
                    return
                revision = _snapshot(latest)
                text, _, entities = revision
                generated = _auto_generated.get(key)
                if generated and text == generated[0]:
                    return
                if _auto_seen.get(key) == revision:
                    return
                original, original_entities = _without_old_translation(key, text, entities)
                if not original.strip() or original.startswith(("-", ",", "，", "/")):
                    return
                target = sqlite.get("fy.to_lang", "en")
                translated, error = await translate_ai(original, target)
                current = await message.client.get_messages(chat_id, ids=message_id)
                if not _auto_candidate(current, me.id) or key in _auto_ignored:
                    return
                if not _is_enabled(chat_id, _topic_id(current)):
                    return
                if _snapshot(current) != revision or sqlite.get("fy.to_lang", "en") != target:
                    continue  # 有新版时丢弃旧结果，下一轮读取目前版本。
                _remember(_auto_seen, key, revision)
                if error:
                    logs.error("fy: 自动翻译失败，未修改原消息")
                    return
                if not translated or translated.strip().casefold() == original.strip().casefold():
                    if original != text:
                        _remember(_auto_generated, key, (original, ""))
                        await current.edit(original, formatting_entities=list(original_entities))
                        continue  # 复核清理旧译文期间用户是否再次编辑。
                    return

                prefix = original + "\n\n"
                body = prefix + translated
                formatting = list(original_entities) + [
                    MessageEntityBlockquote(offset=_utf16_length(prefix), length=_utf16_length(translated)),
                ]
                _remember(_auto_generated, key, (body, translated))
                await current.edit(body, formatting_entities=formatting)
                # 请求期间若收到编辑事件，任务仍保持唯一；下一轮复核服务端。
    except Exception as exc:
        logs.error(f"fy: 自动翻译未能完成 ({type(exc).__name__})")


@Hook.reload_preprocessor()
@Hook.on_shutdown()
async def _stop_auto_tasks():
    tasks = list(_auto_tasks.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _auto_tasks.clear()


@listener(outgoing=True)
async def auto_translate_listener(message: Message):
    """接收本人新消息和编辑；由同一任务合并短时间内对一条消息的更改。"""
    if not message.out or not message.sender_id or message.fwd_from is not None or not message.chat_id:
        return
    key = (message.chat_id, message.id)
    text = message.raw_text or ""
    if text.startswith(("-", ",", "，", "/")):
        _remember(_auto_ignored, key, True)
        return
    generated = _auto_generated.get(key)
    active = _auto_tasks.get(key)
    if (not text.strip() or key in _auto_ignored or (active is not None and not active.done())
            or len(_auto_tasks) >= _AUTO_MAX_PENDING
            or (generated and text == generated[0])
            or _auto_seen.get(key) == _snapshot(message)
            or not _is_enabled(message.chat_id, _topic_id(message))):
        return
    task = asyncio.create_task(_translate_latest(message, key))
    _auto_tasks[key] = task
    task.add_done_callback(lambda done: _auto_tasks.pop(key, None)
                           if _auto_tasks.get(key) is done else None)
