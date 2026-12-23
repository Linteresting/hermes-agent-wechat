import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from hermes_wechat.cli import FILES, edit_lock, main


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.config = self.home / "config.yaml"
        self.original = (
            b"# local comment\nmodel:\n  default: fixture\nplugins:\n  enabled: [other]\n"
        )
        self.config.write_bytes(self.original)
        self.dest = self.home / "plugins/wechat-native"
        self.state = self.home / "wechat-native"
        self.token = self.home / "auth"
        self.token.write_text("synthetic")
        self.token.chmod(0o600)
        self.init_args = [
            "init",
            "--account",
            "demo",
            "--owner",
            "owner",
            "--token-file",
            str(self.token),
        ]
        self.call(*self.init_args)

    def call(self, *args, expected=0):
        out = StringIO()
        with redirect_stderr(out), redirect_stdout(out):
            result = main(["--home", str(self.home), *args])
        self.assertNotIn("synthetic", out.getvalue())
        self.assertEqual(result, expected, out.getvalue())
        return out.getvalue()

    def test_init_refuses_overwrite(self):
        self.call(*self.init_args, expected=1)
        self.assertNotIn("synthetic", (self.state / "bridge.json").read_text())

    def test_preview_install_and_uninstall(self):
        self.call("install")
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.config.read_bytes(), self.original)
        self.call("install", "--apply")
        self.assertEqual({x.name for x in self.dest.iterdir()}, set(FILES))
        self.assertEqual(
            yaml.safe_load(self.config.read_bytes())["plugins"]["enabled"],
            ["other", "wechat-native"],
        )
        self.call("install", "--apply", expected=1)
        self.call("uninstall")
        self.assertTrue(self.dest.exists())
        self.call("uninstall", "--apply")
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertTrue((self.state / "bridge.json").is_file())

    def test_unrelated_config_edit_preserved(self):
        self.call("install", "--apply")
        with self.config.open("a") as stream:
            stream.write("other_setting: 5\n")
        self.call("uninstall", "--apply")
        self.assertEqual(yaml.safe_load(self.config.read_bytes())["other_setting"], 5)

    def test_modified_plugin_retained(self):
        self.call("install", "--apply")
        (self.dest / "user.py").write_text("custom")
        self.call("uninstall", "--apply", expected=1)
        self.assertTrue((self.dest / "user.py").exists())

    def test_lock_held(self):
        with edit_lock(self.state / "bridge.json"):
            self.call("install", "--apply", expected=1)
        self.assertFalse(self.dest.exists())

    def test_unsafe_token(self):
        self.token.chmod(0o644)
        self.call("install", "--apply", expected=1)
        self.assertFalse(self.dest.exists())

    def test_existing_adapter_conflict(self):
        self.config.write_text("platforms:\n  agent_wechat:\n    enabled: true\n")
        self.call("install", "--apply", expected=1)
        self.assertFalse(self.dest.exists())

    def test_duplicate_keys_refused(self):
        self.config.write_text("model: a\nmodel: b\n")
        self.call("install", "--apply", expected=1)
        self.assertFalse(self.dest.exists())

    def test_status_during_initialization(self):
        (self.state / "state.db").touch(mode=0o600)
        self.assertIn("initializing", self.call("status"))

    def test_status_before_connection(self):
        self.assertIn("not started", self.call("status"))
