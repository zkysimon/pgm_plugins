# -*- coding: utf-8 -*-
import json
import asyncio
import html
from json.decoder import JSONDecodeError

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.services import sqlite
from pagermaid.utils import logs, pip_install, alias_command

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

    choices = data.get("choices") or []
    if not choices:
        return None, "接口未返回任何结果。"
    content = (choices[0].get("message") or {}).get("content")
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    result = _clean_output(content or "")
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


@listener(command="fy",
          description=(
              "翻译输入的文字；回复消息后不带参数可译成中文。"
              "既无参数也无回复时，切换当前聊天或话题的自动翻译。\n\n"
              f"`-{alias_command('fy')} all &lt;on|off&gt;`：开关全局翻译（单独设置优先）\n"
              f"`-{alias_command('fy')} set <语言代码>`：设置目标语言，例如 en、ja、zh-CN\n"
              f"`-{alias_command('fy')} model [模型名|reset]`：查看、设置或重置翻译模型\n"
              f"`-{alias_command('fy')} status`：查看配置"
          ),
          parameters="[文字或子命令]")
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

    reply = await message.get_reply_message() if _is_real_reply(message) else None
    reply_text = reply.text.strip() if reply and reply.text and not reply.sticker else ""
    if reply_text:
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


@listener(outgoing=True, ignore_edited=True)
async def auto_translate_listener(message: Message):
    """监听所有发出的消息，并根据设置进行翻译。"""
    if not message.text or message.text.startswith(("-", ",", "，", "/")):
        return

    if not _is_enabled(message.chat_id, _topic_id(message)):
        return

    target_lang = sqlite.get("fy.to_lang", "en")

    translated_text, error = await translate_ai(message.text, target_lang)
    if error:
        logs.error(f"fy: 自动翻译失败: {error}")
        return

    if translated_text and translated_text.strip().lower() != message.text.strip().lower():
        original_text_safe = html.escape(message.text)
        translated_text_safe = html.escape(translated_text)
        new_text = f"{original_text_safe}\n\n<blockquote>{translated_text_safe}</blockquote>"
        await message.edit(new_text, parse_mode='html')
