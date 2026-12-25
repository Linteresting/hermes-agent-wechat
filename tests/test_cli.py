"""Offline checks for native Hermes registration, config hooks, and CLI subcommands."""

import argparse
import json
import os
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from hermes_wechat.commands import (
    apply_yaml_config,
    check_requirements,
    config_connected,
    edit_lock,
    env_enablement,
    is_connected,
    run_cli,
    setup_cli,
    validate_config,
)
from hermes_wechat.config import (
    ENV_ACCOUNT,
    ENV_OWNER,
    ENV_TOKEN,
    ENV_URL,
    BridgeError,
    parse_groups,
)


class NativeCommandsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name) / "profile"
        self.home.mkdir(mode=0o700)
        self.state = self.home / "plugin-data" / "wechat-native"
        self.state.mkdir(mode=0o700, parents=True)
        self.config = self.home / "config.yaml"
        self.config.write_text(
            yaml.safe_dump(
                {
                    "model": {"default": "fixture"},
                    "platforms": {
                        "wechat_native": {
                            "enabled": True,
                            "extra": {
                                "url": "http://127.0.0.1:6174",
                                "account": "demo",
                                "owner": "owner",
                                "groups": {"one@chatroom": ["bob"]},
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        fake_yaml = types.ModuleType("hermes_yaml")
        fake_yaml.safe_load = yaml.safe_load
        fake_yaml.safe_dump = yaml.safe_dump
        self._modules = patch.dict(sys.modules, {"hermes_yaml": fake_yaml})
        self._modules.start()
        self.addCleanup(self._modules.stop)
        self._env = patch.dict(
            os.environ,
            {
                ENV_URL: "http://127.0.0.1:6174",
                ENV_ACCOUNT: "demo",
                ENV_OWNER: "owner",
                ENV_TOKEN: "synthetic",
            },
            clear=False,
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def call(self, *argv, expected=0):
        parser = argparse.ArgumentParser(prog="hermes wechat-native")
        setup_cli(parser)
        args = parser.parse_args(list(argv))
        out = StringIO()
        with redirect_stderr(out), redirect_stdout(out):
            result = run_cli(args, home=self.home, state_dir=self.state)
        self.assertNotIn("synthetic", out.getvalue())
        self.assertEqual(result, expected, out.getvalue())
        return out.getvalue()

    def test_status_before_and_during_init(self):
        self.assertEqual(json.loads(self.call("status")), {"status": "not started"})
        (self.state / "state.db").touch(mode=0o600)
        self.assertEqual(json.loads(self.call("status")), {"status": "initializing"})

    def test_clear_groups_offline_is_explicit_and_locked(self):
        before = self.config.read_text(encoding="utf-8")
        with patch.dict(os.environ, {ENV_TOKEN: ""}):
            self.call("groups", "--clear")
            self.assertEqual(self.config.read_text(encoding="utf-8"), before)
            with edit_lock(self.state):
                self.call("groups", "--clear", "--apply", expected=1)
            self.assertEqual(self.config.read_text(encoding="utf-8"), before)
            self.call("groups", "--clear", "--apply")
        updated = yaml.safe_load(self.config.read_text(encoding="utf-8"))
        self.assertEqual(updated["platforms"]["wechat_native"]["extra"]["groups"], {})
        self.assertEqual(updated["platform_toolsets"]["wechat_native"], ["no_mcp"])
        self.assertFalse(updated["platforms"]["wechat_native"]["typing_indicator"])
        self.assertFalse(updated["platforms"]["wechat_native"]["gateway_restart_notification"])
        self.assertEqual(updated["model"]["default"], "fixture")

    def test_ambiguous_group_options_never_persist(self):
        before = self.config.read_text(encoding="utf-8")
        for bad in ["one@chatroom=*", "one=bob", "one@chatroom=bob,bob"]:
            self.call("groups", "--group", bad, "--apply", expected=1)
        self.assertEqual(self.config.read_text(encoding="utf-8"), before)

    def test_validation_hooks_and_secret_scope(self):
        self.assertTrue(check_requirements())
        cfg = SimpleNamespace(
            extra={"url": "http://127.0.0.1:6174", "account": "demo", "owner": "owner"}
        )
        self.assertTrue(validate_config(cfg))
        self.assertTrue(is_connected(cfg))
        self.assertTrue(config_connected(cfg))
        with patch.dict(os.environ, {ENV_TOKEN: ""}):
            self.assertFalse(validate_config(cfg))
            self.assertFalse(is_connected(cfg))
        with patch.dict(os.environ, {ENV_URL: "https://example.invalid"}):
            self.assertFalse(validate_config(cfg))

    def test_env_enablement_and_yaml_bridge(self):
        shared = types.ModuleType("gateway.platforms._shared")
        shared.get_scoped_secret = lambda name, default=None: os.getenv(name, default)
        shared.seed_extra_from_env = lambda spec: {
            key: (conv(os.getenv(env)) if conv else os.getenv(env))
            for env, key, conv in spec
            if os.getenv(env)
        }
        shared.apply_yaml_bridge = lambda cfg, spec: {
            key: cfg[key] for key, _env, _kind in spec if key in cfg
        }
        gw_pkg = types.ModuleType("gateway")
        plat_pkg = types.ModuleType("gateway.platforms")
        with patch.dict(
            sys.modules,
            {
                "gateway": gw_pkg,
                "gateway.platforms": plat_pkg,
                "gateway.platforms._shared": shared,
            },
        ):
            seeded = env_enablement()
            self.assertEqual(
                seeded,
                {"url": "http://127.0.0.1:6174", "account": "demo", "owner": "owner"},
            )
            self.assertNotIn("token", seeded)
            bridged = apply_yaml_config(
                {},
                {
                    "url": "http://127.0.0.1:6174",
                    "account": "demo",
                    "owner": "owner",
                    "groups": {"one@chatroom": ["bob"]},
                    "media": {"receive": ["image"]},
                },
            )
            self.assertEqual(bridged["groups"], {"one@chatroom": ["bob"]})
            self.assertEqual(bridged["media"], {"receive": ["image"]})


class GroupOptions(unittest.TestCase):
    def test_group_flags(self):
        self.assertEqual(parse_groups([]), {})
        self.assertEqual(
            parse_groups(["one@chatroom=a,b", "two@chatroom=c"]),
            {"one@chatroom": ["a", "b"], "two@chatroom": ["c"]},
        )

    def test_invalid_flags(self):
        for args in [["group"], ["group="], ["=a"], ["one=x", "one=y"]]:
            with self.assertRaises(BridgeError):
                parse_groups(args)


class ManifestAndCatalogTests(unittest.TestCase):
    def test_manifest_and_catalog_metadata_aligned(self):
        root = Path(__file__).resolve().parents[1]
        manifest = yaml.safe_load((root / "hermes_wechat" / "plugin.yaml").read_text("utf-8"))
        catalog = yaml.safe_load((root / "catalog" / "wechat-native.yaml").read_text("utf-8"))
        req_env = [item["name"] for item in manifest["requires_env"]]
        opt_env = [item["name"] for item in manifest["optional_env"]]
        self.assertEqual(
            req_env,
            [ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN],
        )
        self.assertEqual(
            opt_env,
            [
                "WECHAT_NATIVE_POLL_SECONDS",
                "WECHAT_NATIVE_MAX_AGE_SECONDS",
                "HERMES_WECHAT_OUTBOX",
                "WECHAT_NATIVE_ALLOWED_USERS",
            ],
        )
        self.assertEqual(catalog["name"], manifest["name"])
        self.assertEqual(catalog["version"], manifest["version"])
        self.assertEqual(catalog["requires_hermes"], manifest["requires_hermes"])
        self.assertEqual(catalog["platforms"], manifest["platforms"])
        self.assertEqual(catalog["capabilities"]["requires_env"], req_env)
        self.assertIn("HERMES_WECHAT_OUTBOX", catalog["description"])
        self.assertIn("WECHAT_NATIVE_ALLOWED_USERS", catalog["description"])
        known_issues = catalog.get("known_issues")
        self.assertIsInstance(known_issues, list)
        self.assertTrue(
            known_issues and all(isinstance(x, str) and x.strip() for x in known_issues)
        )
