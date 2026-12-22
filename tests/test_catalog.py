"""检查供旧 PagerMaid 与 RustMaid 共用的插件目录。"""

from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUSTMAID = os.environ.get("RUSTMAID_TEST_BIN")


def read_catalog():
    return json.loads((ROOT / "list.json").read_text(encoding="utf-8"))["list"]


class CatalogTests(unittest.TestCase):
    def test_short_description_has_only_the_canonical_key(self):
        rows = read_catalog()
        self.assertTrue(rows)
        self.assertEqual(
            {row["name"] for row in rows},
            {source.parent.name for source in ROOT.glob("*/main.py")},
        )
        for row in rows:
            with self.subTest(plugin=row["name"]):
                self.assertNotIn("des-short", row)
                self.assertEqual(row["des_short"], row["des"])

    @unittest.skipUnless(RUSTMAID, "set RUSTMAID_TEST_BIN to a RustMaid release binary")
    def test_rustmaid_source_list_and_update_through_cli(self):
        rows = read_catalog()
        initial = deepcopy(rows)
        music = next(row for row in initial if row["name"] == "music")
        music["version"] = 1.0
        duplicate = [dict(row, **{"des-short": row["des_short"]}) for row in rows]
        old_source = b"# prior local Music plugin\n"
        new_source = (ROOT / "music" / "main.py").read_bytes()
        mode = "initial"

        class Feed(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/custom/music/main.py":
                    contents = old_source if mode == "initial" else new_source
                else:
                    catalog = {
                        "/old/list.json": duplicate,
                        "/custom/list.json": {
                            "initial": initial, "duplicate": duplicate, "fixed": rows,
                        }[mode],
                        "/modify/list.json": [],
                        "/pyro/list.json": [],
                    }.get(self.path)
                    if catalog is None:
                        self.send_error(404)
                        return
                    contents = json.dumps({"list": catalog}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(contents)))
                self.end_headers()
                self.wfile.write(contents)

        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Feed) as http:
            worker = Thread(target=http.serve_forever, daemon=True)
            worker.start()
            self.addCleanup(worker.join)
            self.addCleanup(http.shutdown)
            base = f"http://127.0.0.1:{http.server_port}"
            root = Path(tmp)
            data = root / "data"
            data.mkdir()
            (data / "config.yml").write_text(
                f"git_source: '{base}/modify/'\n"
                f"plugin_sources: {{pyro: '{base}/pyro/', modify: '{base}/modify/'}}\n",
                encoding="utf-8",
            )
            sentinel = data / "test-state.txt"
            sentinel.write_text("keep", encoding="utf-8")

            def apt(*args, success=True):
                reply = subprocess.run(
                    [RUSTMAID, "--root", tmp, "apt", *args],
                    text=True, capture_output=True, timeout=15,
                )
                self.assertEqual(reply.returncode == 0, success, reply.stdout + reply.stderr)
                return reply

            self.assertIn(
                "empty or unsupported catalog index",
                apt("source", "add", f"{base}/old/", "modify", success=False).stderr,
            )
            apt("source", "add", f"{base}/custom/", "modify")
            listing = json.loads(apt("list").stdout)
            self.assertEqual(
                {row["name"] for row in rows},
                {row["name"] for row in listing if row["source"] == f"{base}/custom/"},
            )
            apt("install", "modify:music")
            saved = root / "plugins" / "music.py"
            self.assertEqual(saved.read_bytes(), old_source)

            mode = "duplicate"
            self.assertIn("original source unavailable", apt("update", "music", success=False).stderr)
            self.assertEqual(saved.read_bytes(), old_source)

            mode = "fixed"
            self.assertIn("Updated music", apt("update", "music").stdout)
            self.assertEqual(saved.read_bytes(), new_source)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
