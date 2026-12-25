# -*- coding: utf-8 -*-
"""MiMo-V2.5-TTS 文本转语音插件

基于小米 MiMo 官方 OpenAI 兼容接口的语音合成。
官方文档: https://mimo.mi.com/docs/zh-CN/quick-start/usage-guide/audio/speech-synthesis-v2.5
"""
import base64
import html
import logging
import os
import re
import tempfile

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.services import sqlite
from pagermaid.utils import pip_install, alias_command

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

logger = logging.getLogger(__name__)

# 预置音色表（仅 mimo-v2.5-tts 模型支持预置音色）
PRESET_VOICES = {
    "mimo_default": "MiMo 默认（随集群）",
    "冰糖": "中文 / 女",
    "茉莉": "中文 / 女",
    "苏打": "中文 / 男",
    "白桦": "中文 / 男",
    "Mia": "英文 / 女",
    "Chloe": "英文 / 女",
    "Milo": "英文 / 男",
    "Dean": "英文 / 男",
}

DEFAULT_CONFIG = {
    "api_key": "",
    "base_url": "https://api.xiaomimimo.com/v1",
    "voice": "冰糖",
    "style": "",
    "format": "mp3",
}

DEFAULT_BASE_URL = "https://api.xiaomimimo.com/v1"
SUPPORTED_FORMATS = {"mp3", "wav"}
MAX_TEXT_LEN = 4000
REQUEST_TIMEOUT = 120
# 仅含风格/音频标签（如 (萝莉音)、(开心 温柔)、[笑]）的整条消息
_TAG_ONLY = re.compile(r'^\s*(?:[\(（\[【].+?[\)）\]】]\s*)+$', re.DOTALL)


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


def config_check() -> dict:
    """读取配置，不存在则写入默认值。"""
    config = sqlite.get("mimotts")
    if not isinstance(config, dict):
        sqlite["mimotts"] = DEFAULT_CONFIG.copy()
        return DEFAULT_CONFIG.copy()
    merged = DEFAULT_CONFIG.copy()
    merged.update(config)
    return merged


def config_set(key: str, value) -> dict:
    """设置单个配置项并返回最新配置。"""
    config = config_check()
    config[key] = value
    sqlite["mimotts"] = config
    return config


def _censor(text: str) -> str:
    """隐藏 API Key 中间部分。"""
    if not text:
        return "未设置"
    if len(text) <= 10:
        return "*" * len(text)
    return text[:4] + "*" * (len(text) - 8) + text[-4:]


