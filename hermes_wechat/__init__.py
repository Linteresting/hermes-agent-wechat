"""Hermes platform registration. Discovery performs no network or filesystem writes."""

PLATFORM = "wechat_native"
DOCS_URL = "https://github.com/Linteresting/hermes-agent-wechat#readme"


def register(ctx):
    from .adapter import WeChatAdapter
    from .commands import (
        apply_yaml_config,
        check_requirements,
        config_connected,
        env_enablement,
        interactive_setup,
        is_connected,
        run_cli,
        setup_cli,
        validate_config,
    )
    from .config import ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN, ENV_URL

    ctx.register_platform(
        name=PLATFORM,
        label="Agent WeChat Native",
        dashboard_description=(
            "Allowlisted personal WeChat text and opt-in media bridge via "
            "local Agent WeChat Native."
        ),
        docs_url=DOCS_URL,
        emoji="💬",
        adapter_factory=WeChatAdapter,
        check_fn=check_requirements,
        validate_config=validate_config,
        is_connected=is_connected,
        config_connected_fn=config_connected,
        required_env=[ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN],
        install_hint=(
            "No extra packages needed (stdlib only; Pillow from Hermes for image/sticker media)"
        ),
        setup_fn=interactive_setup,
        env_enablement_fn=env_enablement,
        apply_yaml_config_fn=apply_yaml_config,
        allowed_users_env="WECHAT_NATIVE_ALLOWED_USERS",
        allow_update_command=False,
        max_message_length=4096,
    )
    ctx.register_cli_command(
        "wechat-native",
        help="Manage the Agent WeChat Native bridge (lookup, doctor, groups, status)",
        setup_fn=setup_cli,
        handler_fn=run_cli,
        description="Inspect and configure the local Agent WeChat Native platform bridge.",
    )
