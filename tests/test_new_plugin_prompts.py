"""从插件注册的真实处理器进入；用虚构消息、邮箱服务和调度器，不连接 Telegram。"""
import html
import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Plugin:
    def __init__(self, name):
        self.commands = {}
        self.events = []
        self.store = {"pagermaid.command_prefixes": ["!!"]}
        self.alias = {name: "alias_" + name}
        self.scheduler = Mock()
        self.scheduler.get_job.return_value = None

        def listener(**options):
            def register(callback):
                if "command" in options:
                    self.commands[options["command"]] = (callback, options)
                else:
                    self.events.append((callback, options))
                return callback
            return register

        def module(name, **attrs):
            m = ModuleType(name)
            m.__dict__.update(attrs)
            return m
        modules = {pkg: module(pkg) for pkg in (
            "telethon", "telethon.tl", "telethon.tl.functions", "pagermaid",
        )}
        modules.update({
            "pagermaid.enums": module("pagermaid.enums", Message=type("Message", (), {})),
            "pagermaid.services": module("pagermaid.services", sqlite=self.store, scheduler=self.scheduler, bot=Mock()),
            "pagermaid.listener": module("pagermaid.listener", listener=listener),
            "pagermaid.utils": module("pagermaid.utils", alias_command=lambda command: self.alias.get(command, command),
                                      pip_install=Mock(side_effect=AssertionError("unexpected installation"))),
            "telethon.tl.functions.users": module("telethon.tl.functions.users", GetFullUserRequest=lambda uid: uid),
        })
        with patch.dict(sys.modules, modules):
            spec = importlib.util.spec_from_file_location("plugin_under_test", ROOT / name / "main.py")
            self.mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.mod)


def event(args="", **fields):
    defaults = dict(arguments=args, parameter=args.split(), chat_id=321, reply_to_msg_id=None,
                    is_private=True, text=args, edit=AsyncMock(), delete=AsyncMock())
    return NS(**(defaults | fields))


class PromptTests(unittest.IsolatedAsyncioTestCase):
    async def test_mail_help_errors_and_copyable_results(self):
        for name, address_key in [("addy", "email"), ("relay", "full_address")]:
            with self.subTest(plugin=name):
                p = Plugin(name)
                run, config = p.commands[name]
                self.assertIn(f"`!!alias_{name} del all`", config["description"])
                msg = event()
                await run(msg)
                self.assertIn(f"<code>!!alias_{name} key &lt;密钥&gt;</code>", msg.edit.await_args.args[0])
                msg = event("key fixture-not-a-secret")
                await run(msg)
                self.assertTrue(msg.edit.await_args.args[0].startswith("✅"))
                self.assertNotIn("fixture-not-a-secret", str(msg.edit.await_args))
                self.assertEqual(p.store[name + "_key"], "fixture-not-a-secret")
                p.mod.get_aliases = Mock(return_value=[{"id": 41, address_key: "a<&@example.invalid"}])
                p.mod.delete_alias = Mock()
                p.mod.create_alias = Mock(return_value="n<&@example.invalid")
                for args, expected in [
                    ("", "<code>n&lt;&amp;@example.invalid</code>"),
                    ("list", "1. <code>a&lt;&amp;@example.invalid</code>"),
                    ("del x", f"<code>!!alias_{name} del &lt;序号&gt;</code>"),
                    ("del 2", f"<code>!!alias_{name} list</code>"),
                    ("del 1", "✅ 已删除邮箱别名"),
                ]:
                    msg = event(args)
                    await run(msg)
                    self.assertIn(expected, msg.edit.await_args.args[0])
                    self.assertEqual(msg.edit.await_args.kwargs["parse_mode"], "html")
                p.mod.delete_alias.assert_called_once_with(41)
                p.mod.delete_alias.side_effect = RuntimeError("not-for-chat")
                msg = event("del all")
                await run(msg)
                self.assertNotIn("not-for-chat", msg.edit.await_args.args[0])
                self.assertFalse(msg.edit.await_args.args[0].startswith("✅"))

    async def test_dc_private_usage_and_escaped_group(self):
        run, _ = Plugin("dc").commands["dc"]
        msg = event()
        await run(msg)
        self.assertIn("<code>!!alias_dc &lt;用户名&gt;</code>", msg.edit.await_args.args[0])
        msg = event(is_private=False, get_chat=AsyncMock(return_value=NS(title="<群&>", photo=NS(dc_id=2))))
        await run(msg)
        first, last = msg.edit.await_args_list
        self.assertTrue(first.args[0].startswith("⏳"))
        self.assertIn("&lt;群&amp;&gt;", last.args[0])
        self.assertIn("<code>DC 2</code>", last.args[0])

    async def test_cron_runtime_help_and_management(self):
        plugin = Plugin("send_cron")
        run, cfg = plugin.commands["send_cron"]
        self.assertTrue(cfg["need_admin"])
        for args in ("", "h"):
            msg = event(args)
            await run(msg)
            for suffix in ("list", "list all", "rm <ID>", "pause <ID>", "resume <ID>"):
                self.assertIn(f"<code>!!alias_send_cron {html.escape(suffix)}</code>", msg.edit.await_args.args[0])
        msg = event("pause")
        await run(msg)
        self.assertIn("<code>!!alias_send_cron pause &lt;ID&gt;</code>", msg.edit.await_args.args[0])
        msg = event("0 0 9 * * * | 早餐 <&>")
        await run(msg)
        self.assertEqual(plugin.store["send_cron_tasks"][0]["msg"], "早餐 <&>")
        for args, expected in [("list", "早餐 &lt;&amp;&gt;"), ("pause 1", "已暂停"),
                               ("resume 1", "已恢复"), ("rm 1", "已删除")]:
            msg = event(args)
            await run(msg)
            self.assertIn(expected, msg.edit.await_args.args[0])
            self.assertEqual(msg.edit.await_args.kwargs["parse_mode"], "html")
        self.assertEqual(plugin.store["send_cron_tasks"], [])

    async def test_auto_delete_remains_a_silent_outgoing_listener(self):
        p = Plugin("auto_del_cmd_execute")
        self.assertFalse(p.commands)
        (run, opts), = p.events
        self.assertEqual(opts, {"outgoing": True, "incoming": False})
        for text, deleted in [(" /foo", True), ("no slash", False), ("-foo", False)]:
            msg = event(text)
            await run(msg)
            self.assertEqual(msg.delete.await_count, int(deleted))
            msg.edit.assert_not_awaited()
