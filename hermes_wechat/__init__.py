"""Hermes platform registration. Discovery performs no network or filesystem writes."""

PLATFORM = "wechat_native"


def register(ctx):
    from .adapter import WeChatAdapter

    ctx.register_platform(
        name=PLATFORM,
        label="Agent WeChat Native",
        adapter_factory=WeChatAdapter,
        check_fn=lambda: True,
        validate_config=lambda cfg: bool(cfg.extra.get("bridge_config")),
        allowed_users_env="WECHAT_NATIVE_ALLOWED_USERS",
        allow_update_command=False,
    )
