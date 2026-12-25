# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import html
import importlib
from io import BytesIO
import os
import platform
import re
import subprocess
import sys
import sysconfig
import threading

from pagermaid.enums import Message
from pagermaid.listener import listener
from pagermaid.utils import alias_command, logs, package_install_command, pip_install
from pagermaid.services import sqlite as _help_store

# Modify 默认使用 -；RustMaid 的帮助示例使用第一个配置前缀。
_help_prefixes = _help_store.get("pagermaid.command_prefixes", ())
_HELP_PREFIX = (
    _help_prefixes[0] if isinstance(_help_prefixes, (list, tuple)) and _help_prefixes
    and isinstance(_help_prefixes[0], str) and _help_prefixes[0] else "-"
)

_MAX_IMAGE_BYTES = 16 * 1024**2
_MAX_IMAGE_PIXELS = 16_000_000
_dependency_lock = threading.Lock()

# Exact wheel URLs and SHA-256 from PyPI; scan never builds C++ on the bot.
# 3.1.0 publishes CPython 3.10 wheels; 3.2.2 publishes 3.11 and 3.12+ abi3 wheels.
# https://pypi.org/project/zxing-cpp/3.1.0/#files
# https://pypi.org/project/zxing-cpp/3.2.2/#files
_DECODER_WHEELS = {
    ("cp310-cp310", "manylinux_2_26_aarch64.manylinux_2_28_aarch64"): (
        "70/9f/a545eb206f0a02c91b241871c9026373a3e19e474028b8bf7619cbf37609",
        "b2ccef0e6321e0ef321861a95f9d678574e4c578abe3f01a7a8273ad47946e36",
    ),
    ("cp310-cp310", "manylinux_2_27_x86_64.manylinux_2_28_x86_64"): (
        "ec/67/1c0e34baa23bebb4ccc1f80f18616be9083b44bb583e23242b82ec63fbe0",
        "a9e718d5ee2f1e0211eec1aaa42374c37b5efc4b1d1a73c7df5967f60e0d9575",
    ),
    ("cp310-cp310", "win_amd64"): (
        "ca/df/30837bed0cd743d1df258912a4046568639ea3b3cb0bb46849c79b94abc7",
        "b9a04c41c0d032b8c528b32945de06bbc5e696bcaf418c25816257bc69d5f611",
    ),
    ("cp310-cp310", "win_arm64"): (
        "0d/e8/d093e143bc1a8c5607401fe3a505aeb21b84190cfd6001b3ce8bda2d0862",
        "2606dbbb1972ad2ed1dfd40a962f4d063a5efca02f3bc89bdf4ac98ceea62988",
    ),
    ("cp311-cp311", "manylinux_2_26_aarch64.manylinux_2_28_aarch64"): (
        "cf/ac/69bd662299d3792b0f7219279ce6b695cc40920b0e9f1d86b1883f9a0f5d",
        "1424409725e2757c1eca2990e9854425f917448b840e579b4f74682868ea62ac",
    ),
    ("cp311-cp311", "manylinux_2_27_x86_64.manylinux_2_28_x86_64"): (
        "e9/50/7bf969df2746a9adf3f8dcc8556914302ac007a673a293ff1899145e7b7a",
        "53751d1c5c8b2b02bb6d681a7db42fead56e61e3206ddad823f763ed039f86ab",
    ),
    ("cp311-cp311", "win_amd64"): (
        "ad/19/f4cae01ad9702a50999dbd310d69b6f1d0a50602298647e388b7dcf74d90",
        "c805d3bf81a90e5be6f1c22712758480801e55dd9c9c7e952f99ccd9a1201c6a",
    ),
    ("cp311-cp311", "win_arm64"): (
        "ad/38/ab5ef8141a79005d798198045fecd65f677c74becb7059a1e65e211e9297",
        "a77bc3f220a1146e4acdc5d3145c257f83af55bc7878634b36900640d082959e",
    ),
    ("cp312-abi3", "manylinux_2_26_aarch64.manylinux_2_28_aarch64"): (
        "70/e2/dda91bf3e15fe804beff6db3dad89b4a37e74e62e28aa73a1f9c44e65704",
        "eebc2d793d90f0a50d9d2c8a5a706acda725d5f7eb6ff9c4620a9dee55de0a18",
    ),
    ("cp312-abi3", "manylinux_2_27_x86_64.manylinux_2_28_x86_64"): (
        "3d/f5/5f6f882237cea275cda607fbb2b7d794a6817f5bb61fa81bdda01de09854",
        "740147d018fabcbe586a5ab12c15de705f978d9f125137c4b49666334275facb",
    ),
    ("cp312-abi3", "win_amd64"): (
        "08/bc/f930c742065499736022bcd7946b2ee72da49709c4ed1f6110ff512aceb1",
        "54788ed1f06d6f9aedbd2bc43c3b1d49aba368248c02e3b769b4281e7b1def37",
    ),
    ("cp312-abi3", "win_arm64"): (
        "df/66/b4eb2942bb07651ffe0d93629422b32f7cf83dd134d576659841d7f2924b",
        "90c9c43b053b8a9d2fb646be464ff69c3f57a86ba27e68aeb6f73227b003e13c",
    ),
}


