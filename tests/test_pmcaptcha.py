"""离线验证关闭行为。只使用内存数据库、假时钟和模拟 Telegram 客户端。"""
import asyncio
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch


def load_plugin():
    path = Path(__file__).resolve().parents[1] / "pmcaptcha" / "main.py"
    spec = importlib.util.spec_from_file_location("pmcaptcha", path)
    plugin = importlib.util.module_from_spec(spec)
    modules = {name: MagicMock() for name in (
        "pagermaid.listener", "pagermaid.enums", "pagermaid.services", "pagermaid.utils",
        "telethon", "telethon.tl.types", "telethon.tl.functions.contacts",
        "telethon.tl.functions.folders", "telethon.tl.functions.messages",
    )}
    modules["pagermaid.services"].sqlite = {}
    modules["pagermaid.listener"].listener = lambda **kw: lambda handler: handler
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(plugin)
    plugin.time = SimpleNamespace(time=lambda: 100)
    return plugin


class DisableTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = load_plugin()
        self.client = AsyncMock()
        self.client.send_message.return_value = SimpleNamespace(id=12)
        self.msg = SimpleNamespace(client=self.client, edit=AsyncMock())

    async def command(self, sub):
        self.msg.parameter = [sub]
        await self.p.pmcaptcha_command(self.msg)

    def assert_idle(self):
        self.assertFalse(self.p.get_pending_users())
        self.assertFalse(self.p._timeout_tasks)
        self.client.assert_not_awaited()
        self.client.delete_messages.assert_not_awaited()
        self.p.logs.error.assert_not_called()

    async def test_off_cancels_running_timer_and_preserves_lists(self):
        self.p.save_config({"archive_first": False})
        self.p.save_approved({8})
        self.p.save_failed({9})
        await self.p.start_challenge(self.msg, 7, self.p._verification_epoch)
        task = self.p._timeout_tasks[7]
        await asyncio.sleep(0)
        await self.command("off")
        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        await self.command("on")
        self.assertEqual(self.p.get_approved(), {8})
        self.assertEqual(self.p.get_failed(), {9})
        self.assert_idle()

    async def test_first_command_off_does_not_restore_expired(self):
        self.p.ensure_edited_event_handler = MagicMock()
        for alias in ("pmcaptcha", "verify"):
            self.p.alias_command.return_value = alias
            self.msg.raw_text = f"-{alias} off"
            self.p.save_config({"enabled": True})
            self.p.set_pending(7, {"expires_at": 90})
            await self.p.pmcaptcha_outgoing_handler(self.msg)
            await self.command("off")
            self.assertFalse(self.p.get_config()["enabled"])
            self.assert_idle()
            self.client.send_message.assert_not_awaited()

    async def test_disabled_restart_discards_expired_and_future(self):
        self.p.save_config({"enabled": False})
        self.p.set_pending(7, {"expires_at": 90})
        self.p.set_pending(8, {"expires_at": 150})
        await self.command("on")
        self.assertTrue(self.p.get_config()["enabled"])
        self.assert_idle()
        self.client.send_message.assert_not_awaited()

    async def test_off_on_during_challenge_send(self):
        async def send(*args, **kwargs):
            await self.command("off")
            await self.command("on")
            return SimpleNamespace(id=12)

        self.client.send_message.side_effect = send
        self.p.save_config({"archive_first": False})
        await self.p.start_challenge(self.msg, 7, self.p._verification_epoch)
        self.assert_idle()

    async def test_off_on_during_peer_lookup_prevents_block(self):
        async def resolve(uid):
            await self.command("off")
            await self.command("on")
            return uid

        self.client.get_input_entity.side_effect = resolve
        self.p.save_config({"delete_dialog_on_timeout": False})
        self.p.set_pending(7, {"expires_at": 90})
        await self.p.restore_timeout_tasks(self.client)
        self.client.get_input_entity.assert_awaited_once()
        self.assert_idle()

    async def test_off_after_block_prevents_followup_clear(self):
        async def block(request):
            await self.command("off")
            await self.command("on")

        self.client.side_effect = block
        await self.p.punish_user(self.client, 7, True, self.p._verification_epoch)
        self.client.assert_awaited_once()
        self.p.DeleteHistoryRequest.assert_not_called()
        self.p.logs.error.assert_not_called()

    async def test_enabled_recovery_still_punishes(self):
        self.p.set_pending(7, {"expires_at": 90})
        self.p.asyncio = SimpleNamespace(Lock=asyncio.Lock, current_task=asyncio.current_task,
                                         sleep=AsyncMock())
        await self.p.restore_timeout_tasks(self.client)
        self.assertEqual(self.client.await_count, 2)
        self.p.BlockRequest.assert_called_once()
        self.p.DeleteHistoryRequest.assert_called_once()
        self.assertEqual(self.p.get_failed(), {7})
        self.assertFalse(self.p.get_pending_users())
