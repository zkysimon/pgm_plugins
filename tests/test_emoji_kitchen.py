"""离线回放命令；可选本地索引集成测试不会访问 Google 或 Telegram。"""
import importlib.util
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

URL = "https://www.gstatic.com/android/keyboard/emojikitchen/20201001/u1f602/u1f602_u1f60d.png"
ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("kitchen_plugin", ROOT / "emoji_kitchen/main.py")
    module = importlib.util.module_from_spec(spec)
    mocks = {k: MagicMock() for k in ("pagermaid.listener", "pagermaid.enums",
                                      "pagermaid.services", "pagermaid.utils")}
    mocks["pagermaid.listener"].listener = lambda **kw: lambda f: f
    mocks["pagermaid.services"].sqlite = {"pagermaid.command_prefixes": ["!!"]}
    mocks["pagermaid.utils"].alias_command = lambda name: "mix"
    with patch.dict(sys.modules, mocks):
        spec.loader.exec_module(module)
    return module


def message(*args):
    return SimpleNamespace(parameter=args, edit=AsyncMock(), reply=AsyncMock(), delete=AsyncMock())


class KitchenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = load()
        self.p.pip_install.side_effect = AssertionError("offline tests do not install packages")

    async def test_help_and_unmatched(self):
        m = message()
        await self.p.emoji_kitchen(m)
        self.assertIn("<code>!!mix 😂😍</code>", m.edit.await_args.args[0])
        for result, expected in [(None, "不同的表情"), (("😂", "🍏", None), "暂无")]:
            m = message("😂🍏")
            with patch.object(self.p, "_lookup", return_value=result), patch.object(
                self.p, "_download", new_callable=AsyncMock
            ) as fetch:
                await self.p.emoji_kitchen(m)
                fetch.assert_not_called()
            self.assertIn(expected, m.edit.await_args.args[0])
            m.reply.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "需要 Pillow")
    async def test_reply_webp_to_current_message_or_network_failure(self):
        from PIL import Image
        src = BytesIO()
        Image.new("RGBA", (256, 128), (255, 255, 0, 128)).save(src, "PNG")
        with patch.object(self.p, "_lookup", return_value=("😂", "😍", URL)), patch.object(
            self.p, "_download", new_callable=AsyncMock, return_value=src.getvalue()
        ) as fetch:
            m = message("😂😍")
            await self.p.emoji_kitchen(m)
            fetch.assert_awaited_once_with(URL)
            out = m.reply.await_args.kwargs["file"]
            self.assertEqual(out.name, "sticker.webp")
            with Image.open(out) as webp:
                self.assertEqual((webp.format, webp.size, webp.mode), ("WEBP", (512, 256), "RGBA"))
            m.delete.assert_awaited_once()
            fetch.side_effect = self.p.KitchenError("无法连接图片服务器，请稍后重试。")
            m = message("😂", "😍")
            await self.p.emoji_kitchen(m)
            self.assertIn("图片服务器", m.edit.await_args.args[0])
            m.reply.assert_not_called()
            m.delete.assert_not_called()
        with self.assertRaises(self.p.KitchenError):
            self.p._sticker(b"not PNG")
        large = BytesIO()
        Image.new("1", (2049, 2049)).save(large, "PNG")
        with self.assertRaisesRegex(self.p.KitchenError, "尺寸"):
            self.p._sticker(large.getvalue())

    async def test_unexpected_urls_rejected_before_get(self):
        for value in [URL.replace("www.gstatic.com", "bad.example"), URL + "?u=else",
                      URL.replace("https://", "http://"), URL.replace("_u1f60d.png", "/../x"),
                      URL.replace("u1f602_", "u1f603_")]:
            with self.subTest(value=value), self.assertRaises(self.p.KitchenError):
                await self.p._download(value)

    @unittest.skipUnless(importlib.util.find_spec("emoji_mixer") and importlib.util.find_spec("emoji"),
                         "可选：安装 emoji、emoji-mixer==2.2.1 后检测真实索引")
    async def test_real_local_index_order_and_sequences(self):
        self.assertEqual(self.p._lookup("😂😍")[2], self.p._lookup("😍 😂")[2])
        self.assertRegex(self.p._lookup("😂😂 😍")[2], self.p._ASSET)
        self.assertEqual(self.p._lookup("❤ ❤️ 🔥")[2], self.p._lookup("❤️🔥")[2])
        self.assertEqual(self.p._lookup("👨‍🚀 😃")[:2], ("👨‍🚀", "😃"))
        self.assertIsNone(self.p._lookup("😂 😂"))
        self.assertIsNone(self.p._lookup("abc"))
