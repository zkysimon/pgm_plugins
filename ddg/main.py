# -*- coding: utf-8 -*-
import html

from pagermaid.enums import Message
from pagermaid.services import sqlite
from pagermaid.listener import listener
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


TOKEN_KEY = "ddg.api_token"
LEGACY_TOKEN_KEY = "DDG_API_TOKEN"

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:109.0) Gecko/20100101 Firefox/113.0"

BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "*/*",
    "Origin": "https://duckduckgo.com",
    "Referer": "https://duckduckgo.com/",
}


def load_token() -> str | None:
    """读取 token，并把旧版大写键迁移到 ddg.api_token。"""
    token = sqlite.get(TOKEN_KEY)
    if isinstance(token, str) and token.strip():
        return token.strip()

    legacy = sqlite.get(LEGACY_TOKEN_KEY)
    if isinstance(legacy, str) and legacy.strip():
        token = legacy.strip()
        sqlite[TOKEN_KEY] = token
        if LEGACY_TOKEN_KEY in sqlite:
            del sqlite[LEGACY_TOKEN_KEY]
        return token
    return None


def save_token(token: str) -> None:
    sqlite[TOKEN_KEY] = token


async def edit_html(message: Message, text: str) -> None:
    await message.edit(text, parse_mode="html", link_preview=False)


@listener(
    command="ddg",
    description=(
        "创建 DuckDuckGo 邮箱别名，首次使用先登录。\n\n"
        f"`{_HELP_PREFIX}{alias_command('ddg')}`：生成一个新的邮箱别名\n"
        f"`{_HELP_PREFIX}{alias_command('ddg')} login <用户名>`：向 Duck 邮箱发送验证码\n"
        f"`{_HELP_PREFIX}{alias_command('ddg')} login <用户名> <验证码>`：提交验证码，完成登录；请在收藏夹操作"
    ),
    parameters="[login <用户名> [验证码]]",
)
async def ddg_mail(message: Message):
    args = (message.arguments or "").strip()

    # ================= 登录 =================
    if args.startswith("login"):
        parts = args.split()

        if len(parts) < 2:
            await edit_html(message, f"❌ 缺少 DuckDuckGo 用户名。\n用法：<code>-{html.escape(alias_command('ddg'))} login &lt;用户名&gt; [验证码]</code>")
            return

        user = parts[1]

        # ---------- 只发送验证码 ----------
        if len(parts) == 2:
            try:
                async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
                    response = await client.get(
                        f"https://quack.duckduckgo.com/api/auth/loginlink?user={user}",
                        headers=BASE_HEADERS,
                    )
                    response.raise_for_status()
                await edit_html(message, "📩 验证码已发送到你的 duck 邮箱")
            except Exception as e:
                await edit_html(message, f"❌ 发送失败：<code>{html.escape(str(e))}</code>")
            return

        # ---------- 使用 OTP 登录 ----------
        otp = "+".join(parts[2:])

        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
                # OTP → 临时 token
                response = await client.get(
                    f"https://quack.duckduckgo.com/api/auth/login?otp={otp}&user={user}",
                    headers=BASE_HEADERS,
                )
                response.raise_for_status()
                ot_token = response.json().get("token")
                if not ot_token:
                    await edit_html(message, "❌ 验证码无效。")
                    return

                # 临时 token → API token
                response = await client.get(
                    "https://quack.duckduckgo.com/api/email/dashboard",
                    headers={**BASE_HEADERS, "Authorization": f"Bearer {ot_token}"},
                )
                response.raise_for_status()
                token = response.json()["user"]["access_token"]

            save_token(token)
            await edit_html(message, "✅ 登录成功，凭据已保存。")
        except Exception as e:
            await edit_html(message, f"❌ 登录失败：<code>{html.escape(str(e))}</code>")
        return

    # ================= 获取邮箱 =================
    token = load_token()
    if not token:
        await edit_html(message, f"❌ 尚未登录 DuckDuckGo。\n用法： <code>-{html.escape(alias_command('ddg'))} login &lt;用户名&gt;</code>")
        return

    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            response = await client.post(
                "https://quack.duckduckgo.com/api/email/addresses",
                headers={
                    **BASE_HEADERS,
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )

        if not response.is_success:
            await edit_html(
                message,
                f"❌ 获取失败 (HTTP {response.status_code})\n"
                f"<code>{html.escape(response.text[:300])}</code>",
            )
            return

        prefix = response.json().get("address")
        if not prefix:
            await edit_html(message, "❌ API 返回异常")
            return

        email = f"{prefix}@duck.com"
        await edit_html(message, f"📧 DuckDuckGo 临时邮箱：\n<code>{html.escape(email)}</code>")

    except Exception as e:
        await edit_html(message, f"❌ 错误：<code>{html.escape(str(e))}</code>")
