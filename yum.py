# -*- coding: utf-8 -*-
import base64
import copy
import json
import html
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.utils import safe_remove, alias_command
from pagermaid.common.reload import reload_all
from pagermaid.services import sqlite


# --- 配置 ---
PLUGIN_INSTALL_DIR = Path(__file__).parent
INSTALLED_PLUGINS_FILE = PLUGIN_INSTALL_DIR / "yum.json"
PLUGIN_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# --- 数据库管理 ---

def load_channels() -> List[Dict]:
    """从数据库读取频道源列表"""
    return json.loads(sqlite.get("yum.channels", "[]"))


def save_channels(channels: List[Dict]):
    """将频道源列表存入数据库"""
    sqlite["yum.channels"] = json.dumps(channels)


def load_installed_plugins() -> Dict[str, Dict]:
    """读取本地已安装插件数据库"""
    if not INSTALLED_PLUGINS_FILE.exists():
        return {}
    try:
        return json.loads(INSTALLED_PLUGINS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_installed_plugins(plugins: Dict[str, Dict]):
    """保存本地已安装插件数据库"""
    atomic_write_text(INSTALLED_PLUGINS_FILE, json.dumps(plugins, ensure_ascii=False, indent=2))


def atomic_write_text(path: Path, content: str):
    """原子写入文本文件，避免写到一半留下损坏内容。"""
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)


def is_safe_plugin_name(name: str) -> bool:
    """仅允许合法的 Python 模块名，防止路径穿越。"""
    return bool(PLUGIN_NAME_RE.fullmatch(name))


def normalize_plugin_name(name: str) -> str:
    """标准化插件名，并拒绝危险或非法文件名。"""
    normalized = (name or "").strip()
    if not is_safe_plugin_name(normalized):
        raise ValueError("插件名不合法，仅允许字母、数字和下划线，且必须以字母或下划线开头。")
    return normalized


def get_plugin_path(plugin_name: str) -> Path:
    """根据已校验的插件名构造安全路径。"""
    return PLUGIN_INSTALL_DIR / f"{plugin_name}.py"


def validate_channel_entry(entry: Dict) -> Dict:
    """校验并规范化频道源条目。"""
    if not isinstance(entry, dict):
        raise ValueError("频道源条目必须是对象。")
    if "id" not in entry or "name" not in entry:
        raise ValueError("频道源条目缺少 'id' 或 'name'。")

    try:
        channel_id = int(entry["id"])
    except (TypeError, ValueError):
        raise ValueError("频道源的 'id' 必须是整数。")

    name = str(entry["name"]).strip()
    if not name:
        raise ValueError("频道源的 'name' 不能为空。")

    normalized = {"id": channel_id, "name": name}
    link = entry.get("link")
    if link is not None:
        link = str(link).strip()
        if link:
            normalized["link"] = link
    return normalized


def validate_manifest_item(item: Dict) -> Dict:
    """校验并规范化单个插件清单条目。"""
    if not isinstance(item, dict):
        raise ValueError("清单条目必须是对象。")

    name = normalize_plugin_name(str(item.get("name", "")))
    if "message_id" not in item:
        raise ValueError(f"清单条目 {name} 缺少 'message_id'。")

    try:
        message_id = int(item["message_id"])
    except (TypeError, ValueError):
        raise ValueError(f"清单条目 {name} 的 'message_id' 必须是整数。")

    normalized = {
        "name": name,
        "message_id": message_id,
        "version": str(item.get("version", "0")).strip() or "0",
        "des": str(item.get("des", "")).strip(),
    }
    return normalized


def version_tuple(v: str) -> Tuple:
    """将版本字符串转换为可比较的元组"""
    parts = re.findall(r"\d+", str(v).lower().lstrip("v"))
    return tuple(int(part) for part in parts) if parts else (0,)


