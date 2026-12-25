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
from hermes_sdk.platform import PlatformSettings

from .config import (
    DEFAULT_URL,
    ENV_ACCOUNT,
    ENV_MAX_AGE_SECONDS,
    ENV_OWNER,
    ENV_POLL_SECONDS,
    ENV_TOKEN,
    ENV_URL,
    BridgeError,
    Settings,
    check,
    endpoint,
    ensure_private_dir,
    identifier,
    parse_groups,
    parse_token,
    private_dir,
    unique,
)
from .ledger import summary
from .media import check_library
from .native import Native


def _secret(services: Services, name: str, default: str = "") -> str:
    value = services.secrets.get(name)
    return default if value is None else str(value)


def check_requirements() -> bool:
    """Passive dependency probe: stdlib-only runtime."""
    return True


def seed_platform(services: Services) -> dict[str, object]:
    """Seed PlatformConfig.extra from profile-scoped secrets and plugin settings."""
    account = _secret(services, ENV_ACCOUNT).strip()
    owner = _secret(services, ENV_OWNER).strip()
    token = _secret(services, ENV_TOKEN).strip()
    if not (account and owner and token):
        return {}
    url = _secret(services, ENV_URL).strip() or DEFAULT_URL
    seed: dict[str, object] = {
        "url": url,
        "account": account,
        "owner": owner,
        "allow_from": [owner],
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
    poll = _secret(services, ENV_POLL_SECONDS).strip()
    if poll.isdigit():
        seed["poll_seconds"] = int(poll)
    max_age = _secret(services, ENV_MAX_AGE_SECONDS).strip()
    if max_age.isdigit():
        seed["max_age_seconds"] = int(max_age)
    return seed


def credential_key(services: Services, platform_settings: PlatformSettings) -> str | None:
    """Identify the Native account so Hermes refuses two profiles on the same account."""
    extra = platform_settings.extra
    url = _secret(services, ENV_URL).strip() or str(extra.get("url") or DEFAULT_URL)
    account = _secret(services, ENV_ACCOUNT).strip() or str(extra.get("account") or "")
    if not account:
        return None
    return f"{url}|{account}"


def validate_platform(services: Services, platform_settings: PlatformSettings) -> bool:
    """Validate merged platform settings and scoped token without network or disk writes."""
    try:
        extra = platform_settings.extra
        if not isinstance(extra, Mapping):
            return False
        url = _secret(services, ENV_URL).strip() or str(extra.get("url") or DEFAULT_URL)
        account = _secret(services, ENV_ACCOUNT).strip() or str(extra.get("account") or "")
        owner = _secret(services, ENV_OWNER).strip() or str(extra.get("owner") or "")
        endpoint(url)
        check(identifier(account) and identifier(owner), "invalid account or owner ID")
        parse_token(_secret(services, ENV_TOKEN))
        return True
    except BridgeError:
        return False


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
    existing = all(
        _secret(services, name).strip() for name in (ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN)
    )
    if existing and not ui.confirm(
        "Agent WeChat Native is already configured. Reconfigure?", default=False
    ):
        return
    ctx.echo(
        "Connect Hermes to a local Agent WeChat Native daemon on a loopback HTTP IP. "
        "Use a single-account scoped token (read + send, plus media if media is enabled).",
        style="info",
    )
    try:
        raw_url = ui.ask(
            "Native loopback URL",
            default=_secret(services, ENV_URL) or DEFAULT_URL,
        )
        if raw_url is None:
            ctx.echo("Setup cancelled.", style="warning")
            return
        url = raw_url.strip()
        endpoint(url)

        raw_account = ui.ask(
            "Native account ID",
            default=_secret(services, ENV_ACCOUNT) or "personal",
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
            default=_secret(services, ENV_OWNER),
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
            "Recommended config.yaml defaults: set platforms.wechat_native.typing_indicator: false, "
            "gateway_restart_notification: false, and platform_toolsets.wechat_native: [no_mcp].",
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
            or _secret(services, ENV_URL).strip()
            or str(extra.get("url") or DEFAULT_URL)
        )
        account = (
            str(values.get("account") or "").strip()
            or _secret(services, ENV_ACCOUNT).strip()
            or str(extra.get("account") or "")
        )
        check(identifier(account), "invalid account ID")
        endpoint(url)
        target = ensure_private_dir(services.data_dir)
        token_raw = services.secrets.get(ENV_TOKEN)
        cfg = Settings(
            target,
            url,
            account,
            "directory-query",
            {},
            token_value="" if token_raw is None else str(token_raw),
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
        check_groups(api, own)
        check_library(cfg)
        info = summary(cfg.directory / "state.db", scope=(cfg.account, own, cfg.owner))
        if "cursor" in info:
            check(newest >= info["cursor"], "Native cursor moved backwards")
            api.page(info["cursor"])
        return CliResult(
            f"Native online, scoped token, owner verified, {len(cfg.groups)} group(s) verified, "
            f"newest cursor {newest}. No send attempted.",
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
                services.settings.set("groups", new_groups)
            lines.append(
                "Saved to plugin settings (plugins.entries.wechat-native.settings.groups). "
                "Restart the Hermes gateway to apply."
            )
        else:
            lines.append("Dry run. Use --apply to write.")
        return CliResult("\n".join(lines), status=0)

    return _run_guarded(_run)
