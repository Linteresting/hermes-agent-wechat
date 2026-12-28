"""Hermes SDK platform plugin declaration. Discovery performs no network or filesystem writes."""

from hermes_sdk import CliArgument, Plugin
from hermes_sdk.platform import Platform, PlatformDashboard, PlatformTraits

from .adapter import WeChatTransport
from .commands import (
    check_requirements,
    cmd_doctor,
    cmd_friends,
    cmd_groups,
    cmd_ledger,
    cmd_lookup,
    cmd_proactive,
    cmd_rebase,
    cmd_status,
    credential_key,
    interactive_setup,
    parse_target,
    seed_platform,
    standalone_send,
    validate_platform,
)
from .config import (
    ENV_ACCOUNT,
    ENV_ALLOWED_USERS,
    ENV_HOME_CHANNEL,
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
        standalone_send=standalone_send,
        parse_target=parse_target,
        setup=interactive_setup,
        home_channel_env=ENV_HOME_CHANNEL,
        required_env=(ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN),
        env_enable_credentials=(ENV_TOKEN,),
        allowed_users_env=ENV_ALLOWED_USERS,
        install_hint=(
            "Non-interactive only. No approvals or clarifications. Setup writes profile secrets. No extra packages needed."
        ),
        dashboard=PlatformDashboard(
            label="Agent WeChat Native",
            description=(
                "Non-interactive, allowlisted WeChat text and opt-in media via "
                "local Agent WeChat Native."
            ),
            docs_url=DOCS_URL,
            env_vars=(ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN),
        ),
        traits=PlatformTraits(
            max_message_length=4096,
            supports_message_editing=False,
            serial_receive_loop=False,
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
    "wechat-native friends",
    "Configure the allowlisted non-owner DM friends and per-friend quotas; dry-run by default",
    arguments=(
        CliArgument(
            "--friend",
            repeat=True,
            help="Exact direct thread ID of an authorized friend (repeatable)",
        ),
        CliArgument("--clear", flag=True, help="Remove all allowlisted friends (works offline)"),
        CliArgument("--allow-media", flag=True, help="Allow media receive/send for friends"),
        CliArgument("--no-media", flag=True, help="Restrict friends to text only (default)"),
        CliArgument("--max-per-hour", kind=int, help="Per-friend hourly turn limit (1-200)"),
        CliArgument("--max-per-day", kind=int, help="Per-friend daily turn limit (1-1000)"),
        CliArgument("--apply", flag=True, help="Write changes to plugin settings"),
    ),
)(cmd_friends)

plugin.cli_command(
    "wechat-native proactive",
    "Configure opt-in owner-only proactive delivery (cron/notifications); dry-run by default",
    arguments=(
        CliArgument("--enable", flag=True, help="Enable owner-only proactive delivery"),
        CliArgument("--disable", flag=True, help="Disable proactive delivery"),
        CliArgument("--max-per-hour", kind=int, help="Hourly rate limit (1-120)"),
        CliArgument("--max-per-day", kind=int, help="Daily rate limit (1-500)"),
        CliArgument("--apply", flag=True, help="Write changes to plugin settings"),
    ),
)(cmd_proactive)

plugin.cli_command(
    "wechat-native doctor",
    "Read-only verification of token, account, allowlist, and ledger",
)(cmd_doctor)

plugin.cli_command(
    "wechat-native status",
    "Print local bridge ledger status JSON",
)(cmd_status)

plugin.cli_command(
    "wechat-native ledger",
    "Inspect detailed privacy-safe ledger diagnostics (hashes and states only)",
)(cmd_ledger)

plugin.cli_command(
    "wechat-native rebase",
    "Safely advance an expired Native cursor without deleting idempotency records",
    arguments=(
        CliArgument("--apply", flag=True, help="Update stored cursor to current Native head"),
        CliArgument(
            "--ack-unknown",
            flag=True,
            help="Acknowledge unresolved sends before rebasing",
        ),
    ),
)(cmd_rebase)
