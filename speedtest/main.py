# -*- coding: utf-8 -*-
import os
import hashlib
import platform
import sys
import tempfile
import zipfile
from pathlib import Path
import json
import tarfile
import asyncio
import html
from io import BytesIO
from urllib.parse import urlsplit

from pagermaid.listener import listener
from pagermaid.enums import Message
from pagermaid.utils import pip_install, alias_command, logs
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

# 确保 aiohttp 依赖已安装
try:
    import aiohttp
except ImportError:
    pip_install("aiohttp")
    import aiohttp

# 固定 Ookla 官方 1.2.0 发布包。分别固定压缩包和可执行文件，旧缓存也要校验。
PACKAGES = {
    "win64.zip": ("13e3d888b845d301a556419e31f14ab9bff57e3f06089ef2fd3bdc9ba6841efa",
                  "c73c4ac2a7cdc48829fe0f9d7ec91ca41c8b434490d4eb3205aad69c7aa3b921"),
    "linux-x86_64.tgz": ("5690596c54ff9bed63fa3732f818a05dbc2db19ad36ed68f21ca5f64d5cfeeb7",
                         "31f1124c5ab8acdae6b9fe1741e704df420f9f2e7d429679fabe62075453c051"),
    "linux-aarch64.tgz": ("3953d231da3783e2bf8904b6dd72767c5c6e533e163d3742fd0437affa431bd3",
                          "d99fa13293f658b53eaa79fe81f4b210db39fdfc1e9698f33da3f234a6008df7"),
    "linux-armhf.tgz": ("e45fcdebbd8a185553535533dd032d6b10bc8c64eee4139b1147b9c09835d08d",
                        "66ad57568664e6f8580e14ad67316a57038fd22b30548bef98531df4ebcc8956"),
}
ARCHIVE_LIMIT = 4 * 1024**2
PROGRAM_LIMIT = 8 * 1024**2
PLUGIN_DIR = Path(__file__).resolve().parent
CACHE_DIR = Path("data") / "speedtest-cli"
_install_lock = asyncio.Lock()


class CLIError(RuntimeError):
    pass


def _package(system, machine, windows_build=0):
    machine = machine.lower()
    if system == "Windows":
        if machine in {"amd64", "x86_64"} or (
            machine in {"arm64", "aarch64"} and windows_build >= 22000
        ):
            return "win64.zip"  # Windows 11 on Arm 使用系统 x64 模拟，不冒充原生包。
    if system == "Linux":
        return {
            "amd64": "linux-x86_64.tgz", "x86_64": "linux-x86_64.tgz",
            "arm64": "linux-aarch64.tgz", "aarch64": "linux-aarch64.tgz",
            "armv8l": "linux-armhf.tgz", "armv7l": "linux-armhf.tgz", "armv6l": "linux-armhf.tgz",
        }.get(machine)
    return None


def _verified(path, digest):
    if not path.is_file() or path.is_symlink() or not os.access(path, os.X_OK):
        return False
    with path.open("rb") as stream:
        data = stream.read(PROGRAM_LIMIT + 1)
    return len(data) <= PROGRAM_LIMIT and hashlib.sha256(data).hexdigest() == digest


async def _download(package):
    url = f"https://install.speedtest.net/app/cli/ookla-speedtest-1.2.0-{package}"
    timeout = aiohttp.ClientTimeout(total=35)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
        async with session.get(url, allow_redirects=False) as response:
            if response.status != 200:
                raise CLIError(f"Ookla 下载返回 HTTP {response.status}，请重试或自行安装官方 CLI。")
            content = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                if len(content) + len(chunk) > ARCHIVE_LIMIT:
                    raise CLIError("Ookla 安装包太大，已停止下载。")
                content.extend(chunk)
    return content


def _install(package, data, path):
    archive_hash, exe_hash = PACKAGES[package]
    if hashlib.sha256(data).hexdigest() != archive_hash:
        raise CLIError("Ookla 安装包校验失败，未运行。请检查网络或更新插件。")
    # 只读取固定成员，不允许归档提供目标文件名或路径。
    if package.endswith(".zip"):
        with zipfile.ZipFile(BytesIO(data)) as archive, archive.open("speedtest.exe") as source:
            binary = source.read(PROGRAM_LIMIT + 1)
    else:
        with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as archive:
            member = archive.getmember("speedtest")
            if not member.isfile() or member.size > PROGRAM_LIMIT:
                raise CLIError("Ookla 安装包里的程序无效。")
            with archive.extractfile(member) as source:
                binary = source.read(PROGRAM_LIMIT + 1)
    if len(binary) > PROGRAM_LIMIT or hashlib.sha256(binary).hexdigest() != exe_hash:
        raise CLIError("Ookla 程序校验失败，未运行。")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = Path(tmp.name)
    try:
        with tmp:
            tmp.write(binary)
        name.chmod(0o755)
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


