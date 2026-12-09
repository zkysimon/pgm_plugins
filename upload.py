# -*- coding: utf-8 -*-
import json
import asyncio
import contextlib
import html
import re
from typing import List, Dict, Optional, Tuple
from pathlib import Path
from io import BytesIO
from datetime import datetime

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.services import sqlite

# --- 配置 ---
PLUGIN_INSTALL_DIR = Path(__file__).parent
PLUGIN_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
NAME_SEPARATOR_RE = re.compile(r"[,，、\s]+")
MAX_DETAIL_ITEMS = 20

USAGE_TEXT = (
    "❌ <b>参数错误</b>\n"
    "用法: <code>-upload &lt;插件名&gt; [插件名 ...]</code>\n"
    "　　　<code>-upload remove &lt;插件名&gt; [插件名 ...]</code>\n"
    "多个插件名可用空格、逗号或顿号分隔。"
)

# --- 辅助函数 ---

def load_channels_for_upload() -> List[Dict]:
    """从数据库读取频道源列表"""
    try:
        channels = json.loads(sqlite.get("yum.channels", "[]"))
    except (json.JSONDecodeError, TypeError):
        return []
    return channels if isinstance(channels, list) else []


def normalize_plugin_name(name: str) -> str:
    """限制为合法模块名，避免上传出 yum 无法安全处理的条目。"""
    normalized = (name or "").strip()
    if not PLUGIN_NAME_RE.fullmatch(normalized):
        raise ValueError("插件名不合法，仅允许字母、数字和下划线，且必须以字母或下划线开头。")
    return normalized


def parse_plugin_names(args: List[str]) -> List[str]:
    """把命令参数拆成插件名列表，支持空格、逗号、顿号分隔并按出现顺序去重。"""
    names: List[str] = []
    seen = set()
    for arg in args:
        for part in NAME_SEPARATOR_RE.split(arg):
            part = part.strip()
            if not part:
                continue
            key = part.lower()
            if key in seen:
                continue
            seen.add(key)
            names.append(part)
    return names


def format_items(items: List[str], total: Optional[int] = None) -> str:
    """拼接消息条目，超出上限时折叠，避免单条消息超过 Telegram 长度限制。"""
    total = len(items) if total is None else total
    shown = items[:MAX_DETAIL_ITEMS]
    if total > len(shown):
        shown.append(f"• … 等共 {total} 个")
    return "\n".join(shown)


def format_name_list(names: List[str]) -> str:
    """把插件名列表格式化为消息条目。"""
    return format_items([f"• <code>{html.escape(name)}</code>" for name in names])


def find_manifest_index(manifest: List[Dict], plugin_name: str) -> int:
    """在清单中查找插件条目下标，未找到返回 -1。"""
    for i, plugin in enumerate(manifest):
        if plugin.get("name", "").lower() == plugin_name.lower():
            return i
    return -1


def validate_manifest_item(item: Dict) -> Dict:
    """校验已有清单条目，避免把坏数据继续写回。"""
    if not isinstance(item, dict):
        raise ValueError("清单条目必须是对象。")
    name = normalize_plugin_name(str(item.get("name", "")))
    if "message_id" not in item:
        raise ValueError(f"清单条目 {name} 缺少 'message_id'。")
    try:
        message_id = int(item["message_id"])
    except (TypeError, ValueError):
        raise ValueError(f"清单条目 {name} 的 'message_id' 必须是整数。")
    return {
        "name": name,
        "message_id": message_id,
        "version": str(item.get("version", "0")).strip() or "0",
        "des": str(item.get("des", "")).strip(),
    }

async def find_and_get_manifest(client, channel_entity) -> Tuple[Optional[List[Dict]], Optional[object]]:
    """在频道中查找、解析并返回 list.json 内容和消息对象。
    返回值:
        (list, msg)  - 成功找到并解析
        (None, None) - 频道中没有 list.json
        (None, msg)  - 找到了 list.json 但格式错误
    """
    async for msg in client.iter_messages(channel_entity, limit=200):
        if msg.file and msg.file.name and msg.file.name.lower() == 'list.json':
            if msg.file.size and msg.file.size > 1024 * 1024:
                return None, msg
            buffer = await msg.download_media(file=bytes)
            if not buffer:
                return None, msg
            try:
                payload = json.loads(buffer.decode('utf-8'))
                manifest_list = payload.get("list", [])
                if not isinstance(manifest_list, list):
                    return None, msg
                manifest_list = [validate_manifest_item(item) for item in manifest_list]
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError, AttributeError, TypeError):
                return None, msg
            return manifest_list, msg
    return None, None