class QRError(RuntimeError):
    pass


class _ImageBuffer(BytesIO):
    def write(self, data):
        if self.tell() + len(data) > _MAX_IMAGE_BYTES:
            raise QRError("图片超过 16 MB，请缩小后重试。")
        return super().write(data)


def _decoder_wheel() -> str | None:
    if (
        sys.implementation.name != "cpython"
        or sys.version_info < (3, 10)
        or sys.maxsize <= 2**32
        or sysconfig.get_config_var("Py_GIL_DISABLED")
    ):
        return None
    if sys.platform == "win32":
        # Use the running interpreter's arch (x64 Python can run on Windows ARM64).
        tag = {"win-amd64": "win_amd64", "win-arm64": "win_arm64"}.get(sysconfig.get_platform())
    elif sys.platform == "linux":
        try:
            libc = os.confstr("CS_GNU_LIBC_VERSION") or ""
        except (OSError, ValueError):
            return None
        version = re.fullmatch(r"glibc (\d+)\.(\d+)(?:\.\d+)?", libc)
        if not version or tuple(map(int, version.groups())) < (2, 28):
            return None
        tag = {
            "aarch64": "manylinux_2_26_aarch64.manylinux_2_28_aarch64",
            "x86_64": "manylinux_2_27_x86_64.manylinux_2_28_x86_64",
        }.get(platform.machine().lower())
    else:
        return None
    if sys.version_info[:2] == (3, 10):
        release, abi = "3.1.0", "cp310-cp310"
    elif sys.version_info[:2] == (3, 11):
        release, abi = "3.2.2", "cp311-cp311"
    else:
        release, abi = "3.2.2", "cp312-abi3"
    if wheel := _DECODER_WHEELS.get((abi, tag)):
        directory, checksum = wheel
        filename = f"zxing_cpp-{release}-{abi}-{tag}.whl"
        return f"https://files.pythonhosted.org/packages/{directory}/{filename}#sha256={checksum}"
    return None


def _python_dependency(module: str, package: str):
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if exc.name != module:
            raise
    if not pip_install(package, alias=module):
        raise QRError(f"缺少 {package}，请在机器人使用的 Python 环境安装后重试。")
    return importlib.import_module(module)


def _decoder():
    try:
        return importlib.import_module("zxingcpp")
    except ModuleNotFoundError as exc:
        if exc.name != "zxingcpp":
            raise
    wheel = _decoder_wheel()
    if not wheel:
        raise QRError("当前平台不支持自动安装扫码库，请在机器人使用的 Python 环境安装 zxing-cpp。")
    try:
        args = package_install_command(["--no-deps", "--no-index", "--", wheel])
        result = subprocess.run(args, stdin=subprocess.DEVNULL, timeout=120, check=False)
        if result.returncode:
            raise QRError("扫码库安装失败，请检查机器人能否访问 PyPI，或手动安装 zxing-cpp。")
        importlib.invalidate_caches()
        return importlib.import_module("zxingcpp")
    except (OSError, subprocess.SubprocessError, ImportError) as exc:
        logs.warning("QR 扫码库安装失败：%s", type(exc).__name__)
        raise QRError("扫码库安装失败，请检查机器人能否访问 PyPI，或手动安装 zxing-cpp。") from exc


def encode_qr(text: str) -> BytesIO:
    """将文字生成 PNG，不需要 Pillow、扫码库或外部工具。"""
    with _dependency_lock:
        pyqrcode = _python_dependency("pyqrcode", "pyqrcode")
        _python_dependency("png", "pypng")
    qr_code = pyqrcode.create(text, error="L", encoding="utf-8")
    buffer = BytesIO()
    buffer.name = "qrcode.png"
    qr_code.png(buffer, scale=6)
    buffer.seek(0)
    return buffer