async def _ensure_cli(message):
    system = platform.system()
    exe = "speedtest.exe" if system == "Windows" else "speedtest"
    # 仅从明确加入 PATH 的绝对目录取管理员安装的程序，排除 Windows 隐式当前目录。
    for directory in os.get_exec_path():
        if not os.path.isabs(directory) or Path(directory).resolve() == Path.cwd():
            continue
        candidate = Path(directory) / exe
        if candidate.is_file() and os.access(candidate, os.X_OK):
            try:
                info = await run_command([str(candidate), "--version"], timeout=5)
                if b"speedtest by ookla" in info.lower():
                    return candidate
            except (OSError, RuntimeError, asyncio.TimeoutError):
                pass  # Debian/PyPI 的同名 speedtest-cli 不是 Ookla 工具。
    machine = platform.machine()
    build = sys.getwindowsversion().build if system == "Windows" else 0
    package = _package(system, machine, build)
    if not package:
        raise CLIError(f"尚无适用于 {system}/{machine} 的自动下载包，请先安装可运行的 Ookla CLI 并加入 PATH。")
    digest = PACKAGES[package][1]
    target = (CACHE_DIR / package / exe).resolve()
    async with _install_lock:
        for path in (target, PLUGIN_DIR / exe):
            if await asyncio.to_thread(_verified, path, digest):
                return path
        await message.edit("⏳ 正在从 Ookla 下载并校验 Speedtest CLI…")
        content = await _download(package)
        await asyncio.to_thread(_install, package, content, target)
        try:
            await run_command([str(target), "--version"], timeout=5)
        except (OSError, RuntimeError, asyncio.TimeoutError) as exc:
            # 不保留当前机器无法运行的程序，下一次也给出可操作的错误。
            target.unlink(missing_ok=True)
            raise CLIError("官方 CLI 无法在此系统运行。请确认架构、可执行权限（Windows 11 ARM 需启用 x64 模拟），或手动安装 Ookla CLI 并加入 PATH。") from exc
        return target


def convert_size(b, suffix="B", factor=1024):
    """将字节转换为可读格式"""
    for unit in ["", "K", "M", "G", "T", "P"]:
        if b < factor:
            return f'{b:.2f}{unit}{suffix}'
        b /= factor


async def run_command(command: list, timeout=150) -> bytes:
    """异步执行外部命令并返回输出"""
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.communicate()
        raise
    if process.returncode != 0:
        raise RuntimeError(stderr.decode('utf-8', errors='ignore').strip())
    return stdout


RESULT_IMAGE_LIMIT = 2 * 1024 * 1024
RESULT_PIXEL_LIMIT = 4_000_000


def _fill_transparent_corners(content: bytes) -> BytesIO:
    from PIL import Image

    with Image.open(BytesIO(content), formats=["PNG"]) as original:
        if original.width * original.height > RESULT_PIXEL_LIMIT:
            raise ValueError("测速图片尺寸超出限制。")
        rgba = original.convert("RGBA")
    # Ookla 的卡片外框是深灰色。只合成透明像素，不重画文字和数据。
    background = Image.new("RGB", rgba.size, "#202020")
    background.paste(rgba, mask=rgba.getchannel("A"))
    output = BytesIO()
    output.name = "speedtest.png"
    background.save(output, format="PNG")
    output.seek(0)
    return output


async def _prepare_result_photo(url: str) -> str | BytesIO:
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https"
                or parsed.netloc not in {"www.speedtest.net", "speedtest.net"}
                or not parsed.path.startswith("/result/")
                or not parsed.path.endswith(".png")):
            return url

        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
            async with session.get(url, allow_redirects=False) as response:
                response.raise_for_status()
                if response.status != 200:
                    return url
                content = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    if len(content) + len(chunk) > RESULT_IMAGE_LIMIT:
                        raise ValueError("测速图片文件过大。")
                    content.extend(chunk)
        return await asyncio.to_thread(_fill_transparent_corners, bytes(content))
    except Exception as exc:
        # 补角失败时仍按旧方式发送 Ookla 原图，保留测速结果。
        logs.warning("Speedtest 图片补角失败：%s", type(exc).__name__)
        return url


@listener(
    command="st",
    need_admin=True,
    description=(
        "用 Speedtest CLI 测量当前服务器的网络速度。\n\n"
        f"`{_HELP_PREFIX}{alias_command('st')}`：自动选择测速节点\n"
        f"`{_HELP_PREFIX}{alias_command('st')} list`：查看可用节点及其 ID\n"
        f"`{_HELP_PREFIX}{alias_command('st')} <节点编号>`：使用指定 ID 的节点测速"
    ),
    parameters="[list | 节点编号]",
)
async def speedtest(message: Message):
    """使用 Ookla Speedtest CLI 进行网络速度测试"""
    await message.edit("⏳ 正在准备测速环境…")

    arg = message.parameter[0] if message.parameter else None

    try:
        cli = await _ensure_cli(message)
    except CLIError as exc:
        return await message.edit(f"❌ {exc}")
    except (OSError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
        logs.warning("Speedtest CLI 准备失败：%s", type(exc).__name__)
        return await message.edit("❌ 无法准备 Speedtest CLI。请检查 Ookla 网络连接和 data 目录的写入权限，或先安装官方 CLI 并加入 PATH。")
    base_command = [str(cli), "--format=json-pretty", "--progress=no", "--accept-license", "--accept-gdpr"]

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

        result_photo = await _prepare_result_photo(result_image_url)
        await message.client.send_file(
            message.chat_id,
            file=result_photo,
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