async def send_manifest(client, channel_entity, manifest: List[Dict]):
    """上传新的 list.json，返回发送后的消息对象。"""
    content = json.dumps({"list": manifest}, indent=2, ensure_ascii=False)
    buffer = BytesIO(content.encode('utf-8'))
    buffer.name = "list.json"
    return await client.send_file(
        channel_entity,
        file=buffer,
        caption=f"插件清单更新于 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    )


def extract_plugin_description(content: str) -> str:
    """从插件文件内容中仅提取描述的第一行，兼容单/双/三引号。"""
    des_match = re.search(
        r'description\s*=\s*(?:"""([\s\S]*?)"""|\'\'\'([\s\S]*?)\'\'\'|"([^"\n]*)"|\'([^\'\n]*)\')',
        content,
    )
    if not des_match:
        return "无描述"
    raw = next((group for group in des_match.groups() if group), "")
    first_line = raw.strip().splitlines()[0].strip() if raw.strip() else ""
    return first_line or "无描述"

def increment_version(version_str: str) -> str:
    """将版本号的最后一位 +1"""
    if not version_str:
        return "1.0"
    parts = version_str.split('.')
    try:
        parts[-1] = str(int(parts[-1]) + 1)
        return ".".join(parts)
    except (ValueError, IndexError):
        return "1.0"

# --- 主监听器 ---

@listener(
    command="upload",
    description="上传或下架默认 yum 源频道中的插件，并自动维护 list.json，支持一次操作多个插件。",
    parameters="<插件名> [插件名 ...] | remove <插件名> [插件名 ...]"
)
async def yum_upload(message: Message):
    if not message.parameter:
        return await message.edit(USAGE_TEXT, parse_mode='html')

    args = list(message.parameter)
    action = "upload"
    if args[0].lower() in {"remove", "del", "delete"}:
        action = "remove"
        args = args[1:]

    raw_names = parse_plugin_names(args)
    if not raw_names:
        return await message.edit(USAGE_TEXT, parse_mode='html')

    plugin_names: List[str] = []
    invalid_names: List[Tuple[str, str]] = []
    for raw_name in raw_names:
        try:
            plugin_names.append(normalize_plugin_name(raw_name))
        except ValueError as e:
            invalid_names.append((raw_name, str(e)))
    if invalid_names:
        detail = "\n".join(
            f"• <code>{html.escape(name)}</code>: {html.escape(reason)}"
            for name, reason in invalid_names
        )
        return await message.edit(f"❌ <b>参数错误:</b>\n{detail}", parse_mode='html')

    channels = load_channels_for_upload()
    if not channels:
        return await message.edit("❌ 未设置任何插件源，请先使用 <code>-yum set</code> 添加。", parse_mode='html')

    target_channel_info = channels[0] # 自动选择第一个源

    try:
        client = message.client
        channel_entity = await client.get_entity(target_channel_info['id'])

        manifest, old_manifest_msg = await find_and_get_manifest(client, channel_entity)
        if manifest is None and old_manifest_msg is not None:
            return await message.edit(
                "❌ 源频道中的 <code>list.json</code> 文件格式错误或超过 1MB，无法更新。",
                parse_mode='html',
            )
        if manifest is None:
            manifest = []

        channel_name = html.escape(target_channel_info.get('name', '未知'))
        channel_link = target_channel_info.get('link')
        if channel_link:
            channel_display = f'<a href="{html.escape(channel_link)}">{channel_name}</a>'
        else:
            channel_display = f"<b>{channel_name}</b>"

        if action == "remove":
            await message.edit(
                f"⏳ 准备从默认源 {channel_display} 下架 {len(plugin_names)} 个插件...",
                parse_mode='html',
                link_preview=False
            )

            removed: List[str] = []
            removed_message_ids: List[int] = []
            missing: List[str] = []
            for plugin_name in plugin_names:
                found_index = find_manifest_index(manifest, plugin_name)
                if found_index == -1:
                    missing.append(plugin_name)
                    continue
                found_entry = manifest.pop(found_index)
                removed.append(plugin_name)
                with contextlib.suppress(TypeError, ValueError):
                    removed_message_ids.append(int(found_entry["message_id"]))

            if not removed:
                return await message.edit(
                    "❌ 默认源中不存在以下插件：\n" + format_name_list(missing),
                    parse_mode='html'
                )

            await send_manifest(client, channel_entity, manifest)

            # 新清单发送成功后再清理旧文件，避免发送失败后源里缺文件
            if removed_message_ids:
                with contextlib.suppress(Exception):
                    await client.delete_messages(channel_entity, removed_message_ids)

            if old_manifest_msg:
                with contextlib.suppress(Exception):
                    await old_manifest_msg.delete()

            final_text = (
                f"✅ <b>下架成功！</b>\n\n"
                f"• <b>插件:</b>\n{format_name_list(removed)}\n"
                f"• <b>源:</b> {channel_display}\n"
                f"• <b>状态:</b> 已从频道插件列表移除"
            )
            if missing:
                final_text += f"\n\n⚠️ <b>未找到:</b>\n{format_name_list(missing)}"
            return await message.edit(final_text, parse_mode='html', link_preview=False)

        missing_files = [
            plugin_name for plugin_name in plugin_names
            if not (PLUGIN_INSTALL_DIR / f"{plugin_name}.py").exists()
        ]
        if missing_files:
            return await message.edit(
                "❌ 未在 <code>plugins/</code> 目录下找到：\n" + format_name_list(missing_files),
                parse_mode='html'
            )

        await message.edit(
            f"⏳ 准备上传 {len(plugin_names)} 个插件到默认源 {channel_display}...",
            parse_mode='html',
            link_preview=False
        )

        succeeded: List[Tuple[str, str, str]] = []
        failed: List[Tuple[str, str]] = []
        old_plugin_message_ids: List[int] = []

        for index, plugin_name in enumerate(plugin_names, 1):
            local_plugin_path = PLUGIN_INSTALL_DIR / f"{plugin_name}.py"
            try:
                plugin_content = local_plugin_path.read_text(encoding='utf-8')
                description = extract_plugin_description(plugin_content)
                uploaded_msg = await client.send_file(
                    channel_entity,
                    file=local_plugin_path,
                    caption=(
                        f"<b>插件:</b> <code>{html.escape(plugin_name)}.py</code>\n"
                        f"<b>功能:</b> {html.escape(description)}"
                    ),
                    parse_mode="html",
                )
            except Exception as e:
                failed.append((plugin_name, repr(e)))
                continue

            old_version = "0.9"
            old_plugin_message_id = None
            found_index = find_manifest_index(manifest, plugin_name)
            if found_index != -1:
                old_version = manifest[found_index].get("version", "0.9")
                old_plugin_message_id = manifest[found_index].get("message_id")

            new_version = increment_version(old_version)
            new_plugin_entry = {
                "name": plugin_name, "version": new_version,
                "des": description, "message_id": uploaded_msg.id
            }

            if found_index != -1:
                manifest[found_index] = new_plugin_entry
            else:
                manifest.append(new_plugin_entry)

            if old_plugin_message_id:
                with contextlib.suppress(TypeError, ValueError):
                    old_plugin_message_ids.append(int(old_plugin_message_id))
            succeeded.append((plugin_name, old_version, new_version))

            if len(plugin_names) > 1 and index < len(plugin_names):
                with contextlib.suppress(Exception):
                    await message.edit(
                        f"⏳ 正在上传 {index}/{len(plugin_names)}：<code>{html.escape(plugin_name)}</code> ...",
                        parse_mode='html',
                        link_preview=False
                    )
            await asyncio.sleep(1)

        if not succeeded:
            detail = "\n".join(
                f"• <code>{html.escape(name)}</code>: {html.escape(reason)}"
                for name, reason in failed
            )
            return await message.edit(f"❌ <b>全部上传失败:</b>\n{detail}", parse_mode='html')

        # 整批只写一次清单，避免逐个插件重复上传 list.json
        await send_manifest(client, channel_entity, manifest)

        # 新清单发送成功后再清理旧文件和旧清单，避免中途失败导致源不可用
        if old_plugin_message_ids:
            with contextlib.suppress(Exception):
                await client.delete_messages(channel_entity, old_plugin_message_ids)

        if old_manifest_msg:
            with contextlib.suppress(Exception):
                await old_manifest_msg.delete()

        result_lines = format_items([
            f"• <code>{html.escape(name)}</code> → v{html.escape(new_version)} (从 {html.escape(old_version)} 递增)"
            for name, old_version, new_version in succeeded
        ], total=len(succeeded))
        install_commands = format_items([
            f"-yum install {html.escape(name)}" for name, _, _ in succeeded
        ], total=len(succeeded))

        final_text = (
            f"✅ <b>发布成功！</b> ({len(succeeded)}/{len(plugin_names)})\n\n"
            f"{result_lines}\n\n"
            f"• <b>源:</b> {channel_display}\n\n"
            f"<b>安装命令:</b>\n"
            f"<code>{install_commands}</code>"
        )
        if failed:
            detail = "\n".join(
                f"• <code>{html.escape(name)}</code>: {html.escape(reason)}"
                for name, reason in failed
            )
            final_text += f"\n\n⚠️ <b>以下插件上传失败:</b>\n{detail}"
        await message.edit(final_text, parse_mode='html', link_preview=False)

    except Exception as e:
        await message.edit(f"❌ <b>上传失败:</b>\n<code>{html.escape(repr(e))}</code>", parse_mode='html')
