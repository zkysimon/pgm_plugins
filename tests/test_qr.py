"""用模拟消息测试 QR 入口；安装了扫码轮子时，用真实图片作离线验证。"""

import importlib.util
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, patch


def load_plugin():
    path = Path(__file__).resolve().parents[1] / "qr" / "main.py"
    spec = importlib.util.spec_from_file_location("qr", path)
    plugin = importlib.util.module_from_spec(spec)
    modules = {name: MagicMock() for name in (
        "pagermaid.enums", "pagermaid.listener", "pagermaid.utils", "pagermaid.services",
    )}
    modules["pagermaid.services"].sqlite = {}
    modules["pagermaid.listener"].listener = lambda **_: lambda handler: handler
    modules["pagermaid.utils"].alias_command = lambda _: "scan"
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(plugin)
    return plugin


class QRTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin = load_plugin()
        self.message = SimpleNamespace(
            parameter=[], photo=None, sticker=None, document=None, text="",
            edit=AsyncMock(), reply=AsyncMock(), delete=AsyncMock(),
            get_reply_message=AsyncMock(return_value=None), client=AsyncMock(),
        )

    async def test_help_and_generation_do_not_load_decoder(self):
        p = self.plugin
        with (
            patch.object(p, "_decoder", side_effect=AssertionError("loaded decoder")) as decoder,
            patch.object(p, "encode_qr", return_value=BytesIO(b"PNG")) as encode,
        ):
            await p.qr_code_manager(self.message)
            self.assertIn("-scan", self.message.edit.await_args.args[0])
            self.message.parameter = ["生成", "测试"]
            await p.qr_code_manager(self.message)
            encode.assert_called_once_with("生成 测试")
            decoder.assert_not_called()
            self.message.reply.assert_awaited_once()
            self.message.delete.assert_awaited_once()
            p.pip_install.assert_not_called()

    async def test_scan_reads_stream_even_when_download_returns_none(self):
        async def download(media, *, file):
            self.assertIs(media, self.message.document)
            file.write(b"fixture")

        self.message.document = SimpleNamespace(size=7)
        self.message.client.download_media.side_effect = download
        with patch.object(self.plugin, "decode_qr", side_effect=lambda file: [file.getvalue().decode(), "<x>"]):
            await self.plugin.qr_code_manager(self.message)
        self.assertIn("<code>fixture</code>", self.message.edit.await_args.args[0])
        self.assertIn("<code>&lt;x&gt;</code>", self.message.edit.await_args.args[0])

    async def test_oversized_media_is_not_downloaded(self):
        self.message.document = SimpleNamespace(size=self.plugin._MAX_IMAGE_BYTES + 1)
        await self.plugin.qr_code_manager(self.message)
        self.assertIn("超过 16 MB", self.message.edit.await_args.args[0])
        self.message.client.download_media.assert_not_awaited()

    def test_windows_arm64_selects_matching_hash_checked_abi3_wheel(self):
        p = self.plugin
        with (
            patch.object(p.sys, "platform", "win32"),
            patch.object(p.sys, "version_info", (3, 13, 0)),
            patch.object(p.sysconfig, "get_platform", return_value="win-arm64"),
            patch.object(p.sysconfig, "get_config_var", return_value=0),
        ):
            wheel = p._decoder_wheel()
        self.assertRegex(wheel, r"zxing_cpp-3\.2\.2-cp312-abi3-win_arm64\.whl#sha256=[0-9a-f]{64}$")

    def test_musl_is_not_automatically_built(self):
        p = self.plugin
        with patch.object(p.sys, "platform", "linux"), patch.object(p.os, "confstr", return_value=None):
            self.assertIsNone(p._decoder_wheel())

    @skipUnless(
        all(importlib.util.find_spec(name) for name in ("PIL", "pyqrcode", "png", "zxingcpp")),
        "requires local QR Python wheels",
    )
    async def test_real_scanner_reads_chinese_multiple_codes_and_transparent_png(self):
        from PIL import Image

        p = self.plugin
        expected = {"中文 / 测试 ✅", "https://example.invalid/?a=1&b=2"}
        images = [Image.open(p.encode_qr(text)).convert("RGBA") for text in sorted(expected)]
        canvas = Image.new("RGBA", (sum(i.width for i in images) + 80, max(i.height for i in images) + 40))
        left = 20
        for image in images:
            canvas.paste(image, (left, 20))
            left += image.width + 40
        content = BytesIO()
        canvas.rotate(90, expand=True).save(content, "PNG")
        self.assertEqual(set(p.decode_qr(content)), expected)

        async def download(media, *, file):
            file.write(content.getvalue())

        self.message.photo = object()
        self.message.client.download_media.side_effect = download
        await p.qr_code_manager(self.message)
        self.assertIn("中文 / 测试 ✅", self.message.edit.await_args.args[0])
        self.assertIn("?a=1&amp;b=2", self.message.edit.await_args.args[0])
        p.pip_install.assert_not_called()
