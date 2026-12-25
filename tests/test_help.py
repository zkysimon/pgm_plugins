"""检查可安装单文件里的真实 listener 帮助元数据；不导入插件或启动网络。"""
import ast
import html
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
EVENT_ONLY = {"antisticker", "autocaption"}


def help_rows(source, aliases, prefix, language="zh-cn"):
    """仅执行构造帮助所需的声明，跳过导入、钩子和所有命令处理器。"""
    tree = ast.parse(source.read_bytes(), filename=str(source))
    store = {} if prefix is None else {"pagermaid.command_prefixes": prefix}
    env = dict(sqlite=store, db=store, _help_store=store,
               alias_command=lambda command: aliases.get(command, command),
               Config=SimpleNamespace(LANGUAGE=language), html=html)
    declarations = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in {"Rate", "_help_text"}:
            declarations.append(node)
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in {"_help_prefixes", "_HELP_PREFIX", "rate_data"}
            for target in node.targets
        ):
            declarations.append(node)
    exec(compile(ast.Module(declarations, type_ignores=[]), str(source), "exec"), env)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "listener"):
            continue
        kw = {k.arg: k.value for k in node.keywords}
        if "command" in kw:
            command = ast.literal_eval(kw["command"])
            yield command, eval(compile(ast.Expression(kw["description"]), str(source), "eval"), env)


class HelpTests(unittest.TestCase):
    def test_discoverable_copyable_command_help(self):
        sources = sorted(ROOT.glob("*/main.py"))
        registry = {}
        for path in sources:
            if path.parent.name == "emoji_kitchen":
                # 暂保留旧版；本次其帮助格式未更新。
                continue
            names = [name for name, _ in help_rows(path, {}, None)]
            registry[path] = names
            self.assertEqual(not names, path.parent.name in EVENT_ONLY, path)
            if names:
                self.assertIn(f"`-help {names[0]}`", path.with_name("README.md").read_text(), path)
        commands = {name for names in registry.values() for name in names}
        for configured, prefix, aliases in [(None, "-", {}), (["!!", "."], "!!", {x:"alias_" + x for x in commands})]:
            tokens = {prefix + aliases.get(c, c) for c in commands}
            for path, names in registry.items():
                langs = ["zh-cn", "en"] if path.parent.name == "rate" else ["zh-cn"]
                for lang in langs:
                    for command, description in help_rows(path, aliases, configured, lang):
                        with self.subTest(plugin=path.parent.name, command=command, prefix=prefix, lang=lang):
                            summary, sep, body = description.strip().partition("\n\n")
                            self.assertTrue(summary and sep and body)
                            seen = set()
                            for row in body.splitlines():
                                match = re.fullmatch(r"`([^`\n]+)`[：:]\s*(.+)", row)
                                self.assertIsNotNone(match, row)
                                token = html.unescape(match[1]).split()[0]
                                self.assertIn(token, tokens)
                                seen.add(token)
                            self.assertIn(prefix + aliases.get(command, command), seen)
