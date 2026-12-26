from pagermaid.enums import Message
from pagermaid.services import sqlite
from pagermaid.listener import listener
import requests

# ================= CONFIG =================
BASE_API = "https://relay.firefox.com/api/v1/relayaddresses/"
TIMEOUT = 15

# ================= DB ====================
def get_key():
    return sqlite.get("relay_key")

def set_key(key):
    sqlite["relay_key"] = key

# ================= API ===================
def headers():
    return {
        "Authorization": f"Token {get_key()}",
        "Accept": "application/json",
        "Content-Type": "application/json"
    }

def get_aliases():
    r = requests.get(
        BASE_API,
        headers=headers(),
        timeout=TIMEOUT
    )
    r.raise_for_status()
    data = r.json()

    # 兼容 list / dict 两种返回
    if isinstance(data, list):
        return data

    return data.get("results", [])

def create_alias():
    r = requests.post(
        BASE_API,
        headers=headers(),
        json={},
        timeout=TIMEOUT
    )
    r.raise_for_status()
    return r.json()

def delete_alias(alias_id):
    r = requests.delete(
        BASE_API + f"{alias_id}/",
        headers=headers(),
        timeout=TIMEOUT
    )
    r.raise_for_status()

# ================= COMMAND ================
@listener(command="relay")
async def relay_cmd(message: Message):

    args = message.arguments.strip()

    # ---- SET KEY ----
    if args.startswith("key "):
        set_key(args.split(" ", 1)[1])
        return await message.edit("✅ Relay API Key 已保存")

    if not get_key():
        return await message.edit("❌ 请先设置 API Key：\n-relay key TOKEN")

    # ---- LIST ----
    if args == "list":
        try:
            aliases = get_aliases()
        except Exception as e:
            return await message.edit(f"❌ 获取失败：{e}")

        if not aliases:
            return await message.edit("📭 暂无邮箱")

        text = "📮 Firefox Relay 邮箱列表：\n"
        for i, a in enumerate(aliases, 1):
            text += f"{i}. `{a['full_address']}`\n"

        return await message.edit(text)

    # ---- DELETE ALL ----
    if args == "del all":
        try:
            aliases = get_aliases()
            for a in aliases:
                delete_alias(a["id"])
        except Exception as e:
            return await message.edit(f"❌ 删除失败：{e}")

        return await message.edit(f"🗑 已删除 {len(aliases)} 个邮箱")

    # ---- DELETE ONE ----
    if args.startswith("del "):
        try:
            index = int(args.split(" ")[1]) - 1
        except:
            return await message.edit("❌ 序号错误")

        try:
            aliases = get_aliases()
        except Exception as e:
            return await message.edit(f"❌ 获取失败：{e}")

        if index < 0 or index >= len(aliases):
            return await message.edit("❌ 序号不存在")

        alias = aliases[index]

        try:
            delete_alias(alias["id"])
        except Exception as e:
            return await message.edit(f"❌ 删除失败：{e}")

        return await message.edit(
            f"🗑 已删除\n`{alias['full_address']}`"
        )

    # ---- CREATE ----
    try:
        alias = create_alias()
        email = alias["full_address"]
    except Exception as e:
        return await message.edit(f"❌ 创建失败：{e}")

    await message.edit(
        f"📧 Firefox Relay 临时邮箱\n━━━━━━━━━━━━━━\n`{email}`"
    )
