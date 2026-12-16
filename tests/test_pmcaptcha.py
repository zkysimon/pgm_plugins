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

    def prepare_private(self):
        p = self.p
        self.msg.is_private = True
        self.msg.chat_id = self.msg.sender_id = 7
        self.msg.raw_text = "42"
        self.msg.reply = AsyncMock()
        p.ensure_edited_event_handler = MagicMock()
        p.restore_timeout_tasks = AsyncMock()
        p.is_target_a_bot = AsyncMock(return_value=False)
        p.is_known_user = AsyncMock(return_value=False)
        p.is_self_initiated_private_message = AsyncMock(return_value=True)
        p.should_bypass_by_common_chats = AsyncMock(return_value=False)
        p.should_bypass_by_history = AsyncMock(return_value=False)
        p.save_config({"enabled": True})
        p.save_approved({8})
        p.save_failed({7})

    async def cycle(self, *args):
        await self.command("off")
        await self.command("on")
        self.p.set_pending(7, {"answer": "new", "expires_at": 150})
        return True

    def assert_new_round(self):
        self.assertEqual(self.p.get_pending(7)["answer"], "new")
        self.assertEqual(self.p.get_approved(), {8})
        self.assertEqual(self.p.get_failed(), {7})
        self.msg.reply.assert_not_awaited()
        self.client.assert_not_awaited()

    async def test_auto_approval_crossing_round(self):
        for name in ("should_bypass_by_common_chats", "should_bypass_by_history",
                     "is_self_initiated_private_message"):
            with self.subTest(name=name):
                self.prepare_private()
                self.p.clear_pending(7)
                getattr(self.p, name).side_effect = self.cycle
                handler = (self.p.pmcaptcha_outgoing_handler if name.startswith("is_")
                           else self.p.pmcaptcha_incoming_handler)
                await handler(self.msg)
                self.assert_new_round()

    async def test_correct_answer_crossing_round_during_delete(self):
        self.prepare_private()
        self.p.set_pending(7, {"answer": "42", "expires_at": 150, "challenge_message_id": 12})
        self.client.delete_messages.side_effect = self.cycle
        await self.p.pmcaptcha_incoming_handler(self.msg)
        self.client.delete_messages.assert_awaited_once_with(7, [12])
        self.assert_new_round()

    async def test_recovery_cannot_relabel_old_event(self):
        self.prepare_private()
        async def recover(client):
            self.p.restore_timeout_tasks = AsyncMock()
            await self.cycle()
        self.p.restore_timeout_tasks.side_effect = recover
        await self.p.pmcaptcha_outgoing_handler(self.msg)
        self.assert_new_round()

    async def test_current_answer_and_explicit_add_while_disabled(self):
        self.prepare_private()
        self.p.set_pending(7, {"answer": "42", "expires_at": 150})
        await self.p.pmcaptcha_incoming_handler(self.msg)
        self.msg.reply.assert_awaited_once_with(self.p.PASS_TEXT)
        self.assertEqual(self.p.get_approved(), {7, 8})
        self.assertFalse(self.p.get_failed())
        self.assertIsNone(self.p.get_pending(7))
        await self.command("off")
        self.msg.chat_id = 9
        await self.command("add")
        self.assertEqual(self.p.get_approved(), {7, 8, 9})

    async def test_unarchive_lookup_crossing_round_suppresses_followup(self):
        self.prepare_private()
        self.p.set_pending(7, {"answer": "42", "expires_at": 150})
        self.client.get_input_entity.side_effect = self.cycle
        await self.p.pmcaptcha_incoming_handler(self.msg)
        self.client.get_input_entity.assert_awaited_once_with(7)
        self.client.assert_not_awaited()
        self.msg.reply.assert_not_awaited()
        self.assertEqual(self.p.get_approved(), {7, 8})
        self.assertEqual(self.p.get_pending(7)["answer"], "new")

    async def test_outgoing_after_lookup_crossing_round(self):
        self.prepare_private()
        async def unknown(*args):
            await self.cycle()
            return False

        self.p.is_known_user.side_effect = unknown
        await self.p.pmcaptcha_outgoing_handler(self.msg)
        self.assert_new_round()
