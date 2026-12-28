"""Minimal in-memory ``hermes_sdk`` shim for standalone unit tests without Hermes installed.

When real ``hermes_sdk`` is installed (e.g. inside Hermes >=1.1.0), ``install()`` is a no-op
and tests exercise the real SDK classes directly.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any


def install() -> None:
    """Install a minimal ``hermes_sdk`` stub only when real ``hermes_sdk`` is absent."""
    if "hermes_sdk" in sys.modules or importlib.util.find_spec("hermes_sdk") is not None:
        return

    sdk = types.ModuleType("hermes_sdk")
    platform_mod = types.ModuleType("hermes_sdk.platform")

    @dataclass(frozen=True)
    class CliArgument:
        name: str
        help: str = ""
        flag: bool = False
        kind: type = str
        choices: tuple[Any, ...] = ()
        default: Any = None
        optional: bool = False
        repeat: bool = False
        negatable: bool = False
        aliases: tuple[str, ...] = ()
        hidden: bool = False

    @dataclass(frozen=True)
    class CliResult:
        text: str = ""
        status: int = 0

    @dataclass(frozen=True)
    class CliUI:
        _ask: Callable[..., str | None] = lambda prompt, default="", secret=False: default
        _confirm: Callable[..., bool] = lambda prompt, default=False: default
        interactive: bool = False

        def ask(self, prompt: str, *, default: str = "", secret: bool = False) -> str | None:
            return self._ask(prompt, default, secret)

        def confirm(self, prompt: str, *, default: bool = False) -> bool:
            return self._confirm(prompt, default)

    @dataclass(frozen=True)
    class CliContext:
        plugin_id: str
        services: Any
        ui: CliUI | None = None
        _echo: Callable[[str], None] = field(default=lambda text: None)

        def echo(self, text: str, *, style: str | None = None) -> None:
            del style
            self._echo(text)

    class Services:
        """Marker type for annotations in standalone tests."""

    @dataclass(frozen=True)
    class PlatformSettings:
        enabled: bool = False
        token: str | None = None
        api_key: str | None = None
        home_channel: Any = None
        reply_to_mode: str = "first"
        typing_indicator: bool = True
        typing_status_text: str | None = None
        extra: Mapping[str, object] = field(default_factory=lambda: MappingProxyType({}))

    @dataclass(frozen=True)
    class PlatformDashboard:
        label: str = ""
        description: str = ""
        docs_url: str = ""
        env_vars: tuple[str, ...] = ()

    @dataclass(frozen=True)
    class PlatformTraits:
        max_message_length: int = 0
        splits_long_messages: bool = False
        supports_message_editing: bool = True
        display_tier: str = ""
        platform_hint: str = ""
        emoji: str = ""
        command_prefix: str = "/"
        pii_safe: bool = False
        thread_reply_anchor: bool = False
        opus_voice: bool = False
        listen_port: tuple[str, int] | None = None
        supports_code_blocks: bool = False
        serial_receive_loop: bool = False
        serves_profile_prefix: bool = False

    @dataclass(frozen=True)
    class Platform:
        name: str
        label: str
        available: Any
        create: Any
        cards: bool = False
        access_policy: bool = False
        access_policy_case_insensitive: bool = False
        access_policy_wildcard: bool = False
        streaming_voice: bool = False
        configured: Any = None
        seed: Any = None
        home_channel_env: str = ""
        allowed_users_env: str = ""
        allow_all_env: str = ""
        allow_bots_env: str = ""
        group_allowed_chats_env: str = ""
        dm_policy_env: str = ""
        group_policy_env: str = ""
        allowlist_suppresses_pairing: bool = False
        credential: Any = None
        standalone_send: Any = None
        send_policy: Any = None
        parse_target: Any = None
        target_ref_syntax: Any = None
        config_connected: Any = None
        binds_port: Any = None
        required_env: tuple[str, ...] = ()
        env_enable_credentials: tuple[str, ...] = ()
        env_value_rules: Mapping[str, Any] = field(default_factory=dict)
        shared_env_prefixes: tuple[str, ...] = ()
        install_hint: str = ""
        dashboard: PlatformDashboard | None = None
        setup: Any = None
        traits: PlatformTraits = field(default_factory=PlatformTraits)

    @dataclass(frozen=True)
    class Attachment:
        path: str
        mime_type: str
        text_inlined: bool | None = None

    @dataclass(frozen=True)
    class Inbound:
        chat_id: str
        user_id: str
        text: str
        message_id: str | None = None
        thread_id: str | None = None
        chat_type: str = "dm"
        chat_name: str | None = None
        user_name: str | None = None
        is_bot: bool = False
        reply_to: str | None = None
        media: tuple[Attachment, ...] = ()
        kind: str = "text"
        user_id_alt: str | None = None
        allow_gateway_control: bool | None = None
        reply_expected: bool | None = None
        channel_prompt: str | None = None
        reply_to_text: str | None = None
        reply_to_author_id: str | None = None
        is_own_message: bool = False
        acl_chat_id: str | None = None

    @dataclass(frozen=True)
    class Outbound:
        chat_id: str
        text: str
        reply_to: str | None = None
        thread_id: str | None = None
        payload: Any = None
        metadata: Mapping[str, object] | None = None
        origin: str | None = None
        interim: bool = False
        plain_text: bool = False
        origin_session_id: str | None = None

    @dataclass(frozen=True)
    class Receipt:
        success: bool
        message_id: str | None = None
        error: str | None = None
        retry_after: float | None = None
        delivered_ids: tuple[str, ...] = ()
        final: bool = True
        uncertain: bool = False
        never_sent: bool = False
        link_fallback: bool = False
        delivered_text: str | None = None
        permanent: bool = False
        resume_token: str | None = None

    @dataclass(frozen=True)
    class ChatInfo:
        name: str
        kind: str

    @dataclass(frozen=True)
    class CliCommand:
        name: str
        callback: Any
        description: str
        arguments: tuple[CliArgument, ...]
        aliases: tuple[str, ...] = ()

    class Plugin:
        def __init__(self) -> None:
            self._platforms: dict[str, Platform] = {}
            self._extensions: list[CliCommand] = []

        @property
        def platforms(self) -> tuple[Platform, ...]:
            return tuple(self._platforms.values())

        @property
        def extensions(self) -> tuple[CliCommand, ...]:
            return tuple(self._extensions)

        def platform(self, declaration: Platform) -> None:
            self._platforms[declaration.name] = declaration

        def cli_command(
            self,
            name: str,
            description: str = "",
            *,
            arguments: tuple[CliArgument, ...] = (),
            aliases: tuple[str, ...] = (),
        ):
            def declare(fn):
                self._extensions.append(
                    CliCommand(name, fn, description, tuple(arguments), tuple(aliases))
                )
                return fn

            return declare

    sdk.CliArgument = CliArgument
    sdk.CliContext = CliContext
    sdk.CliResult = CliResult
    sdk.CliUI = CliUI
    sdk.Plugin = Plugin
    sdk.Services = Services
    sdk.platform = platform_mod

    @dataclass(frozen=True)
    class ApprovalCard:
        session_key: str
        request_id: str | None
        actions: tuple

    @dataclass(frozen=True)
    class ClarifyCard:
        session_key: str
        clarify_id: str
        choices: tuple
        multi_select: bool

    platform_mod.ApprovalCard = ApprovalCard
    platform_mod.ClarifyCard = ClarifyCard
    platform_mod.Attachment = Attachment
    platform_mod.ChatInfo = ChatInfo
    platform_mod.Dispatch = Any
    platform_mod.Inbound = Inbound
    platform_mod.Outbound = Outbound
    platform_mod.Platform = Platform
    platform_mod.PlatformDashboard = PlatformDashboard
    platform_mod.PlatformSettings = PlatformSettings
    platform_mod.PlatformTraits = PlatformTraits
    platform_mod.Receipt = Receipt
    platform_mod.ReportFailure = Any
    platform_mod.ReportStatus = Any

    sys.modules["hermes_sdk"] = sdk
    sys.modules["hermes_sdk.platform"] = platform_mod


class FakeSecrets:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self._values = dict(values or {})

    def get(self, name: str) -> str | None:
        return self._values.get(name)

    def set(self, name: str, value: str) -> None:
        self._values[name] = value

    def delete(self, name: str) -> None:
        self._values.pop(name, None)


class FakeSettings:
    def __init__(
        self,
        values: dict[str, Any] | None = None,
        *,
        platforms: dict[str, Any] | None = None,
    ) -> None:
        self._values = dict(values or {})
        self._platforms = dict(platforms or {})

    def get(self, key: str, default: Any = None) -> Any:
        return self._values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._values[key] = value

    def platform(self, name: str) -> Any:
        if name in self._platforms:
            return self._platforms[name]
        from hermes_sdk.platform import PlatformSettings

        return PlatformSettings()


class FakeServices:
    def __init__(
        self,
        *,
        data_dir: Path,
        secrets: dict[str, str] | None = None,
        settings: dict[str, Any] | None = None,
        platforms: dict[str, Any] | None = None,
        media: Any = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.secrets = FakeSecrets(secrets)
        self.settings = FakeSettings(settings, platforms=platforms)
        self.media = media
        self.cli_prefix = "hermes"
