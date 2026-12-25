"""Offline checks for hermes_sdk registration, callbacks, transport invariants, and CLI."""

import ast
import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from unittest.mock import AsyncMock

import sdk_shim

try:
    import yaml as _yaml
except ImportError:  # Hermes runtime ships hermes_yaml instead of PyYAML
    import hermes_yaml as _yaml

sdk_shim.install()

from hermes_sdk import CliContext  # noqa: E402
from hermes_sdk.platform import Outbound, PlatformSettings  # noqa: E402

import hermes_wechat  # noqa: E402
from hermes_wechat.adapter import WeChatTransport, _Pending  # noqa: E402
from hermes_wechat.commands import (  # noqa: E402
    check_requirements,
    cmd_groups,
    cmd_status,
    credential_key,
    edit_lock,
    seed_platform,
    validate_platform,
)
from hermes_wechat.config import (  # noqa: E402
    ENV_ACCOUNT,
    ENV_OWNER,
    ENV_TOKEN,
    ENV_URL,
    BridgeError,
    Settings,
    parse_groups,
)
from hermes_wechat.engine import Turn  # noqa: E402


class SdkCommandsTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "plugin-data" / "wechat-native"
        self.state.mkdir(mode=0o700, parents=True)
        self.platform_settings = PlatformSettings(
            enabled=True,
            extra=MappingProxyType(
                {
                    "url": "http://127.0.0.1:6174",
                    "account": "demo",
                    "owner": "owner",
                    "groups": MappingProxyType({"one@chatroom": ("bob",)}),
                }
            ),
        )
        self.services = sdk_shim.FakeServices(
            data_dir=self.state,
            secrets={
                ENV_URL: "http://127.0.0.1:6174",
                ENV_ACCOUNT: "demo",
                ENV_OWNER: "owner",
                ENV_TOKEN: "synthetic",
            },
            settings={"groups": {"one@chatroom": ["bob"]}},
            platforms={"wechat_native": self.platform_settings},
        )
        self.ctx = CliContext(plugin_id="wechat-native", services=self.services)

    def test_plugin_declarations(self):
        self.assertEqual(len(hermes_wechat.plugin.platforms), 1)
        platform = hermes_wechat.plugin.platforms[0]
        self.assertEqual(platform.name, "wechat_native")
        self.assertTrue(platform.traits.serial_receive_loop)
        self.assertFalse(platform.traits.supports_message_editing)
        self.assertEqual(platform.traits.max_message_length, 4096)
        self.assertEqual(
            [cmd.name for cmd in hermes_wechat.plugin.extensions],
            [
                "wechat-native lookup",
                "wechat-native groups",
                "wechat-native doctor",
                "wechat-native status",
            ],
        )

    def test_status_before_and_during_init(self):
        res = cmd_status(self.ctx, {})
        self.assertEqual(res.status, 0)
        self.assertEqual(json.loads(res.text), {"status": "not started"})
        (self.state / "state.db").touch(mode=0o600)
        res = cmd_status(self.ctx, {})
        self.assertEqual(res.status, 0)
        self.assertEqual(json.loads(res.text), {"status": "initializing"})

    def test_clear_groups_offline_is_explicit_and_locked(self):
        self.services.secrets.delete(ENV_TOKEN)
        dry = cmd_groups(self.ctx, {"clear": True, "apply": False})
        self.assertEqual(dry.status, 0)
        self.assertEqual(self.services.settings.get("groups"), {"one@chatroom": ["bob"]})
        with edit_lock(self.state):
            locked = cmd_groups(self.ctx, {"clear": True, "apply": True})
            self.assertEqual(locked.status, 1)
        self.assertEqual(self.services.settings.get("groups"), {"one@chatroom": ["bob"]})
        applied = cmd_groups(self.ctx, {"clear": True, "apply": True})
        self.assertEqual(applied.status, 0)
        self.assertEqual(self.services.settings.get("groups"), {})

    def test_ambiguous_group_options_never_persist(self):
        for bad in ["one@chatroom=*", "one=bob", "one@chatroom=bob,bob"]:
            res = cmd_groups(self.ctx, {"group": (bad,), "clear": False, "apply": True})
            self.assertEqual(res.status, 1)
            self.assertNotIn("synthetic", res.text)
        self.assertEqual(self.services.settings.get("groups"), {"one@chatroom": ["bob"]})

    def test_validation_seed_and_credential_hooks(self):
        self.assertTrue(check_requirements())
        self.assertTrue(validate_platform(self.services, self.platform_settings))
        self.assertEqual(
            credential_key(self.services, self.platform_settings),
            "http://127.0.0.1:6174|demo",
        )
        seeded = seed_platform(self.services)
        self.assertEqual(
            seeded,
            {
                "url": "http://127.0.0.1:6174",
                "account": "demo",
                "owner": "owner",
                "allow_from": ["owner"],
                "group_allow_from": ["bob"],
            },
        )
        self.assertNotIn("token", seeded)
        self.services.secrets.set(ENV_TOKEN, "")
        self.assertFalse(validate_platform(self.services, self.platform_settings))
        self.assertEqual(seed_platform(self.services), {})
        self.services.secrets.set(ENV_TOKEN, "synthetic")
        self.services.secrets.set(ENV_URL, "https://example.invalid")
        self.assertFalse(validate_platform(self.services, self.platform_settings))

    def test_from_sdk_thaws_frozen_platform_extra(self):
        self.services.settings._values.clear()
        cfg = Settings.from_sdk(self.services, self.platform_settings)
        self.assertEqual(cfg.groups, {"one@chatroom": ["bob"]})
        self.assertEqual(cfg.token(), "synthetic")


class TransportSecurityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "plugin-data" / "wechat-native"
        self.state.mkdir(mode=0o700, parents=True)
        self.services = sdk_shim.FakeServices(
            data_dir=self.state,
            secrets={
                ENV_URL: "http://127.0.0.1:6174",
                ENV_ACCOUNT: "demo",
                ENV_OWNER: "owner",
                ENV_TOKEN: "synthetic",
            },
        )
        self.transport = WeChatTransport(self.services, PlatformSettings(enabled=True))
        self.transport.engine = type("FakeEngine", (), {"reply": AsyncMock(return_value=True)})()

    async def test_refuses_proactive_interim_payload_and_duplicate_sends(self):
        turn = Turn("k1", "m1", "owner", "owner", "dm", "hi", 1.0)
        # No active turn -> refused permanently
        r = await self.transport.send(Outbound(chat_id="chat-hash", text="proactive"))
        self.assertFalse(r.success)
        self.assertTrue(r.permanent)

        self.transport.pending = _Pending(turn=turn, chat="chat-hash")
        # Interim refused
        r = await self.transport.send(Outbound(chat_id="chat-hash", text="thinking", interim=True))
        self.assertFalse(r.success)
        self.assertTrue(r.permanent)
        # Payload (e.g. auto-TTS) refused
        r = await self.transport.send(Outbound(chat_id="chat-hash", text="audio", payload=object()))
        self.assertFalse(r.success)
        self.assertTrue(r.permanent)
        # Wrong chat refused
        r = await self.transport.send(Outbound(chat_id="other-chat", text="hello"))
        self.assertFalse(r.success)
        self.assertTrue(r.permanent)
        # Active final reply accepted once
        r = await self.transport.send(Outbound(chat_id="chat-hash", text="hello"))
        self.assertTrue(r.success)
        self.assertEqual(r.message_id, "k1")
        # Second send on same turn refused permanently
        r = await self.transport.send(Outbound(chat_id="chat-hash", text="duplicate"))
        self.assertFalse(r.success)
        self.assertTrue(r.permanent)
        self.transport.engine.reply.assert_awaited_once_with(turn, "hello")

    async def test_failed_native_reply_returns_permanent_uncertain(self):
        turn = Turn("k2", "m2", "owner", "owner", "dm", "hi", 1.0)
        self.transport.engine.reply = AsyncMock(return_value=False)
        self.transport.pending = _Pending(turn=turn, chat="chat-hash")
        r = await self.transport.send(Outbound(chat_id="chat-hash", text="hello"))
        self.assertFalse(r.success)
        self.assertTrue(r.permanent)
        self.assertTrue(r.uncertain)

    async def test_processing_callbacks_unblock_wait(self):
        turn = Turn("k3", "m3", "owner", "owner", "dm", "hi", 1.0)
        pending = _Pending(turn=turn, chat="chat-hash")
        self.transport.pending = pending

        async def finish():
            await self.transport.processing_started("chat-hash", "k3")
            await self.transport.processing_finished("chat-hash", "k3", "success")

        await asyncio.gather(self.transport._wait_turn(pending), finish())
        self.assertTrue(pending.started.is_set())
        self.assertTrue(pending.done.is_set())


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
        manifest = _yaml.safe_load((root / "hermes_wechat" / "plugin.yaml").read_text("utf-8"))
        catalog = _yaml.safe_load((root / "catalog" / "wechat-native.yaml").read_text("utf-8"))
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
        self.assertEqual(catalog["requires_hermes"], ">=1.1.0")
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

    def test_sdk_only_hermes_imports(self):
        root = Path(__file__).resolve().parents[1] / "hermes_wechat"
        forbidden_roots = {
            "agent",
            "approval",
            "cron",
            "gateway",
            "hermes_cli",
            "hermes_constants",
            "hermes_plugins",
            "hermes_scope",
            "hermes_yaml",
            "plugins",
            "providers",
            "speech",
            "tools",
            "tui_gateway",
            "utils",
        }
        for path in sorted(root.glob("*.py")):
            tree = ast.parse(path.read_text("utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.partition(".")[0]
                        self.assertNotIn(top, forbidden_roots, f"{path.name}: {alias.name}")
                elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                    top = node.module.partition(".")[0]
                    self.assertNotIn(top, forbidden_roots, f"{path.name}: {node.module}")
