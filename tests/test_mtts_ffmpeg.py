"""离线回放 mtts 命令，不请求微软或 Telegram。"""
import asyncio
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, patch


def load_plugin(utils):
    path = Path(__file__).resolve().parents[1] / "mtts" / "main.py"
    spec = importlib.util.spec_from_file_location("mtts_plugin", path)
    module = importlib.util.module_from_spec(spec)
    modules = {n: MagicMock() for n in (
        "telethon.errors", "telethon.tl.types", "pagermaid.enums",
        "pagermaid.listener", "pagermaid.services", "edge_tts",
    )}
    modules["pagermaid.listener"].listener = lambda **kw: lambda f: f
    modules["pagermaid.services"].sqlite = {}
    modules["pagermaid.utils"] = utils
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


class MttsFFmpegTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.utils = MagicMock()
        self.utils.alias_command = str
        self.p = load_plugin(self.utils)
        self.msg = SimpleNamespace(chat_id=42, arguments="测试", edit=AsyncMock(),
                                   delete=AsyncMock(), client=SimpleNamespace(send_file=AsyncMock()))
        self.enterContext(patch.dict(sys.modules, {"pagermaid.utils": self.utils}))

    def test_system_tool_skips_installer(self):
        with patch.object(self.p.shutil, "which", return_value="/bin/ffmpeg"):
            self.assertEqual(self.p._resolve_ffmpeg(), "/bin/ffmpeg")
        self.utils.pip_install.assert_not_called()

    def test_music_cache_skips_installer(self):
        with patch.object(self.p.shutil, "which", return_value=None), \
             patch.object(self.p, "_music_ffmpeg", return_value="/cached/ffmpeg"):
            self.assertEqual(self.p._resolve_ffmpeg(), "/cached/ffmpeg")
        self.utils.pip_install.assert_not_called()

    async def test_failed_install_single_flight_and_cooldown(self):
        self.utils.pip_install.return_value = False
        with patch.object(self.p.shutil, "which", return_value=None), \
             patch.object(self.p, "_music_ffmpeg", return_value=None):
            result = await asyncio.gather(*[asyncio.to_thread(self.p._resolve_ffmpeg) for _ in range(3)])
        self.assertEqual(result, [None, None, None])
        self.utils.pip_install.assert_called_once_with("imageio-ffmpeg", alias="imageio_ffmpeg")

    async def run_command(self, source):
        async def synth(module, text, config, path):
            Path(path).write_bytes(source)
        sent = []
        async def send(chat_id, *, file, **kw):
            sent.append((Path(file).read_bytes(), kw))
        self.msg.client.send_file.side_effect = send
        with patch.object(self.p, "ensure_edge_tts", AsyncMock(return_value=(object(), ""))), \
             patch.object(self.p, "_synthesize", synth):
            await self.p.mtts(self.msg)
        self.assertEqual(len(sent), 1)
        self.msg.delete.assert_awaited()
        return sent[0]

    @skipUnless(importlib.util.find_spec("imageio_ffmpeg"), "需 imageio-ffmpeg 运行真实转码")
    async def test_no_path_ffmpeg_or_probe_real_ogg_voice_note(self):
        from imageio_ffmpeg import get_ffmpeg_exe
        binary = get_ffmpeg_exe()
        self.assertTrue(os.path.isabs(binary))
        # 以静音生成与 TTS 同类的 MP3 输入；随后屏蔽系统 FFmpeg/ffprobe。
        mp3 = subprocess.check_output([binary, "-v", "error", "-f", "lavfi", "-i",
                                      "anullsrc=r=24000:cl=mono", "-t", "2", "-f", "mp3", "pipe:1"])
        self.utils.pip_install.return_value = True
        self.p.DocumentAttributeAudio = lambda **kw: SimpleNamespace(**kw)
        self.msg.reply_to = SimpleNamespace(forum_topic=True, reply_to_msg_id=17)
        with patch.dict(os.environ, {"PATH": ""}), patch.object(self.p, "_music_ffmpeg", return_value=None):
            data, kw = await self.run_command(mp3)
        self.assertTrue(data.startswith(b"OggS"))
        self.assertIn(b"OpusHead", data[:128])
        self.assertTrue(kw["voice_note"])
        self.assertEqual(kw["reply_to"], 17)
        self.assertEqual(kw["mime_type"], "audio/ogg")
        self.assertEqual(kw["attributes"][0].duration, 2)
        self.assertNotIn("caption", kw)
        self.utils.pip_install.assert_called_once()

    async def test_fallback_preserves_mp3_and_explains_reason(self):
        for binary, expected in [(None, "不可用"), ("/unusable/ffmpeg", "转码失败")]:
            with self.subTest(binary=binary), patch.object(self.p, "_resolve_ffmpeg", return_value=binary):
                data, kw = await self.run_command(b"fake MP3")
                self.assertFalse(kw["voice_note"])
                self.assertIn(expected, kw["caption"])
                self.assertEqual(data, b"fake MP3")
