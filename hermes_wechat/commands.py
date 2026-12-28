"""Hermes SDK platform callbacks and ``hermes wechat-native`` CLI subcommands."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path

from hermes_sdk import CliContext, CliResult, Services
from hermes_sdk.platform import Outbound, PlatformSettings, Receipt

from .config import (
    DEFAULT_URL,
    ENV_ACCOUNT,
    ENV_MAX_AGE_SECONDS,
    ENV_OWNER,
    ENV_POLL_SECONDS,
    ENV_TOKEN,
    ENV_URL,
    BridgeError,
    FriendPolicyOptions,
    ProactiveOptions,
    Settings,
    check,
    endpoint,
    ensure_private_dir,
    identifier,
    parse_groups,
    parse_token,
    private_dir,
    scoped_value,
    unique,
)
from .engine import is_owner_target, send_proactive_owner
from .ledger import inspect_ledger, rebase_cursor, summary
from .media import check_library
from .native import Native


def check_requirements() -> bool:
    """Passive dependency probe: stdlib-only runtime."""
    return True


def parse_target(ref: str) -> tuple[str, str | None] | None:
    """Only accept the explicit ``owner`` alias for proactive/cron target routing."""
    if type(ref) is not str:
        return None
    normalized = ref.strip().lower()
    if normalized == "owner":
        return ("owner", None)
    return None


def seed_platform(services: Services) -> dict[str, object]:
    """Seed PlatformConfig.extra from profile-scoped secrets and plugin settings."""
    try:
        account = scoped_value(services, ENV_ACCOUNT).strip()
        owner = scoped_value(services, ENV_OWNER).strip()
        parse_token(scoped_value(services, ENV_TOKEN))
        url = scoped_value(services, ENV_URL).strip() or DEFAULT_URL
    except BridgeError:
        return {}
    if not (account and owner):
        return {}
    friends = services.settings.get("friends")
    allow_from = [owner]
    if isinstance(friends, (list, tuple)):
        for friend in friends:
            if isinstance(friend, str) and friend not in allow_from:
                allow_from.append(friend)
    seed: dict[str, object] = {
        "url": url,
        "account": account,
        "owner": owner,
        "allow_from": allow_from,
    }
    groups = services.settings.get("groups")
    if isinstance(groups, Mapping):
        members = sorted(
            {
                member
                for rows in groups.values()
                if isinstance(rows, (list, tuple))
                for member in rows
                if isinstance(member, str)
            }
        )
        if members:
            seed["group_allow_from"] = members
    poll = scoped_value(services, ENV_POLL_SECONDS).strip()
    if poll.isdigit():
        seed["poll_seconds"] = int(poll)
    max_age = scoped_value(services, ENV_MAX_AGE_SECONDS).strip()
    if max_age.isdigit():
        seed["max_age_seconds"] = int(max_age)
    return seed


def credential_key(services: Services, platform_settings: PlatformSettings) -> str | None:
    """Identify the Native account so Hermes refuses two profiles on the same account."""
    extra = platform_settings.extra
    url = scoped_value(services, ENV_URL).strip() or str(extra.get("url") or DEFAULT_URL)
    account = scoped_value(services, ENV_ACCOUNT).strip() or str(extra.get("account") or "")
    if not account:
        return None
    return f"{url}|{account}"


def validate_platform(services: Services, platform_settings: PlatformSettings) -> bool:
    """Validate merged platform settings and scoped token without network or disk writes."""
    try:
        extra = platform_settings.extra
        if not isinstance(extra, Mapping):
            return False
        url = scoped_value(services, ENV_URL).strip() or str(extra.get("url") or DEFAULT_URL)
        account = scoped_value(services, ENV_ACCOUNT).strip() or str(extra.get("account") or "")
        owner = scoped_value(services, ENV_OWNER).strip() or str(extra.get("owner") or "")
        endpoint(url)
        check(identifier(account) and identifier(owner), "invalid account or owner ID")
        parse_token(scoped_value(services, ENV_TOKEN))
        return True
    except BridgeError:
        return False


async def standalone_send(
    services: Services, message: Outbound, platform_settings: PlatformSettings
) -> Receipt:
    """Opt-in standalone proactive owner delivery (e.g. from a separate cron worker process)."""
    if (
        message.interim
        or message.reply_to is not None
        or (message.metadata or {}).get("is_approval_prompt")
    ):
        return Receipt(success=False, permanent=True, error="Non-interactive notifications only")
    if message.payload is not None:
        return Receipt(success=False, permanent=True, error="Unsupported outbound payload")
    try:
        cfg = Settings.from_sdk(services, platform_settings)
    except BridgeError as exc:
        return Receipt(success=False, permanent=True, error=str(exc))
    if not cfg.proactive.enabled:
        return Receipt(
            success=False,
            permanent=True,
            error="Proactive owner delivery is disabled; enable via `hermes wechat-native proactive --enable --apply`",
        )
    if not is_owner_target(message.chat_id, cfg):
        return Receipt(
            success=False,
            permanent=True,
            error="Proactive delivery is restricted to the authorized owner DM",
        )
    try:
        api = Native(cfg)
    except BridgeError as exc:
        return Receipt(success=False, permanent=True, error=str(exc))
    meta = message.metadata or {}
    source = "cron" if "job_id" in meta else (message.origin or "standalone")
    idem = meta.get("idempotency_key") or meta.get("run_id")
    ok, send_key, reason, uncertain = await send_proactive_owner(
        cfg,
        message.text,
        api=api,
        source=str(source),
        key=str(idem) if idem else None,
    )
    if ok:
        return Receipt(success=True, message_id=send_key)
    return Receipt(
        success=False,
        permanent=True,
        uncertain=uncertain,
        error=reason or "Proactive send refused",
    )


@contextmanager
def edit_lock(directory: Path):
    directory = ensure_private_dir(directory)
    fd = os.open(directory / "consumer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BridgeError("stop the Hermes gateway before changing WeChat settings") from None
        yield
    finally:
        os.close(fd)


def check_friends(api: Native, own: str) -> None:
    for friend in api.cfg.friends:
        check(
            friend != own and friend != api.cfg.owner,
            "friend ID must be a distinct contact (not self or owner)",
        )
        thread = api.thread(friend)
        check(
            thread
            and thread.get("peerId") == thread.get("id") == friend
            and thread.get("accountId") == api.cfg.account
            and thread.get("kind") == "direct"
            and not thread.get("deleted"),
            "configured friend direct thread not found",
        )


def check_groups(api: Native, own: str) -> None:
    for room, members in api.cfg.groups.items():
        group = api.thread(room)
        check(
            group
            and group.get("peerId") == group.get("id") == room
            and group.get("accountId") == api.cfg.account
            and group.get("kind") == "group"
            and not group.get("deleted"),
            "configured group thread not found",
        )
        for sender in members:
            check(
                sender != own and api.member(room, sender),
                "group membership unconfirmed; refresh Native group data and check IDs",
            )


def _extract_token_input(raw: str) -> str:
    text = raw.strip()
    if text.startswith("{"):
        payload = json.loads(text, object_pairs_hook=unique)
        check(type(payload) is dict, "invalid token JSON")
        text = payload.get("token", "")
    return parse_token(text)


def interactive_setup(ctx: CliContext) -> None:
    """Interactive setup hook for ``hermes gateway setup``."""
    ui = ctx.ui
    if ui is None:
        ctx.echo("Interactive terminal UI is unavailable.", style="error")
        return
    services = ctx.services
    ctx.echo("Agent WeChat Native", style="header")
    try:
        existing = all(
            scoped_value(services, name).strip()
            for name in (ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN)
        )
    except BridgeError as exc:
        ctx.echo(str(exc), style="error")
        return
    if existing and not ui.confirm(
        "Agent WeChat Native is already configured. Reconfigure?", default=False
    ):
        return
    ctx.echo(
        "Non-interactive chats only. No clarifications or approvals over WeChat. "
        "Setup writes URL, account, owner and token to this profile's secrets (.env). "
        "Connect Hermes to a local Agent WeChat Native daemon on a loopback HTTP IP. "
        "Use a single-account scoped token (read + send, plus media if media is enabled).",
        style="info",
    )
    try:
        raw_url = ui.ask(
            "Native loopback URL",
            default=scoped_value(services, ENV_URL) or DEFAULT_URL,
        )
        if raw_url is None:
            ctx.echo("Setup cancelled.", style="warning")
            return
        url = raw_url.strip()
        endpoint(url)

        raw_account = ui.ask(
            "Native account ID",
            default=scoped_value(services, ENV_ACCOUNT) or "personal",
        )
        if raw_account is None:
            ctx.echo("Setup cancelled.", style="warning")
            return
        account = raw_account.strip()
        check(identifier(account), "invalid account ID")

        raw_token = ui.ask(
            "Scoped Native token (or JSON from wx tokens create --json)",
            secret=True,
        )
        if raw_token is None:
            ctx.echo("Setup cancelled.", style="warning")
            return
        token = _extract_token_input(raw_token)

        state_dir = ensure_private_dir(services.data_dir)
        probe_cfg = Settings(state_dir, url, account, "directory-query", {}, token_value=token)
        api = Native(probe_cfg)
        api.permissions(directory=True)
        own = api.identity()
        ctx.echo(f"Verified Native account '{account}' online (self ID: {own}).", style="success")

        if ui.confirm("Search for the owner's direct chat ID now?", default=True):
            term = (ui.ask("Owner display name search", default="") or "").strip()
            if term:
                found = api.lookup(term, "direct")
                for row in found["matches"]:
                    ctx.echo(f"  {row['id']}  ({row.get('name') or ''})")
                if found["more"]:
                    ctx.echo("  ... more results available; narrow your search term.")

        raw_owner = ui.ask(
            "Owner direct thread ID (must be a distinct WeChat contact)",
            default=scoped_value(services, ENV_OWNER),
        )
        if raw_owner is None:
            ctx.echo("Setup cancelled.", style="warning")
            return
        owner = raw_owner.strip()
        check(identifier(owner) and owner != own, "owner must be a distinct WeChat contact")
        thread = api.thread(owner)
        check(
            thread
            and thread.get("peerId") == thread.get("id") == owner
            and thread.get("accountId") == account
            and thread.get("kind") == "direct"
            and not thread.get("deleted"),
            "owner direct thread not found; send one normal DM first",
        )
        services.secrets.set(ENV_URL, url)
        services.secrets.set(ENV_ACCOUNT, account)
        services.secrets.set(ENV_OWNER, owner)
        services.secrets.set(ENV_TOKEN, token)
        ctx.echo("Saved credentials to Hermes profile secrets (.env).", style="success")
        ctx.echo(
            "Setup did not change tool access or notifications. In config.yaml, set gateway_restart_notification: false "
            "and platform_toolsets.wechat_native: [no_mcp] (1:1 typing_indicator is supported).",
            style="info",
        )
        ctx.echo(
            f"Run `{services.cli_prefix} wechat-native doctor` to verify before starting the gateway.",
            style="info",
        )
    except (BridgeError, ValueError, OSError) as exc:
        ctx.echo(f"Setup aborted: {exc}", style="error")


def _platform_settings(services: Services) -> PlatformSettings:
    try:
        return services.settings.platform("wechat_native")
    except (ValueError, KeyError, AttributeError):
        return PlatformSettings()


def _run_guarded(fn) -> CliResult:
    try:
        return fn()
    except BridgeError as exc:
        return CliResult(f"Error: {exc}", status=1)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error) as exc:
        return CliResult(
            f"Check configuration and permissions ({type(exc).__name__})",
            status=1,
        )


def cmd_lookup(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    def _run() -> CliResult:
        services = ctx.services
        ps = _platform_settings(services)
        extra = ps.extra
        search = str(values.get("search") or "").strip()
        check(bool(search), "--search is required")
        kind = values.get("kind")
        room = values.get("room")
        check(not (kind and room), "use either --kind or --room, not both")
        url = (
            str(values.get("url") or "").strip()
            or scoped_value(services, ENV_URL).strip()
            or str(extra.get("url") or DEFAULT_URL)
        )
        account = (
            str(values.get("account") or "").strip()
            or scoped_value(services, ENV_ACCOUNT).strip()
            or str(extra.get("account") or "")
        )
        check(identifier(account), "invalid account ID")
        endpoint(url)
        target = ensure_private_dir(services.data_dir)
        token_raw = scoped_value(services, ENV_TOKEN)
        cfg = Settings(
            target,
            url,
            account,
            "directory-query",
            {},
            token_value=token_raw,
        )
        api = Native(cfg)
        api.permissions(directory=True)
        api.identity()
        result = api.lookup(
            search,
            str(kind or "direct"),
            str(room) if room else None,
        )
        return CliResult(json.dumps(result, ensure_ascii=False), status=0)

    return _run_guarded(_run)


def cmd_status(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    del values

    def _run() -> CliResult:
        target = ensure_private_dir(ctx.services.data_dir)
        private_dir(target)
        return CliResult(json.dumps(summary(target / "state.db")), status=0)

    return _run_guarded(_run)


def cmd_ledger(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    del values

    def _run() -> CliResult:
        target = ensure_private_dir(ctx.services.data_dir)
        private_dir(target)
        return CliResult(json.dumps(inspect_ledger(target / "state.db"), indent=2), status=0)

    return _run_guarded(_run)


def cmd_doctor(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    del values

    def _run() -> CliResult:
        cfg = Settings.from_sdk(ctx.services, _platform_settings(ctx.services))
        api = Native(cfg)
        api.permissions()
        own = api.identity()
        _, newest = api.page()
        thread = api.thread(cfg.owner)
        check(
            thread
            and thread.get("peerId") == thread.get("id") == cfg.owner
            and thread.get("accountId") == cfg.account
            and thread.get("kind") == "direct"
            and not thread.get("deleted"),
            "owner's direct thread not found",
        )
        check_friends(api, own)
        check_groups(api, own)
        check_library(cfg)
        info = summary(cfg.directory / "state.db", scope=(cfg.account, own, cfg.owner))
        if "cursor" in info:
            check(newest >= info["cursor"], "Native cursor moved backwards")
            api.page(info["cursor"])
        pro = "enabled" if cfg.proactive.enabled else "disabled"
        return CliResult(
            f"Native online, scoped token, owner verified, {len(cfg.friends)} friend(s) verified, "
            f"{len(cfg.groups)} group(s) verified, proactive owner delivery {pro}, "
            f"concurrency={cfg.max_concurrent_turns}, newest cursor {newest}. No send attempted.",
            status=0,
        )

    return _run_guarded(_run)


def cmd_groups(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    def _run() -> CliResult:
        services = ctx.services
        ps = _platform_settings(services)
        clear = bool(values.get("clear"))
        raw_groups = values.get("group")
        apply_changes = bool(values.get("apply"))
        check(clear != bool(raw_groups), "specify either --group or --clear")
        existing = services.settings.get("groups")
        if existing is None:
            existing = ps.extra.get("groups", {})
        check(isinstance(existing, Mapping), "invalid existing groups")
        new_groups = {} if clear else parse_groups(list(raw_groups or ()))
        candidate = Settings.from_sdk(services, ps, groups_override=new_groups)
        if candidate.groups:
            api = Native(candidate)
            api.permissions()
            check_groups(api, api.identity())
        lines = [
            f"Replace the full group allowlist: {len(existing)} -> {len(candidate.groups)} groups."
        ]
        if apply_changes:
            with edit_lock(candidate.directory):
                # Hermes settings.set deep-merges mappings; reset first so removed rooms never linger.
                services.settings.set("groups", None)
                services.settings.set("groups", new_groups)
            lines.append(
                "Saved to plugin settings (plugins.entries.wechat-native.settings.groups). "
                "Restart the Hermes gateway to apply."
            )
        else:
            lines.append("Dry run. Use --apply to write.")
        return CliResult("\n".join(lines), status=0)

    return _run_guarded(_run)


def cmd_friends(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    def _run() -> CliResult:
        services = ctx.services
        ps = _platform_settings(services)
        clear = bool(values.get("clear"))
        raw_friends = values.get("friend")
        allow_media = bool(values.get("allow_media"))
        no_media = bool(values.get("no_media"))
        max_hour = values.get("max_per_hour")
        max_day = values.get("max_per_day")
        apply_changes = bool(values.get("apply"))
        check(not (clear and raw_friends), "use either --friend or --clear, not both")
        check(not (allow_media and no_media), "use either --allow-media or --no-media, not both")

        current_cfg = Settings.from_sdk(services, ps)
        existing_friends = list(current_cfg.friends)
        if clear:
            new_friends: list[str] = []
        elif raw_friends:
            new_friends = list(raw_friends)
        else:
            new_friends = existing_friends

        current_policy = current_cfg.friend_policy
        policy_raw = {
            "allow_media": True
            if allow_media
            else (False if no_media else current_policy.allow_media),
            "max_per_hour": current_policy.max_per_hour if max_hour is None else max_hour,
            "max_per_day": current_policy.max_per_day if max_day is None else max_day,
        }
        parsed_policy = FriendPolicyOptions.parse(policy_raw)
        candidate = Settings.from_sdk(
            services,
            ps,
            friends_override=new_friends,
            friend_policy_override=policy_raw,
        )
        if candidate.friends and (raw_friends or not clear):
            api = Native(candidate)
            api.permissions()
            check_friends(api, api.identity())
        lines = [
            f"Friend DM allowlist: {len(existing_friends)} -> {len(candidate.friends)} friend(s); "
            f"allow_media={parsed_policy.allow_media}, "
            f"max_per_hour={parsed_policy.max_per_hour}, "
            f"max_per_day={parsed_policy.max_per_day}."
        ]
        if apply_changes:
            with edit_lock(candidate.directory):
                services.settings.set("friends", new_friends)
                services.settings.set(
                    "friend_policy",
                    {
                        "allow_media": parsed_policy.allow_media,
                        "max_per_hour": parsed_policy.max_per_hour,
                        "max_per_day": parsed_policy.max_per_day,
                    },
                )
            lines.append(
                "Saved to plugin settings (plugins.entries.wechat-native.settings.friends / "
                "friend_policy). Restart the Hermes gateway to apply."
            )
        else:
            lines.append("Dry run. Use --apply to write.")
        return CliResult("\n".join(lines), status=0)

    return _run_guarded(_run)


def cmd_proactive(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    def _run() -> CliResult:
        services = ctx.services
        ps = _platform_settings(services)
        enable = bool(values.get("enable"))
        disable = bool(values.get("disable"))
        check(not (enable and disable), "use either --enable or --disable, not both")
        current = Settings.from_sdk(services, ps).proactive
        enabled = True if enable else (False if disable else current.enabled)
        max_hour = values.get("max_per_hour")
        max_day = values.get("max_per_day")
        raw = {
            "enabled": enabled,
            "max_per_hour": current.max_per_hour if max_hour is None else max_hour,
            "max_per_day": current.max_per_day if max_day is None else max_day,
        }
        parsed = ProactiveOptions.parse(raw)
        candidate = Settings.from_sdk(services, ps, proactive_override=raw)
        lines = [
            f"Proactive owner-only delivery: enabled={parsed.enabled}, "
            f"max_per_hour={parsed.max_per_hour}, max_per_day={parsed.max_per_day}."
        ]
        if values.get("apply"):
            with edit_lock(candidate.directory):
                services.settings.set(
                    "proactive",
                    {
                        "enabled": parsed.enabled,
                        "max_per_hour": parsed.max_per_hour,
                        "max_per_day": parsed.max_per_day,
                    },
                )
            lines.append(
                "Saved to plugin settings (plugins.entries.wechat-native.settings.proactive). "
                "Restart the Hermes gateway to apply."
            )
        else:
            lines.append("Dry run. Use --apply to write.")
        return CliResult("\n".join(lines), status=0)

    return _run_guarded(_run)


def cmd_rebase(ctx: CliContext, values: Mapping[str, object]) -> CliResult:
    def _run() -> CliResult:
        services = ctx.services
        ps = _platform_settings(services)
        cfg = Settings.from_sdk(services, ps)
        api = Native(cfg)
        api.permissions()
        own = api.identity()
        _, newest = api.page()
        info = inspect_ledger(cfg.directory / "state.db", scope=(cfg.account, own, cfg.owner))
        check("cursor" in info, "ledger is not initialized; start the bridge normally")
        old_cursor = info["cursor"]
        unknown_count = len(info.get("unresolved_turns", []))
        lines = [
            f"Ledger cursor: {old_cursor} -> Native newest cursor: {newest} "
            f"(unresolved turns: {unknown_count})."
        ]
        if values.get("apply"):
            with edit_lock(cfg.directory):
                old_c, new_c, _ = rebase_cursor(
                    cfg, own, newest, ack_unknown=bool(values.get("ack_unknown"))
                )
            lines.append(
                f"Rebased cursor {old_c} -> {new_c} while preserving all idempotency records. "
                "You may now restart the Hermes gateway."
            )
        else:
            lines.append("Dry run. Stop the gateway and pass --apply to update the cursor.")
        return CliResult("\n".join(lines), status=0)

    return _run_guarded(_run)