def decode_qr(image_buffer: BytesIO) -> list[str]:
    """解码一张图内的多个二维码或条码，保留 UTF-8 字节内容。"""
    if image_buffer.getbuffer().nbytes > _MAX_IMAGE_BYTES:
        raise QRError("图片超过 16 MB，请缩小后重试。")
    with _dependency_lock:
        _python_dependency("PIL", "Pillow")
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        image_buffer.seek(0)
        with Image.open(image_buffer) as source:
            if source.width * source.height > _MAX_IMAGE_PIXELS:
                raise QRError("图片像素太多，请缩小后重试。")
            upright = ImageOps.exif_transpose(source)
            if "A" in upright.getbands() or "transparency" in upright.info:
                rgba = upright.convert("RGBA")
                image = Image.new("L", rgba.size, 255)
                image.paste(rgba.convert("L"), mask=rgba.getchannel("A"))
            else:
                image = upright.convert("L")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise QRError("无法读取这张图片，请换一张静态图片。") from exc

    with _dependency_lock:
        try:
            zxing = _decoder()
        except ImportError as exc:
            raise QRError("扫码库无法加载，请检查 zxing-cpp 是否匹配当前 Python 和系统架构。") from exc
    results = []
    for item in zxing.read_barcodes(image, text_mode=zxing.TextMode.Plain):
        try:
            results.append(item.bytes.decode("utf-8"))
        except UnicodeDecodeError:
            results.append(item.text)
    return results


async def _send_qr(message: Message, target: Message, text: str) -> None:
    await message.edit("⏳ 正在生成二维码…")
    try:
        image_buffer = await asyncio.to_thread(encode_qr, text)
        await target.reply(file=image_buffer)
        await message.delete()
    except QRError as exc:
        await message.edit(f"❌ {html.escape(str(exc))}", parse_mode="html")
    except Exception as exc:
        logs.warning("QR 生成失败：%s", type(exc).__name__)
        await message.edit("❌ 生成二维码失败，请缩短文字后重试。")


@listener(
    command="qr",
    description=(
        "生成二维码图片，也能从静态图片中识别二维码或条码。\n\n"
        f"`{_HELP_PREFIX}{alias_command('qr')} <文字>`：将输入的内容生成二维码\n"
        f"`{_HELP_PREFIX}{alias_command('qr')}`：回复图片或静态贴纸可识别其内容；回复文字则把文字生成二维码"
    ),
    parameters="[文字]",
)
async def qr_code_manager(message: Message):
    text = " ".join(message.parameter)
    if text:
        return await _send_qr(message, message, text)

    replied = await message.get_reply_message()
    media = message.photo or message.sticker or message.document
    if not media and replied:
        media = replied.photo or replied.sticker or replied.document
    if media:
        await message.edit("⏳ 正在识别图片…")
        try:
            if (getattr(media, "size", 0) or 0) > _MAX_IMAGE_BYTES:
                raise QRError("图片超过 16 MB，请缩小后重试。")
            image_buffer = _ImageBuffer()
            await message.client.download_media(media, file=image_buffer)
            if not image_buffer.getbuffer().nbytes:
                raise QRError("无法下载这张图片，请重试。")
            results = await asyncio.to_thread(decode_qr, image_buffer)
            if not results:
                return await message.edit("ℹ️ 这张图片中未识别到二维码或条码。")
            summary = "\n\n".join(f"<code>{html.escape(item)}</code>" for item in results)
            if (
                len(results) <= 80
                and len(summary.encode("utf-16-le")) // 2 <= 3800
                and all(c >= " " or c in "\r\n\t" for c in summary)
            ):
                return await message.edit("✅ <b>识别结果</b>\n\n" + summary, parse_mode="html")
            output = BytesIO("\n\n".join(results).encode("utf-8"))
            output.name = "qr-result.txt"
            await message.reply(file=output)
            return await message.edit("✅ 识别结果较长，已作为文本文件发送。")
        except QRError as exc:
            return await message.edit(f"❌ {html.escape(str(exc))}", parse_mode="html")
        except Exception as exc:
            logs.warning("QR 识别失败：%s", type(exc).__name__)
            return await message.edit("❌ 识别失败，请换一张清晰的静态图片后重试。")

    if replied and replied.text:
        return await _send_qr(message, replied, replied.text)

    command = html.escape(f"-{alias_command('qr')}")
    await message.edit(
        "ℹ️ <b>二维码</b>\n\n"
        f"<code>{command} &lt;文字&gt;</code>：生成二维码\n"
        f"<code>{command}</code>：回复文字生成二维码；回复图片或静态贴纸扫码",
        parse_mode="html",
    )