async def _synthesize(message: Message, config: dict, text: str) -> str | None:
    """调用 MiMo TTS 接口，成功返回临时音频文件路径，失败返回 None。"""
    api_key = config.get("api_key", "").strip()
    if not api_key:
        await message.edit(
            f"❌ 未设置 MiMo API Key。\n使用 <code>-{html.escape(alias_command('mitts'))} setkey &lt;key&gt;</code> 设置，"
            "在 https://platform.xiaomimimo.com/console 获取。",
            parse_mode="html",
        )
        return None

    base_url = (config.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
    voice = config.get("voice") or "冰糖"
    style = (config.get("style") or "").strip()
    fmt = config.get("format") or "mp3"
    if fmt not in SUPPORTED_FORMATS:
        fmt = "mp3"

    # 待合成文本放 assistant，自然语言风格指令放 user
    messages = []
    if style:
        messages.append({"role": "user", "content": style})
    messages.append({"role": "assistant", "content": text})

    payload = {
        "model": "mimo-v2.5-tts",
        "messages": messages,
        "audio": {"format": fmt, "voice": voice},
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            resp = await client.post(
                f"{base_url}/chat/completions", headers=headers, json=payload
            )
    except Exception as e:
        logger.error(f"MiMo TTS 请求失败: {e}", exc_info=True)
        await message.edit(
            f"❌ 请求失败: <code>{html.escape(type(e).__name__)}</code>\n<code>{html.escape(str(e))}</code>",
            parse_mode="html",
        )
        return None

    if resp.status_code != 200:
        preview = resp.text[:500] if resp.text else ""
        logger.error(f"MiMo TTS HTTP {resp.status_code}: {preview}")
        await message.edit(
            f"❌ 接口返回 <code>{resp.status_code}</code>\n<pre><code>{html.escape(preview)}</code></pre>",
            parse_mode="html",
        )
        return None

    try:
        data = resp.json()
    except Exception:
        await message.edit(
            f"❌ 返回非 JSON 内容:\n<pre><code>{html.escape(resp.text[:500])}</code></pre>",
            parse_mode="html",
        )
        return None

    choices = data.get("choices") or []
    audio = (((choices[0] or {}).get("message")) or {}).get("audio") or {}
    b64 = audio.get("data")
    if not b64:
        await message.edit(
            "❌ 未在返回中找到音频数据。\n<pre><code>"
            f"{html.escape(str(data)[:500])}</code></pre>",
            parse_mode="html",
        )
        return None

    try:
        audio_bytes = base64.b64decode(b64)
    except Exception as e:
        await message.edit(f"❌ 音频解码失败: <code>{html.escape(str(e))}</code>", parse_mode="html")
        return None

    if not audio_bytes:
        await message.edit("❌ 解码后音频为空。", parse_mode="html")
        return None

    tmp = tempfile.NamedTemporaryFile(suffix=f".{fmt}", delete=False)
    tmp.write(audio_bytes)
    tmp.close()
    return tmp.name


@listener(
    command="mitts",
    description=(
        "用小米 MiMo 朗读文字。首次使用请先在收藏夹设置 API 密钥。\n\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} [文字]`：朗读输入文字；回复文字消息时可不填，也可只写风格标签\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} setkey <密钥>`：设置 MiMo API 密钥\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} setbase <接口地址>`：设置接口地址，默认使用官方接口\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} list`：列出预置音色\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} setvoice <音色>`：选择预置音色\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} setstyle <风格指令>`：设置之后朗读时使用的风格\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} clrstyle`：清除已设置的风格\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} setfmt <格式>`：选择 mp3 或 wav\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} status`：查看当前配置\n"
        f"`{_HELP_PREFIX}{alias_command('mitts')} reset`：恢复默认配置"
    ),
    is_plugin=True,
    parameters="[文字或子命令]",
)
async def mitts(msg: Message):
    """mitts 主函数"""
    opt = " ".join(msg.parameter).strip()
    replied_msg = await msg.get_reply_message() if _is_real_reply(msg) else None

    # 设置 API Key
    if opt.startswith("setkey "):
        key = opt.split(" ", 1)[1].strip()
        if not key:
            return await msg.edit("❌ Key 不能为空。", parse_mode="html")
        config_set("api_key", key)
        await msg.edit(f"✅ MiMo API Key 已设置: <code>{_censor(key)}</code>", parse_mode="html")

    # 设置 base_url
    elif opt.startswith("setbase "):
        url = opt.split(" ", 1)[1].strip()
        if not url:
            return await msg.edit("❌ 地址不能为空。", parse_mode="html")
        config_set("base_url", url)
        await msg.edit(f"✅ 接口地址已设置: <code>{html.escape(url)}</code>", parse_mode="html")

    # 设置音色
    elif opt.startswith("setvoice "):
        voice = opt.split(" ", 1)[1].strip()
        if voice not in PRESET_VOICES:
            valid = " / ".join(f"<code>{v}</code>" for v in PRESET_VOICES)
            return await msg.edit(
                f"❌ 无效音色: <code>{html.escape(voice)}</code>\n可用音色: {valid}",
                parse_mode="html",
            )
        config_set("voice", voice)
        await msg.edit(
            f"✅ 音色已设置: <code>{html.escape(voice)}</code> ({PRESET_VOICES[voice]})",
            parse_mode="html",
        )

    # 设置风格指令
    elif opt.startswith("setstyle "):
        style = opt.split(" ", 1)[1].strip()
        if not style:
            return await msg.edit("❌ 风格指令不能为空。", parse_mode="html")
        config_set("style", style)
        await msg.edit(
            f"✅ 风格指令已设置:\n<code>{html.escape(style)}</code>", parse_mode="html"
        )

    # 清除风格指令
    elif opt == "clrstyle":
        config_set("style", "")
        await msg.edit("✅ 风格指令已清除。", parse_mode="html")

    # 设置音频格式
    elif opt.startswith("setfmt "):
        fmt = opt.split(" ", 1)[1].strip().lower()
        if fmt not in SUPPORTED_FORMATS:
            return await msg.edit(
                f"❌ 不支持的格式: <code>{html.escape(fmt)}</code>，可选: <code>mp3</code> / <code>wav</code>",
                parse_mode="html",
            )
        config_set("format", fmt)
        await msg.edit(f"✅ 音频格式已设置: <code>{fmt}</code>", parse_mode="html")

    # 列出预置音色
    elif opt == "list":
        lines = ["<b>预置音色列表</b>（mimo-v2.5-tts）\n"]
        for vid, desc in PRESET_VOICES.items():
            lines.append(f"<code>{html.escape(vid)}</code> - {desc}")
        await msg.edit("\n".join(lines), parse_mode="html")

    # 查看配置
    elif opt == "status":
        config = config_check()
        voice = config.get("voice") or "冰糖"
        voice_desc = PRESET_VOICES.get(voice, "自定义")
        style = config.get("style") or "（无）"
        lines = [
            "<b>MiMo TTS 配置</b>\n",
            f"<b>· 接口地址:</b> <code>{html.escape(config.get('base_url') or DEFAULT_BASE_URL)}</code>",
            f"<b>· API Key:</b> <code>{_censor(config.get('api_key', ''))}</code>",
            f"<b>· 音色:</b> <code>{html.escape(voice)}</code> ({voice_desc})",
            f"<b>· 音频格式:</b> <code>{config.get('format') or 'mp3'}</code>",
            f"<b>· 风格指令:</b> <code>{html.escape(style)}</code>",
        ]
        await msg.edit("\n".join(lines), parse_mode="html")

    # 重置
    elif opt == "reset":
        sqlite["mimotts"] = DEFAULT_CONFIG.copy()
        await msg.edit("✅ 配置已重置为默认值。", parse_mode="html")

    # 合成语音
    else:
        if opt and _TAG_ONLY.match(opt):
            # 命令仅为标签：自动前置到被回复消息文本
            if replied_msg and replied_msg.text:
                text = opt.strip() + replied_msg.text
            else:
                return await msg.edit(
                    f"❌ 仅填写标签时，需回复一条消息以朗读其内容。\n帮助：<code>-{html.escape(alias_command('help'))} {html.escape(alias_command('mitts'))}</code>",
                    parse_mode="html",
                )
        else:
            text = ""
            if opt:
                text = opt
            elif replied_msg and replied_msg.text:
                text = replied_msg.text

            if not text:
                return await msg.edit(
                    f"❌ 请提供要朗读的文字，或回复一条消息。\n帮助：<code>-{html.escape(alias_command('help'))} {html.escape(alias_command('mitts'))}</code>",
                    parse_mode="html",
                )

        if len(text) > MAX_TEXT_LEN:
            return await msg.edit(
                f"❌ 文本过长（{len(text)} 字），上限 {MAX_TEXT_LEN} 字。", parse_mode="html"
            )

        config = config_check()
        await msg.edit("⏳ 正在生成语音…")

        tmp_path = await _synthesize(msg, config, text)
        if not tmp_path:
            return

        try:
            reply_to_id = replied_msg.id if replied_msg else _topic_id(msg)
            await msg.client.send_file(
                msg.chat_id, file=tmp_path, voice_note=True, reply_to=reply_to_id
            )
            await msg.delete()
        except Exception as e:
            logger.error(f"发送语音失败: {e}", exc_info=True)
            await msg.edit(
                f"❌ 发送语音失败: <code>{html.escape(repr(e))}</code>", parse_mode="html"
            )
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
