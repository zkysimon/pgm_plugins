# -*- coding: utf-8 -*-
import html
from json.decoder import JSONDecodeError

from pagermaid.enums import Message
from pagermaid.services import scheduler
from pagermaid.hook import Hook
from pagermaid.listener import listener
from pagermaid.config import Config
from pagermaid.utils import pip_install, alias_command
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

# 使用 try...except ImportError 的方式安装依赖
try:
    import aiohttp
except ImportError:
    pip_install("aiohttp")
    import aiohttp


class Rate:
    def __init__(self):
        # 语言包已转换为 HTML 格式
        if Config.LANGUAGE == "en":
            self.lang_rate = {
                "des": (
                    "Look up exchange rates or convert an amount between two currencies.\n\n"
                    f"`{_HELP_PREFIX}{alias_command('rate')}`: List supported currency codes\n"
                    f"`{_HELP_PREFIX}{alias_command('rate')} &lt;from&gt; &lt;to&gt; [amount]`: Convert an amount (default: 1)"
                ),
                "arg": "&lt;from&gt; &lt;to&gt; [amount]",
                "help": "ℹ️ <b>Currency exchange</b>\n\n"
                        "<b>Usage:</b> <code>{command} &lt;from&gt; &lt;to&gt; [amount]</code> (amount is optional)\n\n"
                        "<b>Available Currencies:</b>\n",
                "nc": "is not an available currency.\n\n<b>Available Currencies:</b>\n",
                "notice": "Data is updated daily at 08:00.",
            }
        else:
            self.lang_rate = {
                "des": (
                    "查询两种货币的汇率，也可按金额换算。\n\n"
                    f"`{_HELP_PREFIX}{alias_command('rate')}`：查看支持的货币代码\n"
                    f"`{_HELP_PREFIX}{alias_command('rate')} <源货币> <目标货币> [金额]`：换算指定金额，默认 1 单位\n"
                    f"`{_HELP_PREFIX}{alias_command('rate')} USD CNY 100`：将 100 美元换算为人民币"
                ),
                "arg": "<源货币> <目标货币> [金额]",
                "help": "ℹ️ <b>货币汇率</b>\n\n"
                        "<b>用法：</b><code>{command} &lt;源货币&gt; &lt;目标货币&gt; [金额]</code>\n\n"
                        "<b>支持货币</b>\n",
                "nc": "不是支持的货币。\n\n<b>支持货币</b>\n",
                "notice": "数据每日八点更新。",
            }
        self.host = "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1"
        self.api = f"{self.host}/currencies.json"
        self.currencies = []
        self.data = {}

    async def get_data(self):
        """使用 aiohttp 获取并刷新货币列表"""
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(self.api) as response:
                    if response.status != 200: return
                    self.data = await response.json()
            self.currencies = sorted([key.upper() for key in self.data])
        except (JSONDecodeError, aiohttp.ClientError) as e:
            print(f"Warning: plugin 'rate' failed to refresh rates data. {e}")

    async def get_rate(self, from_: str, to_: str, nb: float) -> str:
        """使用 aiohttp 获取指定货币的汇率"""
        endpoint = f"{self.host}/currencies/{from_.lower()}.json"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(endpoint) as response:
                    rate_data = await response.json()
                    rate = rate_data[from_.lower()][to_.lower()]
                    result = round(nb * rate, 4)
            # 【代码修正处】移除斜体
            return (
                f"<code>{nb} {from_} = {result} {to_}</code>\n\n"
                f"- Updated on {rate_data['date']}"
            )
        except Exception as e:
            return f"❌ <b>查询汇率失败:</b> <code>{html.escape(str(e))}</code>"


rate_data = Rate()


@Hook.on_startup()
async def init_rate():
    """在 PagerMaid 启动时加载初始数据"""
    await rate_data.get_data()


@scheduler.scheduled_job("cron", hour="8", id="refresher_rate")
async def refresher_rate():
    """定时任务，每天早上8点刷新数据"""
    await rate_data.get_data()


@listener(
    command="rate",
    description=rate_data.lang_rate["des"],
    parameters=rate_data.lang_rate["arg"],
)
async def rate(message: Message):
    if not rate_data.data:
        await message.edit("⏳ 正在初始化汇率数据，请稍候...")
        await rate_data.get_data()
        if not rate_data.data:
            return await message.edit("❌ 初始化汇率数据失败，请检查网络连接。")

    args = message.parameter

    if not args:
        # 【代码修正处】移除斜体
        command = "-" + html.escape(alias_command("rate"))
        help_text = (rate_data.lang_rate["help"].format(command=command)
                     + f"<code>{', '.join(rate_data.currencies)}</code>\n\n"
                     f"{rate_data.lang_rate['notice']}")
        await message.edit(help_text, parse_mode='html')
        return

    if len(args) not in [2, 3]:
        return await message.edit(
            f"❌ 请输入源货币和目标货币，金额可选。\n示例：<code>-{html.escape(alias_command('rate'))} USD CNY 100</code>",
            parse_mode="html",
        )

    from_ = args[0].upper().strip()
    to_ = args[1].upper().strip()
    nb = 1.0
    if len(args) == 3:
        try:
            nb = float(args[2].strip())
        except ValueError:
            return await message.edit("❌ **数量错误**\n金额必须是一个有效的数字。")

    if from_ not in rate_data.currencies:
        error_text = (f"❌ <b>{html.escape(from_)}</b> {rate_data.lang_rate['nc']}"
                      f"<code>{', '.join(rate_data.currencies)}</code>")
        return await message.edit(error_text, parse_mode='html')

    if to_ not in rate_data.currencies:
        error_text = (f"❌ <b>{html.escape(to_)}</b> {rate_data.lang_rate['nc']}"
                      f"<code>{', '.join(rate_data.currencies)}</code>")
        return await message.edit(error_text, parse_mode='html')

    await message.edit("⏳ 正在查询汇率...")
    result_text = await rate_data.get_rate(from_, to_, nb)
    await message.edit(result_text, parse_mode='html')