async def find_and_parse_manifest(client, channel_entity) -> Optional[List[Dict]]:
    """在频道中查找并解析 list.json 清单"""
    async for msg in client.iter_messages(channel_entity, limit=200):
        if msg.file and msg.file.name and msg.file.name.lower() == 'list.json':
            buffer = await msg.download_media(file=bytes)
            manifest = json.loads(buffer.decode('utf-8'))
            if "list" not in manifest or not isinstance(manifest["list"], list):
                raise ValueError("清单文件格式错误。")
            return [validate_manifest_item(item) for item in manifest["list"]]
    return None


async def get_channel_manifests(client, channels: List[Dict]) -> Tuple[Dict[int, List[Dict]], List[str]]:
    """一次性抓取所有源的清单，减少同一命令内的重复扫描。"""
    manifests = {}
    errors = []
    for channel in channels:
        try:
            manifests[channel["id"]] = await find_and_parse_manifest(client, channel["id"])
        except Exception as e:
            errors.append(f"{channel['name']}: {e}")
    return manifests, errors


async def download_plugin_content(client, plugin_info: Dict) -> str:
    """按清单信息下载插件文件并校验格式。"""
    plugin_message = await client.get_messages(plugin_info["source_channel_id"], ids=plugin_info["message_id"])
    if not plugin_message:
        raise ValueError("插件消息不存在或已被删除。")
    if not plugin_message.file or not plugin_message.file.name or not plugin_message.file.name.lower().endswith(".py"):
        raise ValueError("目标消息不是有效的 .py 文件。")

    try:
        return (await plugin_message.download_media(file=bytes)).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("插件文件不是有效的 UTF-8 文本。")


def apply_file_changes(changes: Dict[str, Optional[str]]) -> Dict[str, Optional[str]]:
    """应用文件改动，并返回旧内容快照以便回滚。"""
    snapshots = {}
    for plugin_name, new_content in changes.items():
        path = get_plugin_path(plugin_name)
        snapshots[plugin_name] = path.read_text(encoding="utf-8") if path.exists() else None
        if new_content is None:
            if path.exists():
                safe_remove(path)
        else:
            atomic_write_text(path, new_content)
    return snapshots


def rollback_file_changes(snapshots: Dict[str, Optional[str]]):
    """在重载失败时恢复插件文件。"""
    for plugin_name, old_content in snapshots.items():
        path = get_plugin_path(plugin_name)
        if old_content is None:
            if path.exists():
                safe_remove(path)
        else:
            atomic_write_text(path, old_content)


async def reload_with_rollback(file_changes: Dict[str, Optional[str]], installed_plugins: Dict[str, Dict]):
    """先落盘再重载，重载失败时回滚文件和元数据。"""
    old_installed_plugins = copy.deepcopy(load_installed_plugins())
    snapshots = apply_file_changes(file_changes)
    save_installed_plugins(installed_plugins)

    try:
        await reload_all()
    except Exception:
        rollback_file_changes(snapshots)
        save_installed_plugins(old_installed_plugins)
        raise


# --- 主监听器 ---

