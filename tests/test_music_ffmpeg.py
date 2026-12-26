"""只用本地测试轮子和模拟 Telegram 回调验证 FFmpeg 准备流程。"""

import asyncio
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch
import zipfile


def load_plugin():
    path = Path(__file__).resolve().parents[1] / "music" / "main.py"
    spec = importlib.util.spec_from_file_location("music", path)
    plugin = importlib.util.module_from_spec(spec)
    modules = {name: MagicMock() for name in (
        "httpx", "pagermaid.enums", "pagermaid.listener", "pagermaid.services",
        "pagermaid.utils", "telethon.errors", "telethon.tl.types",
    )}
    modules["pagermaid.services"].sqlite = {}
    modules["pagermaid.listener"].listener = lambda **_: lambda handler: handler
    modules["pagermaid.utils"].alias_command = lambda _: "songs"
    modules["httpx"].HTTPError = OSError
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(plugin)
    return plugin


class FFmpegTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.plugin = load_plugin()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.plugin.FFMPEG_DIR = Path(tmp.name) / "ffmpeg"
        self.plugin.WORK_DIR = Path(tmp.name) / "songs"
        self.msg = SimpleNamespace(chat_id=7, edit=AsyncMock())

    def fake_wheel(self):
        wheel_bytes = io.BytesIO()
        with zipfile.ZipFile(wheel_bytes, "w") as archive:
            archive.writestr("imageio_ffmpeg/binaries/fake", b"test-executable")
            archive.writestr("../../do-not-extract", b"test-unused")
        data = wheel_bytes.getvalue()
        wheel = ("example", "fake-tag", self.plugin.sha256(data).hexdigest(), "fake")
        response = self.plugin.httpx.Client.return_value.__enter__.return_value
        response.stream.return_value.__enter__.return_value.iter_bytes.return_value = [data]
        return wheel

    async def test_verified_download_is_once_and_survives_song_cleanup(self):
        p = self.plugin
        wheel = self.fake_wheel()
        with (
            patch.dict(os.environ, {"PGM_MUSIC_FFMPEG": ""}),
            patch.object(p, "_ffmpeg_wheel", return_value=wheel),
            patch.object(p.shutil, "which", return_value=None),
            patch.object(p.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout=b"ffmpeg version test"
            )) as check,
        ):
            left, right = await asyncio.gather(
                asyncio.to_thread(p._ensure_ffmpeg), asyncio.to_thread(p._ensure_ffmpeg),
            )
            self.assertEqual(left, right)
            self.assertEqual(Path(left).read_bytes(), b"test-executable")
            self.assertEqual(list(Path(left).parent.iterdir()), [Path(left)])
            p.httpx.Client.assert_called_once()
            check.assert_called_once()
            p._ensure_dir()
            p._clear_cache()
            self.assertEqual(p._ensure_ffmpeg(), left)
            p.httpx.Client.assert_called_once()

    def test_bad_hash_rejects_before_execution_and_leaves_no_partial_binary(self):
        p = self.plugin
        address, tag, _, member = self.fake_wheel()
        wheel = (address, tag, "0" * 64, member)
        with patch.object(p.subprocess, "run") as check:
            with self.assertRaisesRegex(p.FFmpegError, "校验失败"):
                p._pull_ffmpeg(wheel, p._managed_ffmpeg(wheel))
        self.assertEqual(list(p._managed_ffmpeg(wheel).parent.iterdir()), [])
        check.assert_not_called()

    def test_system_precedes_download_and_unknown_platform_stops(self):
        p = self.plugin
        with (
            patch.dict(os.environ, {"PGM_MUSIC_FFMPEG": ""}),
            patch.object(p, "_ffmpeg_wheel", return_value=None),
            patch.object(p.shutil, "which", side_effect=["/opt/ffmpeg", None]),
        ):
            self.assertEqual(p._ensure_ffmpeg(), os.path.abspath("/opt/ffmpeg"))
            with self.assertRaisesRegex(p.FFmpegError, "当前平台"):
                p._ensure_ffmpeg()
        p.httpx.Client.assert_not_called()

    def test_media_client_reuses_only_ytdlp_default_user_agent(self):
        p = self.plugin
        defaults = {"User-Agent": "FixtureClient/7", "X-Fixture-Header": "not-copied"}
        ytdlp = SimpleNamespace(utils=SimpleNamespace(std_headers=defaults))
        with patch.object(p, "_ensure_ytdlp", return_value=ytdlp):
            p._http_client(None)
        self.assertEqual(
            p.httpx.Client.call_args.kwargs["headers"], {"User-Agent": "FixtureClient/7"},
        )
        self.assertEqual(defaults["X-Fixture-Header"], "not-copied")

    def test_range_requests_reuse_ua_with_offline_http_transport(self):
        try:
            import httpx
        except ImportError:
            self.skipTest("optional httpx is required for MockTransport")
        p = self.plugin
        fixture = b"local test fixture"
        headers = []
        defaults = {"User-Agent": "FixtureClient/8", "X-Fixture-Header": "not-copied"}
        ytdlp = SimpleNamespace(utils=SimpleNamespace(std_headers=defaults))

        def serve(request):
            headers.append(request.headers)
            start, end = map(int, request.headers["Range"].split("=")[1].split("-"))
            body = fixture[start:end + 1]
            return httpx.Response(
                206, content=body,
                headers={"Content-Range": f"bytes {start}-{end}/{len(fixture)}"},
            )

        def client(**kwargs):
            return httpx.Client(**kwargs, transport=httpx.MockTransport(serve))

        with (
            patch.object(p, "_ensure_ytdlp", return_value=ytdlp),
            patch.object(p, "httpx", SimpleNamespace(Timeout=httpx.Timeout, Client=client)),
        ):
            with p._http_client(None) as http:
                self.assertEqual(p._media_size(http, "https://fixture.invalid/data"), len(fixture))
                self.assertEqual(
                    p._get_range(http, "https://fixture.invalid/data", 1, 4), fixture[1:5],
                )
        self.assertEqual(len(headers), 2)
        for received in headers:
            self.assertEqual(received["User-Agent"], "FixtureClient/8")
            self.assertNotIn("X-Fixture-Header", received)
            self.assertNotIn("Cookie", received)
            self.assertNotIn("Authorization", received)

    def test_windows_selects_interpreter_architecture_not_host_cpu(self):
        p = self.plugin
        with (
            patch.object(p.sys, "platform", "win32"),
            patch.object(p.sysconfig, "get_platform", return_value="win-amd64"),
            patch.object(p.platform, "machine", return_value="ARM64"),
        ):
            self.assertEqual(p._ffmpeg_wheel()[1], "win_amd64")

    async def test_information_and_cache_subcommands_never_prepare_ffmpeg(self):
        p = self.plugin
        row = {"id": "x", "title": "Test", "channel": "Artist", "url": "https://example.invalid"}
        with (
            patch.object(p, "_rank_candidates", AsyncMock(return_value=([row], [row]))),
            patch.object(p, "_diag_sync", return_value=["ℹ️ 假结果"]),
            patch.object(p, "_ensure_ffmpeg") as install,
            patch.object(p, "_cache_get", return_value={"path": "song.mp3"}),
            patch.object(p, "_send", AsyncMock()) as send,
        ):
            for args in ("", "cfg", "clean", "diag", "l Test", "1"):
                self.msg.arguments = args
                await p.music(self.msg, None)
            install.assert_not_called()
            send.assert_awaited_once()

    async def test_command_threads_resolved_executable_into_both_download_paths(self):
        p = self.plugin
        self.msg.arguments = "Test"
        row = {"id": "x", "title": "Test", "channel": "Artist", "url": "https://example.invalid"}
        executable = "/temp/managed/ffmpeg"
        with (
            patch.object(p, "_rank_candidates", AsyncMock(return_value=([row], [row]))),
            patch.object(p, "_ensure_ffmpeg", return_value=executable),
            patch.object(p, "_yt_resolve", return_value={"url": row["url"]}),
            patch.object(p, "_parallel_download"),
            patch.object(p, "_to_mp3", side_effect=RuntimeError("try fallback")) as convert,
            patch.object(p, "_yt_download_sync", return_value=("song.mp3", {})) as fallback,
            patch.object(p, "_probe_duration", return_value=0) as probe,
            patch.object(p, "_fetch_thumb", AsyncMock(return_value=None)),
            patch.object(p, "_send", AsyncMock()) as send,
        ):
            await p.music(self.msg, None)
            self.assertEqual(convert.call_args.args[-1], executable)
            self.assertEqual(fallback.call_args.args[-1], executable)
            probe.assert_called_once_with("song.mp3", executable)
            send.assert_awaited_once()
