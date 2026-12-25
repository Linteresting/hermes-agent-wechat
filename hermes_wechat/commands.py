"""Native Hermes setup hooks and ``hermes wechat-native`` CLI subcommands."""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from . import PLATFORM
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
    default_state_dir,
    endpoint,
    ensure_private_dir,
    get_scoped_env,
    identifier,
    parse_groups,
    parse_token,
    private_dir,
    unique,
)
from .ledger import summary
from .media import check_library
from .native import Native

_YAML_SCALAR_SPEC = (
    ("url", ENV_URL, "str"),
    ("account", ENV_ACCOUNT, "str"),
    ("owner", ENV_OWNER, "str"),
    ("poll_seconds", ENV_POLL_SECONDS, "str"),
    ("max_age_seconds", ENV_MAX_AGE_SECONDS, "str"),
)

_ENV_SEED_SPEC = (
    (ENV_URL, "url", None),
    (ENV_ACCOUNT, "account", None),
    (ENV_OWNER, "owner", None),
    (ENV_POLL_SECONDS, "poll_seconds", int),
    (ENV_MAX_AGE_SECONDS, "max_age_seconds", int),
)


def check_requirements() -> bool:
    """Passive dependency probe: stdlib-only runtime."""
    return True


def apply_yaml_config(yaml_cfg: dict, platform_cfg: dict) -> dict | None:
    """Bridge scalar YAML keys into profile-safe extra/env and preserve structured dicts."""
    from gateway.platforms._shared import apply_yaml_bridge

    seeded = apply_yaml_bridge(platform_cfg, _YAML_SCALAR_SPEC) or {}
    for key in ("groups", "media"):
        if key in platform_cfg:
            seeded[key] = platform_cfg[key]
    return seeded or None


def env_enablement() -> dict | None:
    """Seed PlatformConfig.extra from profile-scoped env vars when minimally configured."""
    from gateway.platforms._shared import seed_extra_from_env

    account = get_scoped_env(ENV_ACCOUNT, "").strip()
    owner = get_scoped_env(ENV_OWNER, "").strip()
    token = get_scoped_env(ENV_TOKEN, "").strip()
    if not (account and owner and token):
        return None
    seed = seed_extra_from_env(_ENV_SEED_SPEC)
    seed.setdefault("url", DEFAULT_URL)
    return seed


def validate_config(config) -> bool:
    """Validate merged PlatformConfig and scoped token without network or disk writes."""
    try:
        extra = getattr(config, "extra", None) or {}
        if type(extra) is not dict:
            return False
        url = get_scoped_env(ENV_URL, "").strip() or extra.get("url") or DEFAULT_URL
        account = get_scoped_env(ENV_ACCOUNT, "").strip() or extra.get("account", "")
        owner = get_scoped_env(ENV_OWNER, "").strip() or extra.get("owner", "")
        endpoint(url)
        check(identifier(account) and identifier(owner), "invalid account or owner ID")
        parse_token(get_scoped_env(ENV_TOKEN, ""))
        return True
    except BridgeError:
        return False


def is_connected(config) -> bool:
    """Report whether this platform is configured in env or config.yaml."""
    return validate_config(config)


def config_connected(config) -> bool:
    """Gateway verdict from merged PlatformConfig and profile-scoped token."""
    return validate_config(config)


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home()).expanduser().absolute()
    except ImportError:
        return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser().absolute()


def _load_yaml_doc(home: Path) -> dict:
    from hermes_yaml import safe_load

    config_path = home / "config.yaml"
    if not config_path.exists():
        return {}
    check(config_path.is_file() and not config_path.is_symlink(), "invalid Hermes config.yaml")
    doc = safe_load(config_path.read_text(encoding="utf-8"))
    if doc is None:
        return {}
    check(type(doc) is dict, "invalid Hermes config.yaml")
    return doc