@listener(
    command="yum",
    description="频道插件管理器，支持安装、更新、卸载、搜索等。",
    parameters="<子命令> [参数]"
)
async def yum_manager(message: Message):
    parts = message.parameter or ["help"]
    cmd = parts[0].lower()
    args = parts[1:]
    client = message.client
    command = "-" + html.escape(alias_command("yum"))

    await message.edit(f"⚙️ 正在处理 <code>{command} {html.escape(cmd)}</code> 命令...", parse_mode='html')

    try:
        if cmd == "help":
            help_text = (
                "<b>PagerMaid 插件仓库管理器 (Yum)</b>\n\n"
                "<b>核心命令:</b>\n"
                f"• <code>{command} install &lt;插件名&gt;</code> - 安装或更新插件。\n"
                f"• <code>{command} update</code> - 检查并更新所有已安装插件。\n"
                f"• <code>{command} remove &lt;插件名&gt;</code> - 卸载插件。\n"
                f"• <code>{command} search &lt;关键词&gt;</code> - 搜索可用插件。\n\n"
                "<b>源管理:</b>\n"
                f"• <code>{command} set &lt;链接&gt;</code> - 添加插件源。\n"
                f"• <code>{command} list</code> - 显示所有源。\n"
                f"• <code>{command} del &lt;序号|all&gt;</code> - 删除源。\n"
                f"• <code>{command} export</code>/<code>{command} import &lt;代码&gt;</code> - 导出/导入源。"
            )
            await message.edit(help_text, parse_mode='html', link_preview=False)

        elif cmd == "set":
            if not args: return await message.edit("❌ 请提供频道链接、用户名或ID。", parse_mode='html')
            channel_input = args[0]
            lookup_entity = channel_input
            if channel_input.lstrip('-').isdigit(): lookup_entity = int(channel_input)
            try:
                entity = await client.get_entity(lookup_entity)
                channels = load_channels()
                if any(c['id'] == entity.id for c in channels):
                    return await message.edit(f"ℹ️ 频道 <b>{html.escape(entity.title)}</b> 已在源列表中。",
                                              parse_mode='html')
                manifest = await find_and_parse_manifest(client, entity)
                if manifest is None:
                    return await message.edit(
                        f"❌ <b>添加失败:</b>\n未在该频道中找到有效的 <code>list.json</code> 文件。", parse_mode='html')
                new_channel = {"id": entity.id, "name": entity.title}
                if hasattr(entity, 'username') and entity.username:
                    new_channel["link"] = f"https://t.me/{entity.username}"
                channels.append(validate_channel_entry(new_channel))
                save_channels(channels)
                await message.edit(
                    f"✅ <b>源已添加!</b>\n<b>名称:</b> {html.escape(entity.title)}\n<b>插件数:</b> {len(manifest)} 个",
                    parse_mode='html')
            except Exception as e:
                await message.edit(f"❌ <b>添加失败:</b> <code>{html.escape(str(e))}</code>", parse_mode='html')

        elif cmd == "list":
            channels = load_channels()
            if not channels: return await message.edit("ℹ️ 当前没有任何频道源。", parse_mode='html')
            text = "<b>📚 已添加的频道源:</b>\n\n"
            for i, c in enumerate(channels, 1):
                text += f"{i}. <b>{html.escape(c.get('name', '未知'))}</b> (<code>{c.get('id')}</code>)\n"
            await message.edit(text, parse_mode='html')

        elif cmd == "del":
            if not args: return await message.edit("❌ 请提供要删除的源的序号或 `all`。", parse_mode='html')
            channels = load_channels()
            if args[0].lower() == "all":
                save_channels([]);
                return await message.edit("✅ 已清空所有频道源。")
            try:
                index = int(args[0]) - 1
                if 0 <= index < len(channels):
                    removed = channels.pop(index);
                    save_channels(channels)
                    await message.edit(f"✅ 已删除源: <b>{html.escape(removed.get('name', '未知'))}</b>",
                                       parse_mode='html')
                else:
                    await message.edit("❌ 序号无效。", parse_mode='html')
            except ValueError:
                await message.edit("❌ 请输入有效的序号。", parse_mode='html')

        elif cmd == "search":
            if not args: return await message.edit("❌ 请提供搜索关键词。", parse_mode='html')
            keyword = args[0].lower()
            results = []
            channels = [validate_channel_entry(channel) for channel in load_channels()]
            manifests, manifest_errors = await get_channel_manifests(client, channels)
            for channel in channels:
                manifest = manifests.get(channel['id'])
                if manifest:
                    for plugin in manifest:
                        if keyword in plugin.get('name', '').lower() or keyword in plugin.get('des', '').lower():
                            channel_link = channel.get('link')
                            channel_name = html.escape(channel['name'])
                            channel_display = f'<a href="{html.escape(channel_link)}">{channel_name}</a>' if channel_link else channel_name
                            results.append(
                                f"• <code>{html.escape(plugin['name'])}</code> (v{plugin.get('version', '?')}) - <i>来自: {channel_display}</i>\n  {html.escape(plugin.get('des', '').splitlines()[0])}")
            if not results: return await message.edit(f"🤷‍♀️ 未找到与 <code>{html.escape(keyword)}</code> 相关的插件。",
                                                      parse_mode='html')
            text = "<b>🔍 搜索结果:</b>\n\n" + "\n\n".join(results)
            if manifest_errors:
                text += "\n\n<b>⚠️ 以下源读取失败:</b>\n" + "\n".join(f"• {html.escape(err)}" for err in manifest_errors)
            await message.edit(text, parse_mode='html', link_preview=False)

        elif cmd == "install":
            if not args: return await message.edit("❌ 请提供要安装的插件名。", parse_mode='html')
            try:
                plugin_name_to_install = normalize_plugin_name(args[0])
            except ValueError as e:
                return await message.edit(f"❌ <b>安装失败:</b> <code>{html.escape(str(e))}</code>", parse_mode='html')
            candidate_plugin = None
            channels = [validate_channel_entry(channel) for channel in load_channels()]
            manifests, manifest_errors = await get_channel_manifests(client, channels)
            for channel in channels:
                manifest = manifests.get(channel['id'])
                if manifest:
                    for p_info in manifest:
                        if p_info.get('name', '').lower() == plugin_name_to_install.lower():
                            if candidate_plugin is None or version_tuple(p_info.get('version', '0')) > version_tuple(
                                    candidate_plugin.get('version', '0')):
                                candidate_plugin = dict(p_info)
                                candidate_plugin['source_channel_id'] = channel['id']
                                candidate_plugin['source_channel_name'] = channel['name']
            if not candidate_plugin:
                if manifest_errors:
                    return await message.edit(
                        "❌ 未找到目标插件，且部分源读取失败。\n\n" + "\n".join(
                            f"• {html.escape(err)}" for err in manifest_errors
                        ),
                        parse_mode='html'
                    )
                return await message.edit(
                    f"❌ 未在源清单中找到名为 <code>{html.escape(plugin_name_to_install)}</code> 的插件。",
                    parse_mode='html')

            installed_plugins = load_installed_plugins()
            plugin_key = plugin_name_to_install.lower()
            installed_info = installed_plugins.get(plugin_key)
            if installed_info and version_tuple(candidate_plugin.get('version', '0')) <= version_tuple(
                    installed_info.get('version', '0')):
                return await message.edit(
                    f"ℹ️ 插件 <b>{html.escape(plugin_name_to_install)}</b> 已是最新版 (v<code>{installed_info.get('version', '?')}</code>)。",
                    parse_mode='html')

            try:
                file_content = await download_plugin_content(client, candidate_plugin)
                installed_plugins[plugin_key] = candidate_plugin

                action = "更新" if installed_info else "安装"
                await reload_with_rollback({plugin_name_to_install: file_content}, installed_plugins)
                await message.edit(
                    f"✅ 插件 <b>{html.escape(plugin_name_to_install)}</b> {action}成功，并已自动重载。\n"
                    f"<b>版本:</b> <code>{candidate_plugin.get('version', '?')}</code>",
                    parse_mode='html')
            except Exception as e:
                await message.edit(f"❌ <b>安装/更新失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')

        elif cmd == "update":
            installed_plugins = load_installed_plugins()
            if not installed_plugins:
                return await message.edit("ℹ️ 没有通过 yum 安装的插件可供更新。")

            remote_latest = {}
            channels = [validate_channel_entry(channel) for channel in load_channels()]
            manifests, manifest_errors = await get_channel_manifests(client, channels)
            for channel in channels:
                manifest = manifests.get(channel['id'])
                if manifest:
                    for p_info in manifest:
                        name = p_info.get('name', '').lower()
                        if name not in remote_latest or version_tuple(p_info.get('version', '0')) > version_tuple(
                                 remote_latest[name].get('version', '0')):
                            remote_latest[name] = dict(p_info)
                            remote_latest[name]['source_channel_id'] = channel['id']
                            remote_latest[name]['source_channel_name'] = channel['name']

            plugins_to_update = [(name, info, remote_latest[name]) for name, info in installed_plugins.items() if
                                 name in remote_latest and version_tuple(
                                      remote_latest[name].get('version', '0')) > version_tuple(info.get('version', '0'))]
            if not plugins_to_update:
                text = "✅ 所有已安装的插件都已是最新版。"
                if manifest_errors:
                    text += "\n\n<b>⚠️ 以下源读取失败:</b>\n" + "\n".join(
                        f"• {html.escape(err)}" for err in manifest_errors
                    )
                return await message.edit(text, parse_mode='html')

            update_report = []
            file_changes = {}
            updated_plugins = copy.deepcopy(installed_plugins)
            for name, old_info, new_info in plugins_to_update:
                try:
                    file_changes[name] = await download_plugin_content(client, new_info)
                    updated_plugins[name] = new_info
                    update_report.append(
                        f"• <b>{html.escape(name)}</b>: <code>{old_info.get('version', '?')}</code> -> <code>{new_info.get('version', '?')}</code>")
                except Exception as e:
                    update_report.append(f"• <b>{html.escape(name)}</b>: ❌ {html.escape(str(e))}")

            if file_changes:
                try:
                    await reload_with_rollback(file_changes, updated_plugins)
                except Exception as e:
                    await message.edit(
                        "❌ <b>更新失败，已回滚本次文件和元数据变更:</b>\n"
                        f"<code>{html.escape(str(e))}</code>",
                        parse_mode='html'
                    )
                    return

            text = f"🔄 <b>插件更新完成并已重载！</b>\n\n" + "\n".join(update_report)
            if manifest_errors:
                text += "\n\n<b>⚠️ 以下源读取失败:</b>\n" + "\n".join(
                    f"• {html.escape(err)}" for err in manifest_errors
                )
            await message.edit(text, parse_mode='html')

        elif cmd == "remove":
            if not args: return await message.edit("❌ 请提供要卸载的插件名称。", parse_mode='html')
            try:
                plugin_name_to_uninstall = normalize_plugin_name(args[0]).lower()
            except ValueError as e:
                return await message.edit(f"❌ <b>卸载失败:</b> <code>{html.escape(str(e))}</code>", parse_mode='html')
            installed_plugins = load_installed_plugins()
            if plugin_name_to_uninstall not in installed_plugins:
                return await message.edit(f"❌ 插件 <b>{html.escape(plugin_name_to_uninstall)}</b> 不是通过 yum 安装的。",
                                          parse_mode='html')
            try:
                del installed_plugins[plugin_name_to_uninstall]
                await reload_with_rollback({plugin_name_to_uninstall: None}, installed_plugins)
                await message.edit(f"✅ 插件 <b>{html.escape(plugin_name_to_uninstall)}</b> 已成功卸载并重载。",
                                   parse_mode='html')
            except Exception as e:
                await message.edit(f"❌ <b>卸载失败:</b>\n<code>{html.escape(str(e))}</code>", parse_mode='html')

        elif cmd == "export":
            code = base64.b64encode(json.dumps(load_channels()).encode('utf-8')).decode('utf-8')
            await message.edit(
                f"<b>📢 PagerMaid Yum 源配置:</b>\n\n<code>{code}</code>\n\n<i>对方可用自己的 Yum 命令加 <code>import</code> 和上面的代码导入。</i>",
                parse_mode='html')

        elif cmd == "import":
            if not args: return await message.edit("❌ 请提供要导入的配置代码。", parse_mode='html')
            try:
                decoded = base64.b64decode(args[0].encode('utf-8'))
                new_channels = json.loads(decoded)
                if isinstance(new_channels, list):
                    validated_channels = [validate_channel_entry(channel) for channel in new_channels]
                    save_channels(validated_channels)
                    await message.edit(f"✅ 成功导入 <b>{len(validated_channels)}</b> 个频道源！", parse_mode='html')
                else:
                    await message.edit("❌ 导入失败: 配置格式不正确。", parse_mode='html')
            except Exception as e:
                await message.edit(f"❌ 导入失败: <code>{html.escape(str(e))}</code>", parse_mode='html')

        else:
            await message.edit(f"❌ 未知子命令: <code>{html.escape(cmd)}</code>。请使用 <code>{command} help</code> 查看帮助。",
                               parse_mode='html')

    except Exception as e:
        await message.edit(f"❌ <b>执行时发生意外错误:</b>\n<code>{html.escape(repr(e))}</code>", parse_mode='html')
