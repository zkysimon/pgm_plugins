# -*- coding: utf-8 -*-
import os
import json
import tarfile
import asyncio
import html
from io import BytesIO

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.utils import pip_install, alias_command, logs

# 确保 aiohttp 依赖已安装
try:
    import aiohttp
except ImportError:
    pip_install("aiohttp")
    import aiohttp

# --- 全局变量和辅助函数 ---
plugins_dir = os.path.abspath(os.path.dirname(__file__))
speedtest_bin_path = os.path.join(plugins_dir, "speedtest")


def convert_size(b, suffix="B", factor=1024):
    """将字节转换为可读格式"""
    for unit in ["", "K", "M", "G", "T", "P"]:
        if b < factor:
            return f'{b:.2f}{unit}{suffix}'
        b /= factor


async def run_command(command: list) -> bytes:
    """异步执行外部命令并返回输出"""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise RuntimeError(stderr.decode('utf-8', errors='ignore').strip())
    return stdout


@listener(command="st",
          need_admin=True,
          description=f"用 Speedtest CLI 测速；不带参数自动选服务器。\n"
                      f"示例：`-{alias_command('st')} list` 查看服务器列表。",
          parameters="[list | 服务器 ID]")
async def speedtest(message: Message):
    """使用 Ookla Speedtest CLI 进行网络速度测试"""
    await message.edit("⏳ 正在准备测速环境…")

    arg = message.parameter[0] if message.parameter else None

    if not os.path.exists(speedtest_bin_path):
        await message.edit("⏳ 首次运行，正在下载 Speedtest CLI…")
        arch = os.uname().machine
        if arch == "aarch64":
            arch = "aarch64"
        elif "arm" in arch:
            arch = "armhf"
        else:
            arch = "x86_64"

        url = f'https://install.speedtest.net/app/cli/ookla-speedtest-1.2.0-linux-{arch}.tgz'
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url) as response:
                    response.raise_for_status()
                    content = await response.read()

            with tarfile.open(fileobj=BytesIO(content), mode="r:gz") as tar:
                tar.extract("speedtest", path=plugins_dir)

            if not os.path.exists(speedtest_bin_path):
                raise FileNotFoundError("解压失败，未找到 'speedtest' 文件。")

        except Exception as e:
            logs.warning("Speedtest CLI 下载或解压失败：%s", type(e).__name__)
            return await message.edit("❌ 无法准备 Speedtest CLI，请检查网络和插件目录权限后重试。")

    base_command = [speedtest_bin_path, "--format=json-pretty", "--progress=no", "--accept-license", "--accept-gdpr"]

    if arg == 'list':
        await message.edit("⏳ 正在获取服务器列表…")
        try:
            command = base_command + ["-L"]
            output = await run_command(command)
            servers = json.loads(output)["servers"]

            content = "ℹ️ <b>Speedtest 服务器列表</b>\n\n"
            for s in servers:
                content += f"• <code>{html.escape(str(s['id']))}</code>：{html.escape(s['name'])} · {html.escape(s['location'])}（{html.escape(s['country'])}）\n"
            # 消息过长可能会发送失败，进行截断处理
            if len(content) > 4096:
                content = content[:4090] + "\n..."
            await message.edit(content, parse_mode='html')
        except (json.JSONDecodeError, KeyError):
            await message.edit("❌ 解析服务器列表失败。")
        except Exception as e:
            logs.warning("Speedtest 获取服务器列表失败：%s", type(e).__name__)
            await message.edit("❌ 无法获取服务器列表，请稍后重试。")
        return

    await message.edit("⏳ 正在测速…")
    try:
        command = base_command[:]
        if arg and arg.isdigit():
            command.append(f"--server-id={arg}")

        output = await run_command(command)
        data = json.loads(output)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logs.warning("Speedtest CLI 返回无法解析的结果：%s", type(exc).__name__)
        return await message.edit("❌ 无法读取测速结果，请稍后重试。")
    except Exception as e:
        logs.warning("Speedtest 运行失败：%s", type(e).__name__)
        return await message.edit("❌ 测速未完成，请检查网络后重试。")

    try:
        content = (
            f"✅ <b>Speedtest 测速结果</b>\n\n"
            f"<b>运营商：</b>{html.escape(data.get('isp') or '未知')}\n"
            f"<b>服务器：</b>{html.escape(data['server']['name'])} · {html.escape(data['server']['location'])}（{html.escape(data['server']['country'])}）\n"
            f"<b>延迟:</b> {data['ping']['latency']:.2f} ms | <b>抖动:</b> {data['ping']['jitter']:.2f} ms\n\n"
            f"<b>⬇️ 下载:</b> {convert_size(data['download']['bandwidth'], suffix='B/s')}\n"
            f"<b>⬆️ 上传:</b> {convert_size(data['upload']['bandwidth'], suffix='B/s')}"
        )
        result_image_url = data.get('result', {}).get('url') + ".png"

        # 【代码修正处】使用 send_file 替代 send_photo
        await message.client.send_file(
            message.chat_id,
            file=result_image_url,
            caption=content,
            parse_mode='html',
            reply_to=message.id  # 回复原始命令
        )
        await message.delete()
    except (KeyError, TypeError):
        await message.edit("❌ 解析测速结果时出错，数据格式可能已更改。")
    except Exception as e:
        logs.warning("Speedtest 发送结果失败：%s", type(e).__name__)
        await message.edit("❌ 无法发送测速结果，请稍后重试。")