def _write_atomic(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
        tmp = Path(f.name)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _save_yaml_doc(home: Path, doc: dict) -> None:
    from hermes_yaml import safe_dump

    check(home.is_dir() and not home.is_symlink(), "missing Hermes home directory")
    rendered = safe_dump(doc, allow_unicode=True, sort_keys=False)
    _write_atomic(home / "config.yaml", rendered)


def _platform_extra_from_doc(doc: dict) -> dict:
    platforms = doc.get("platforms")
    section = platforms.get(PLATFORM) if isinstance(platforms, dict) else None
    if not isinstance(section, dict):
        return {}
    extra = section.get("extra")
    merged = dict(extra) if isinstance(extra, dict) else {}
    for key in ("url", "account", "owner", "groups", "media", "poll_seconds", "max_age_seconds"):
        if key in section and key not in merged:
            merged[key] = section[key]
    return merged


def _ensure_safe_platform_defaults(doc: dict, *, groups: dict | None = None) -> dict:
    platforms = doc.setdefault("platforms", {})
    check(type(platforms) is dict, "invalid platforms section in config.yaml")
    section = platforms.setdefault(PLATFORM, {})
    check(type(section) is dict, "invalid wechat_native section in config.yaml")
    section.setdefault("enabled", True)
    section["typing_indicator"] = False
    section["gateway_restart_notification"] = False
    extra = section.setdefault("extra", {})
    check(type(extra) is dict, "invalid wechat_native.extra in config.yaml")
    if groups is not None:
        extra["groups"] = groups
    toolsets = doc.setdefault("platform_toolsets", {})
    check(type(toolsets) is dict, "invalid platform_toolsets section in config.yaml")
    toolsets.setdefault(PLATFORM, ["no_mcp"])
    return doc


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


def interactive_setup() -> None:
    """Interactive setup hook for ``hermes gateway setup``."""
    from hermes_cli.gateway_setup_wizard import (
        confirm_reconfigure,
        print_setup_header,
        save_env_values,
    )
    from hermes_cli.setup import prompt, prompt_yes_no

    print_setup_header("Agent WeChat Native")
    if not confirm_reconfigure("Agent WeChat Native", ENV_URL, ENV_ACCOUNT, ENV_OWNER, ENV_TOKEN):
        return
    print(
        "  Connect Hermes to a local Agent WeChat Native daemon on a loopback HTTP IP.\n"
        "  Use a single-account scoped token (read + send, plus media if media is enabled).\n"
    )
    try:
        url = prompt(
            "Native loopback URL", default=get_scoped_env(ENV_URL, "") or DEFAULT_URL
        ).strip()
        endpoint(url)
        account = prompt(
            "Native account ID", default=get_scoped_env(ENV_ACCOUNT, "") or "personal"
        ).strip()
        check(identifier(account), "invalid account ID")
        raw_token = prompt(
            "Scoped Native token (or JSON from wx tokens create --json)", password=True
        )
        token = _extract_token_input(raw_token)

        state_dir = default_state_dir()
        probe_cfg = Settings(state_dir, url, account, "directory-query", {}, token_value=token)
        api = Native(probe_cfg)
        api.permissions(directory=True)
        own = api.identity()
        print(f"  Verified Native account '{account}' online (self ID: {own}).")

        if prompt_yes_no("  Search for the owner's direct chat ID now?", True):
            term = prompt("  Owner display name search", default="").strip()
            if term:
                found = api.lookup(term, "direct")
                for row in found["matches"]:
                    print(f"    {row['id']}  ({row.get('name') or ''})")
                if found["more"]:
                    print("    ... more results available; narrow your search term.")

        owner = prompt(
            "Owner direct thread ID (must be a distinct WeChat contact)",
            default=get_scoped_env(ENV_OWNER, ""),
        ).strip()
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
        save_env_values(
            **{
                ENV_URL: url,
                ENV_ACCOUNT: account,
                ENV_OWNER: owner,
                ENV_TOKEN: token,
            }
        )
        home = _hermes_home()
        doc = _ensure_safe_platform_defaults(_load_yaml_doc(home))
        _save_yaml_doc(home, doc)
        print("  Saved credentials to Hermes .env and safe platform defaults to config.yaml.")
        print("  Run `hermes wechat-native doctor` to verify before starting the gateway.")
    except (BridgeError, ValueError, OSError) as exc:
        print(f"  Setup aborted: {exc}", file=sys.stderr)


def _settings_for_cli(home: Path, state_dir: Path | None = None) -> Settings:
    doc = _load_yaml_doc(home)
    extra = _platform_extra_from_doc(doc)
    target = ensure_private_dir(state_dir) if state_dir is not None else default_state_dir()
    return Settings.from_platform_config(SimpleNamespace(extra=extra), directory=target)


def cmd_lookup(args, home: Path, state_dir: Path | None = None) -> int:
    doc = _load_yaml_doc(home)
    extra = _platform_extra_from_doc(doc)
    url = args.url or get_scoped_env(ENV_URL, "").strip() or extra.get("url") or DEFAULT_URL
    account = args.account or get_scoped_env(ENV_ACCOUNT, "").strip() or extra.get("account", "")
    check(identifier(account), "invalid account ID")
    endpoint(url)
    target = ensure_private_dir(state_dir) if state_dir is not None else default_state_dir()
    cfg = Settings(target, url, account, "directory-query", {})
    api = Native(cfg)
    api.permissions(directory=True)
    api.identity()
    print(json.dumps(api.lookup(args.search, args.kind, args.room), ensure_ascii=False))
    return 0


def cmd_status(home: Path, state_dir: Path | None = None) -> int:
    target = ensure_private_dir(state_dir) if state_dir is not None else default_state_dir()
    private_dir(target)
    print(json.dumps(summary(target / "state.db")))
    return 0


def cmd_doctor(home: Path, state_dir: Path | None = None) -> int:
    cfg = _settings_for_cli(home, state_dir)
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
    print(
        f"Native online, scoped token, owner verified, {len(cfg.groups)} group(s) verified, "
        f"newest cursor {newest}. No send attempted."
    )
    return 0


def cmd_groups(args, home: Path, state_dir: Path | None = None) -> int:
    doc = _load_yaml_doc(home)
    extra = _platform_extra_from_doc(doc)
    previous_groups = extra.get("groups", {})
    check(type(previous_groups) is dict, "invalid existing groups")
    new_groups = {} if args.clear else parse_groups(args.group or [])
    target = ensure_private_dir(state_dir) if state_dir is not None else default_state_dir()
    candidate = Settings.from_platform_config(
        SimpleNamespace(extra={**extra, "groups": new_groups}), directory=target
    )
    if candidate.groups:
        api = Native(candidate)
        api.permissions()
        check_groups(api, api.identity())
    print(
        f"Replace the full group allowlist: {len(previous_groups)} -> {len(candidate.groups)} groups."
    )
    if args.apply:
        with edit_lock(target):
            fresh = _load_yaml_doc(home)
            _ensure_safe_platform_defaults(fresh, groups=new_groups)
            _save_yaml_doc(home, fresh)
        print("Saved to config.yaml. Restart the Hermes gateway to apply.")
    else:
        print("Dry run. Use --apply to write.")
    return 0


def setup_cli(parser) -> None:
    """Attach subcommands to ``hermes wechat-native``."""
    sub = parser.add_subparsers(dest="wechat_command", required=True)

    lookup = sub.add_parser("lookup", help="read names and IDs from local Native; never sends")
    lookup.add_argument("--account", help="override configured WECHAT_NATIVE_ACCOUNT")
    lookup.add_argument("--url", help="override configured WECHAT_NATIVE_URL")
    lookup.add_argument("--search", required=True, help="display name search term")
    mode = lookup.add_mutually_exclusive_group()
    mode.add_argument("--kind", choices=("direct", "group"), default="direct")
    mode.add_argument("--room", help="find members of this exact @chatroom group")

    groups = sub.add_parser("groups", help="replace the full group allowlist; dry-run by default")
    values = groups.add_mutually_exclusive_group(required=True)
    values.add_argument("--group", action="append", metavar="ROOM=MEMBER[,MEMBER]")
    values.add_argument("--clear", action="store_true", help="disable all groups (works offline)")
    groups.add_argument("--apply", action="store_true", help="write changes to config.yaml")

    sub.add_parser("doctor", help="read-only verification of token, account, allowlist, and ledger")
    sub.add_parser("status", help="print local bridge ledger status JSON")


def run_cli(args, *, home: Path | None = None, state_dir: Path | None = None) -> int:
    """Execute ``hermes wechat-native <subcommand>``."""
    target_home = Path(home).expanduser().absolute() if home is not None else _hermes_home()
    try:
        cmd = args.wechat_command
        if cmd == "lookup":
            return cmd_lookup(args, target_home, state_dir)
        if cmd == "status":
            return cmd_status(target_home, state_dir)
        if cmd == "doctor":
            return cmd_doctor(target_home, state_dir)
        if cmd == "groups":
            return cmd_groups(args, target_home, state_dir)
        raise BridgeError("unknown command")
    except BridgeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error) as exc:
        print(
            f"Check configuration and permissions ({type(exc).__name__})",
            file=sys.stderr,
        )
        return 1
