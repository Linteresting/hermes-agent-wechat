"""Offline checks for the Compose-only entrypoint and its build context."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sdk_shim
import yaml

sdk_shim.install()

from hermes_wechat.config import BridgeError  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("container_start", ROOT / "deploy/start.py")
container = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(container)


class ComposeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.private = self.root / "local"
        self.private.mkdir(mode=0o700)
        self.home = self.root / "home"
        self.profile = self.home / "profile"
        self.state = self.profile / "plugin-data" / "wechat-native"
        self.run = self.root / "runtime"
        patches = patch.multiple(
            container,
            HOME=self.home,
            STATE=self.state,
            PROFILE=self.profile,
            SECRETS=self.private,
            RUN=self.run,
            LEDGER=self.state / "state.db",
        )
        patches.start()
        self.addCleanup(patches.stop)
        self.raw = json.loads((ROOT / "deploy/bridge.example.json").read_text())
        self.raw["owner"] = "demo_contact"
        self.raw["model"]["name"] = "test-chat"
        self.save()
        container.write(self.private / "native.token", "synthetic-only")

    def save(self):
        container.write(self.private / "bridge.json", json.dumps(self.raw))

    def prepare(self, lookup=False):
        temp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temp.cleanup)
        return container.prepare(Path(temp.name), lookup)

    def test_configure_twice_preserves_state_and_keeps_secret_out_of_disk(self):
        cfg, model = self.prepare()
        container.configure(cfg, model)
        sentinel = self.state / "state.db"
        sentinel.write_bytes(b"test ledger")
        container.configure(cfg, model)
        self.assertEqual(sentinel.read_bytes(), b"test ledger")
        self.assertFalse((self.run / "native.token").exists())
        self.assertNotIn("synthetic-only", (self.profile / "config.yaml").read_text())
        self.assertTrue((self.profile / "plugins/wechat-native/plugin.yaml").exists())
        rendered = json.loads((self.profile / "config.yaml").read_text())
        extra = rendered["platforms"]["wechat_native"]["extra"]
        self.assertEqual(extra["owner"], "demo_contact")
        self.assertNotIn("token", extra)
        self.assertNotIn("token_file", extra)
        self.assertNotIn("bridge_config", extra)

    def test_existing_profile_is_refused(self):
        self.profile.mkdir(mode=0o700, parents=True)
        (self.profile / "config.yaml").write_text("personal")
        with self.assertRaises(BridgeError):
            container.configure(*self.prepare())
        self.assertEqual((self.profile / "config.yaml").read_text(), "personal")

    def test_unsafe_model_endpoint_refused(self):
        for url in (
            "http://example.invalid",
            "https://example.invalid/a?k=v",
            "https://user@example.invalid",
            "file:///tmp",
        ):
            self.raw["model"]["base_url"] = url
            self.save()
            with self.assertRaises(BridgeError):
                self.prepare()

    def test_scoped_json_and_plain_token(self):
        self.assertEqual(container.read_token('{"grant":{},"token":"synthetic"}'), "synthetic")
        self.assertEqual(container.read_token("synthetic"), "synthetic")
        for raw in ("", "{}", '{"token":"a","token":"b"}'):
            with self.assertRaises(BridgeError):
                container.read_token(raw)

    def test_placeholder_is_lookup_only(self):
        self.raw["owner"] = "REPLACE_OWNER"
        self.raw["model"]["name"] = "REPLACE_MODEL"
        self.save()
        with self.assertRaises(BridgeError):
            self.prepare()
        self.assertEqual(self.prepare(True)[0].groups, {})

    def test_no_mount_of_host_hermes_or_docker_socket(self):
        for file in ("compose.yaml", "compose.native.yaml"):
            spec = yaml.safe_load((ROOT / file).read_text())
            for service in spec["services"].values():
                self.assertNotIn("ports", service)
                for volume in service.get("volumes", []):
                    self.assertIn(volume.split(":")[0], spec["volumes"])

    def test_build_allowlist_is_exact(self):
        paths = {
            line[1:]
            for line in (ROOT / ".dockerignore").read_text().splitlines()
            if line.startswith("!")
        }
        expected = {"deploy/start.py", "LICENSE"}
        expected.update(
            "hermes_wechat/" + name
            for name in [
                "__init__.py",
                "adapter.py",
                "commands.py",
                "config.py",
                "engine.py",
                "ledger.py",
                "media.py",
                "native.py",
                "plugin.yaml",
            ]
        )
        self.assertEqual(paths, expected)
        self.assertEqual((ROOT / ".dockerignore").read_text().splitlines()[0], "**")

    def test_setup_refuses_overwrite(self):
        proj = self.root / "repo"
        (proj / "deploy").mkdir(parents=True)
        for name in ["init.sh", "bridge.example.json"]:
            (proj / "deploy" / name).write_bytes((ROOT / "deploy" / name).read_bytes())
        # No ownership changes on the developer host during a root-run test.
        if os.getuid() == 0:
            (proj / "local").mkdir()
        else:
            subprocess.run(["sh", "deploy/init.sh"], cwd=proj, check=True, capture_output=True)
        marker = proj / "local/model.key"
        marker.write_text("unchanged")
        rc = subprocess.run(["sh", "deploy/init.sh"], cwd=proj, capture_output=True)
        self.assertNotEqual(rc.returncode, 0)
        self.assertEqual(marker.read_text(), "unchanged")
