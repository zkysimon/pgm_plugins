"""用假消息和本地归档测试 -st；不访问 Telegram 或测速服务器。"""
import asyncio
import hashlib
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch
import zipfile


def load_plugin():
    path = Path(__file__).resolve().parents[1] / "speedtest" / "main.py"
    spec = importlib.util.spec_from_file_location("plugin_speedtest", path)
    p = importlib.util.module_from_spec(spec)
    mods = {key: MagicMock() for key in (
        "pagermaid.enums", "pagermaid.listener", "pagermaid.utils", "pagermaid.services", "aiohttp",
    )}
    mods["pagermaid.services"].sqlite = {}
    mods["pagermaid.listener"].listener = lambda **kwargs: lambda func: func
    mods["pagermaid.utils"].alias_command = lambda command: command
    mods["aiohttp"].ClientError = ConnectionError
    with patch.dict(sys.modules, mods):
        spec.loader.exec_module(p)
    return p


class SpeedtestTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = p = load_plugin()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        p.PLUGIN_DIR = self.root / "plugin"
        p.CACHE_DIR = self.root / "cache"
        for obj, attr, value in (
            (p.os, "get_exec_path", lambda: []),
            (p.platform, "machine", lambda: "ARM64"),
            (p.platform, "system", lambda: "Windows"),
        ):
            self.enterContext(patch.object(obj, attr, value))
        self.enterContext(patch.object(sys, "getwindowsversion", create=True,
                                       return_value=SimpleNamespace(build=26100)))
        self.msg = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock(), parameter=["list"],
                                   chat_id=-123, id=123, client=SimpleNamespace(send_file=AsyncMock()))

    def fixture(self, package="win64.zip"):
        exe = b"mock bytes"
        buf = BytesIO()
        if package.endswith(".zip"):
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("speedtest.exe", exe)
                zf.writestr("../../unrelated", b"never unpacked")
        else:
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                member = tarfile.TarInfo("speedtest")
                member.size = len(exe)
                tf.addfile(member, BytesIO(exe))
        data = buf.getvalue()
        self.p.PACKAGES[package] = (hashlib.sha256(data).hexdigest(), hashlib.sha256(exe).hexdigest())
        return data

    def test_platforms_and_refusals(self):
        package = self.p._package
        for sysname, mach, build, want in (
            ("Windows", "AMD64", 19045, "win64.zip"),
            ("Windows", "ARM64", 26100, "win64.zip"),
            ("Windows", "ARM64", 19045, None),
            ("Windows", "x86", 26100, None),
            ("Darwin", "arm64", 0, None),
            ("Linux", "armv7l", 0, "linux-armhf.tgz"),
            ("Linux", "aarch64", 0, "linux-aarch64.tgz"),
            ("Linux", "x86_64", 0, "linux-x86_64.tgz"),
            ("Linux", "riscv64", 0, None),
        ):
            with self.subTest(sysname=sysname, mach=mach, build=build):
                self.assertEqual(package(sysname, mach, build), want)

    async def test_list_command_concurrent_first_download_and_offline_cache(self):
        p = self.p
        data = self.fixture()
        download = AsyncMock(return_value=data)
        servers = json.dumps({"servers": [{"id": 7, "name": "Example", "country": "US", "location": "Demo"}]}).encode()
        def mock_cli(cmd, **_):
            return b"Speedtest by Ookla" if "--version" in cmd else servers
        with patch.object(p, "_download", download), patch.object(p, "run_command", AsyncMock(side_effect=mock_cli)) as run:
            await asyncio.gather(p.speedtest(self.msg), p.speedtest(self.msg))
            await p.speedtest(self.msg)
        download.assert_awaited_once_with("win64.zip")
        target = p.CACHE_DIR / "win64.zip" / "speedtest.exe"
        self.assertEqual(target.read_bytes(), b"mock bytes")
        self.assertFalse((self.root / "unrelated").exists())
        lists = [c.args[0] for c in run.await_args_list if "-L" in c.args[0]]
        self.assertEqual(len(lists), 3)
        self.assertEqual(lists[0][0], str(target))
        self.assertIn("Example", self.msg.edit.await_args.args[0])

    async def test_incorrect_download_never_executes(self):
        p = self.p
        self.fixture()
        with patch.object(p, "_download", AsyncMock(return_value=b"incorrect")), patch.object(p, "run_command", AsyncMock()) as run:
            await p.speedtest(self.msg)
        run.assert_not_awaited()
        self.assertFalse(p.CACHE_DIR.exists())
        self.assertIn("校验失败", self.msg.edit.await_args.args[0])

    async def test_incompatible_package_not_left_in_cache(self):
        p = self.p
        data = self.fixture()
        with patch.object(p, "_download", AsyncMock(return_value=data)), patch.object(p, "run_command", AsyncMock(side_effect=OSError())):
            await p.speedtest(self.msg)
        self.assertFalse((p.CACHE_DIR / "win64.zip" / "speedtest.exe").exists())
        self.assertIn("无法在此系统运行", self.msg.edit.await_args.args[0])

    async def test_no_download_on_unsupported_machine(self):
        p = self.p
        with patch.object(p.platform, "machine", return_value="i386"), patch.object(p, "_download", AsyncMock()) as dl:
            await p.speedtest(self.msg)
        dl.assert_not_awaited()
        self.assertIn("Windows/i386", self.msg.edit.await_args.args[0])

    async def test_system_ookla_before_cache_even_on_unsupported_platform(self):
        p = self.p
        wrong, right = self.root / "wrong", self.root / "right"
        for folder in (wrong, right):
            folder.mkdir()
            candidate = folder / "speedtest.exe"
            candidate.touch()
            candidate.chmod(0o700)
        with patch.object(p.os, "get_exec_path", return_value=[str(wrong), str(right)]), patch.object(p.platform, "machine", return_value="other"), patch.object(p, "run_command", AsyncMock(side_effect=[b"speedtest-cli 2.1.3", b"Speedtest by Ookla 1.2.0"])), patch.object(p, "_download", AsyncMock()) as dl:
            self.assertEqual(await p._ensure_cli(self.msg), right / "speedtest.exe")
        dl.assert_not_awaited()

    async def test_linux_only_known_legacy_cache_or_verified_tar(self):
        p = self.p
        package = "linux-x86_64.tgz"
        data = self.fixture(package)
        p.PLUGIN_DIR.mkdir()
        legacy = p.PLUGIN_DIR / "speedtest"
        legacy.write_bytes(b"mock bytes")
        legacy.chmod(0o700)
        with patch.object(p.platform, "system", return_value="Linux"), patch.object(p.platform, "machine", return_value="x86_64"), patch.object(p, "_download", AsyncMock(return_value=data)) as dl, patch.object(p, "run_command", AsyncMock()):
            self.assertEqual(await p._ensure_cli(self.msg), legacy)
            dl.assert_not_awaited()
            legacy.write_bytes(b"not a checked binary")
            target = await p._ensure_cli(self.msg)
            self.assertNotEqual(target, legacy)
            self.assertEqual(target.read_bytes(), b"mock bytes")
            dl.assert_awaited_once_with(package)

    async def test_server_id_keeps_photo_and_reply(self):
        p = self.p
        self.msg.parameter = ["12345"]
        result = {"ping": {"latency": 1.2, "jitter": 0.1}, "server": {"name": "demo", "country": "US", "location": "Test"},
                  "download": {"bandwidth": 50}, "upload": {"bandwidth": 20}, "result": {"url": "https://www.speedtest.net/result/c/fixture"}}
        with patch.object(p, "_ensure_cli", AsyncMock(return_value="installed")), patch.object(p, "run_command", AsyncMock(return_value=json.dumps(result).encode())) as run, patch.object(p, "_prepare_result_photo", AsyncMock(return_value="photo")):
            await p.speedtest(self.msg)
        self.assertIn("--server-id=12345", run.await_args.args[0])
        self.assertEqual(self.msg.client.send_file.await_args.kwargs["reply_to"], 123)
        self.msg.delete.assert_awaited_once()

    async def test_download_stream_size_and_http_checks(self):
        p = self.p
        response = MagicMock(status=200)
        response.content.iter_chunked.return_value.__aiter__.return_value = [b"x" * 6, b"x" * 5]
        session = p.aiohttp.ClientSession.return_value.__aenter__.return_value
        session.get = MagicMock()
        session.get.return_value.__aenter__.return_value = response
        with patch.object(p, "ARCHIVE_LIMIT", 10):
            with self.assertRaisesRegex(p.CLIError, "太大"):
                await p._download("win64.zip")
            response.status = 302
            with self.assertRaisesRegex(p.CLIError, "302"):
                await p._download("win64.zip")
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])

    async def test_timeout_stops_child(self):
        p = self.p
        proc = MagicMock(returncode=None)
        async def wait():
            if not proc.kill.called:
                await asyncio.sleep(60)
            return b"", b""
        proc.communicate = wait
        with patch.object(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc)):
            with self.assertRaises(asyncio.TimeoutError):
                await p.run_command(["fake"], timeout=0.005)
        proc.kill.assert_called_once()
