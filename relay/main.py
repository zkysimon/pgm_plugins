"""管理 Firefox Relay 邮箱别名。"""
import html

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.services import sqlite
from pagermaid.utils import alias_command, pip_install

_help_prefixes = sqlite.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

BASE_API = "https://relay.firefox.com/api/v1/relayaddresses/"
TIMEOUT = 15


def http():
    # 打开帮助或设置密钥不需要网络依赖；第一次访问服务时才安装。
    try:
        import requests
    except ModuleNotFoundError as error:
        if error.name != "requests":
            raise
        pip_install("requests")
        import requests
    return requests


def headers():
    return {
        "Authorization": f"Token {sqlite.get('relay_key')}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def get_aliases():
    response = http().get(BASE_API, headers=headers(), timeout=TIMEOUT)
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, list) else data.get("results", [])


def create_alias():
    response = http().post(
        BASE_API, headers=headers(), timeout=TIMEOUT,
        json={},
    )
    response.raise_for_status()
    return response.json()["full_address"]


def delete_alias(alias_id):
    response = http().delete(f"{BASE_API}{alias_id}/", headers=headers(), timeout=TIMEOUT)
    response.raise_for_status()


def example(suffix):
    return "<code>" + html.escape(f"{_HELP_PREFIX}{alias_command('relay')}{suffix}") + "</code>"


def error_hint(error):
    # 避免回显包含请求头、临时邮箱或令牌的第三方响应。
    status = getattr(getattr(error, "response", None), "status_code", None)
    return f"（HTTP {status}）" if isinstance(status, int) else ""


async def show(message, text):
    return await message.edit(text, parse_mode="html", link_preview=False)


@listener(
    command="relay",
    description=(
        "创建和管理 Firefox Relay 邮箱别名。\n\n"
        f"`{_HELP_PREFIX}{alias_command('relay')}`：创建一个新别名\n"
        f"`{_HELP_PREFIX}{alias_command('relay')} key <密钥>`：保存 API 密钥，建议在收藏夹操作\n"
        f"`{_HELP_PREFIX}{alias_command('relay')} list`：查看别名和序号\n"
        f"`{_HELP_PREFIX}{alias_command('relay')} del <序号>`：删除指定别名\n"
        f"`{_HELP_PREFIX}{alias_command('relay')} del all`：删除当前列表中的全部别名，不可撤销"
    ),
    parameters="[key <密钥> | list | del <序号|all>]",
)
async def relay_cmd(message: Message):
    args = (message.arguments or "").strip()
    if args.startswith("key "):
        sqlite["relay_key"] = args.split(" ", 1)[1]
        return await show(message, "✅ 已保存 Firefox Relay API 密钥。")
    if not sqlite.get("relay_key"):
        return await show(message, "❌ 尚未提供 API 密钥。建议在收藏夹设置。\n用法：" + example(" key <密钥>"))

    if args == "list" or args.startswith("del "):
        if args.startswith("del ") and args != "del all":
            try:
                index = int(args.split()[1]) - 1
            except (ValueError, IndexError):
                return await show(message, "❌ 序号必须是整数。\n用法：" + example(" del <序号>"))
        try:
            aliases = get_aliases()
        except Exception as error:
            return await show(message, f"❌ 获取别名列表失败{error_hint(error)}。")

        if args == "list":
            if not aliases:
                return await show(message, "ℹ️ 暂无邮箱别名。")
            rows = [f"{i}. <code>{html.escape(str(item['full_address']))}</code>" for i, item in enumerate(aliases, 1)]
            return await show(message, "ℹ️ Firefox Relay 邮箱别名\n" + "\n".join(rows))

        if args == "del all":
            if not aliases:
                return await show(message, "ℹ️ 暂无邮箱别名。")
            count = 0
            for item in aliases:
                try:
                    delete_alias(item["id"])
                    count += 1
                except Exception as error:
                    return await show(message, f"❌ 删除中断{error_hint(error)}，已删除 {count} 个别名。")
            return await show(message, f"✅ 已删除 {count} 个邮箱别名。")

        if not 0 <= index < len(aliases):
            return await show(message, "❌ 找不到这个序号。\n查看列表：" + example(" list"))
        alias = aliases[index]
        try:
            delete_alias(alias["id"])
        except Exception as error:
            return await show(message, f"❌ 删除别名失败{error_hint(error)}。")
        return await show(message, f"✅ 已删除邮箱别名：<code>{html.escape(str(alias['full_address']))}</code>")

    try:
        email = create_alias()
        if not email:
            raise ValueError("empty alias")
    except Exception as error:
        return await show(message, f"❌ 创建邮箱别名失败{error_hint(error)}。")
    return await show(message, f"✅ 已创建 Firefox Relay 邮箱别名：\n<code>{html.escape(str(email))}</code>")
