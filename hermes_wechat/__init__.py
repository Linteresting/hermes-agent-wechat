"""Hermes SDK platform plugin declaration. Discovery performs no network or filesystem writes."""

from hermes_sdk import CliArgument, Plugin
from hermes_sdk.platform import Platform, PlatformDashboard, PlatformTraits

from .adapter import WeChatTransport
from .commands import (
    check_requirements,
    cmd_doctor,
    cmd_groups,
    cmd_lookup,
    cmd_status,
    credential_key,
    interactive_setup,
    seed_platform,
    validate_platform,
)
from .config import (
    ENV_ACCOUNT,
    ENV_ALLOWED_USERS,
    ENV_OWNER,
    ENV_TOKEN,
    ENV_URL,
)

PLATFORM = "wechat_native"
DOCS_URL = "https://github.com/Linteresting/hermes-agent-wechat#readme"

plugin = Plugin()

plugin.platform(
    Platform(
        name=PLATFORM,
        label="Agent WeChat Native",
        available=check_requirements,
        create=WeChatTransport,
        configured=validate_platform,
        config_connected=validate_platform,
        seed=seed_platform,
        credential=credential_key,
        setup=interactive_setup,
        required_env=(ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN),
        env_enable_credentials=(ENV_TOKEN,),
        allowed_users_env=ENV_ALLOWED_USERS,
        install_hint=(
            "No extra packages needed (stdlib only; Pillow from Hermes for image/sticker media)"
        ),
        dashboard=PlatformDashboard(
            label="Agent WeChat Native",
            description=(
                "Allowlisted personal WeChat text and opt-in media bridge via "
                "local Agent WeChat Native."
            ),
            docs_url=DOCS_URL,
            env_vars=(ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN),
        ),
        traits=PlatformTraits(
            max_message_length=4096,
            supports_message_editing=False,
            serial_receive_loop=True,
            emoji="💬",
        ),
    )
)

plugin.cli_command(
    "wechat-native lookup",
    "Read names and IDs from local Native; never sends",
    arguments=(
        CliArgument("--account", help="Override configured WECHAT_NATIVE_ACCOUNT"),
        CliArgument("--url", help="Override configured WECHAT_NATIVE_URL"),
        CliArgument("--search", help="Display name search term"),
        CliArgument(
            "--kind",
            choices=("direct", "group"),
            help="Search direct contacts or groups (default: direct)",
        ),
        CliArgument("--room", help="Find members of this exact @chatroom group"),
    ),
)(cmd_lookup)

plugin.cli_command(
    "wechat-native groups",
    "Replace the full group allowlist; dry-run by default",
    arguments=(
        CliArgument(
            "--group",
            repeat=True,
            help="ROOM@chatroom=MEMBER[,MEMBER] (repeatable)",
        ),
        CliArgument("--clear", flag=True, help="Disable all groups (works offline)"),
        CliArgument("--apply", flag=True, help="Write changes to plugin settings"),
    ),
)(cmd_groups)

plugin.cli_command(
    "wechat-native doctor",
    "Read-only verification of token, account, allowlist, and ledger",
)(cmd_doctor)

plugin.cli_command(
    "wechat-native status",
    "Print local bridge ledger status JSON",
)(cmd_status)
