import html
import json
from json.decoder import JSONDecodeError
import aiohttp

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.utils import alias_command, pip_install
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)


@listener(
    command="bin",
    description=(
        "查询银行卡号前几位对应的发卡机构信息，不要输入完整卡号。\n\n"
        f"`{_HELP_PREFIX}{alias_command('bin')} <前缀>`：输入 4 到 8 位数字，查询发卡机构、国家和卡种"
    ),
    parameters="<前缀>",
)
async def card_bin_lookup(message: Message):
    """查询信用卡 BIN 信息"""
    # 1. 参数校验
    if not message.parameter or not message.parameter[0].isdigit() or not (4 <= len(message.parameter[0]) <= 8):
        await message.edit(
            f"❌ BIN 必须是 4 到 8 位数字。\n示例：<code>-{html.escape(alias_command('bin'))} 411111</code>",
            parse_mode="html",
        )
        return
    card_bin = message.parameter[0]

    await message.edit(f"⏳ 正在查询 `{card_bin}`...")

    # 2. 异步网络请求
    try:
        async with aiohttp.ClientSession() as session:
            # 查询 BIN 信息
            url = f"https://lookup.binlist.net/{card_bin}"
            headers = {"Accept-Version": "3", "User-Agent": "PagerMaid/2.0"}
            async with session.get(url, headers=headers) as response:
                if response.status == 404:
                    await message.edit(f"❌ **查询失败**\n未找到 BIN `{card_bin}` 的信息，请检查是否正确。")
                    return
                if response.status != 200:
                    await message.edit(f"❌ **接口错误**\n查询 BIN 信息时返回状态码: {response.status}")
                    return
                bin_data = await response.json()

            if not bin_data:
                await message.edit(f"❌ **查询失败**\nAPI 未返回 `{card_bin}` 的有效信息。")
                return

            # 3. 构建输出信息
            msg_out = [f"**卡头:** `{card_bin}`"]
            if scheme := bin_data.get("scheme"):
                msg_out.append(f"**品牌:** `{scheme.title()}`")
            if type_ := bin_data.get("type"):
                msg_out.append(f"**类型:** `{type_.title()}`")
            if brand := bin_data.get("brand"):
                msg_out.append(f"**种类:** `{brand}`")
            if "prepaid" in bin_data:
                msg_out.append(f"**预付:** `{'是' if bin_data.get('prepaid') else '否'}`")

            if bank_name := bin_data.get("bank", {}).get("name"):
                msg_out.append(f"**卡行:** `{bank_name}`")

            country_data = bin_data.get("country", {})
            if country_name := country_data.get("name"):
                country_flag = country_data.get("emoji", "")
                msg_out.append(f"**国家:** `{country_name} {country_flag}`")

            currency_code = country_data.get("currency")
            if currency_code:
                msg_out.append(f"**货币:** `{currency_code}`")

            # 4. 查询汇率
            if currency_code and currency_code != "未知":
                rate_url = f"https://api.exchangerate-api.com/v4/latest/{currency_code}"
                async with session.get(rate_url) as rate_response:
                    if rate_response.status == 200:
                        rate_data = await rate_response.json()
                        rates = rate_data.get("rates", {})
                        if usd_rate := rates.get("USD"):
                            msg_out.append(f"**汇率:** `1 {currency_code} ≈ {usd_rate:.2f} USD`")
                        if cny_rate := rates.get("CNY"):
                            msg_out.append(f"**汇率:** `1 {currency_code} ≈ {cny_rate:.2f} CNY`")

    except aiohttp.ClientError as e:
        await message.edit(f"❌ **网络错误**\n无法访问到查询服务：`{e}`")
        return
    except JSONDecodeError:
        await message.edit("❌ **解析错误**\n无法解析API返回的数据。")
        return
    except Exception as e:
        await message.edit(f"❌ **未知错误**\n`{e}`")
        return

    # 5. 发送结果
    result = "\n".join(msg_out)
    await message.edit(result)