"""Private configuration for a single Native account and an explicit sender list."""

import ipaddress
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ENV_URL = "WECHAT_NATIVE_URL"
ENV_ACCOUNT = "WECHAT_NATIVE_ACCOUNT"
ENV_OWNER = "WECHAT_NATIVE_OWNER"
ENV_TOKEN = "WECHAT_NATIVE_TOKEN"
ENV_POLL_SECONDS = "WECHAT_NATIVE_POLL_SECONDS"
ENV_MAX_AGE_SECONDS = "WECHAT_NATIVE_MAX_AGE_SECONDS"
ENV_OUTBOX = "HERMES_WECHAT_OUTBOX"
ENV_ALLOWED_USERS = "WECHAT_NATIVE_ALLOWED_USERS"
ENV_HOME_CHANNEL = "WECHAT_NATIVE_HOME_CHANNEL"

PLUGIN_DATA_NAME = "wechat-native"
DEFAULT_URL = "http://127.0.0.1:6174"


class BridgeError(Exception):
    """A diagnostic safe to show without including message or credential data."""


class TransientNativeError(BridgeError):
    """A transient connectivity or 5xx failure on a read/poll operation."""


class FatalNativeError(BridgeError):
    """A non-recoverable integrity, scope, or cursor-expiry failure requiring operator action."""


def check(ok, reason, *, fatal=False):
    if not ok:
        raise (FatalNativeError if fatal else BridgeError)(reason)


def _thaw(value):
    """Convert read-only SDK settings containers (MappingProxyType / tuple) into plain objects."""
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


def private_dir(path):
    check(path.is_absolute() and path.resolve() == path, "expected an absolute, non-symlink path")
    info = path.stat()
    check(
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
        "private directory required (0700)",
    )


def ensure_private_dir(path):
    path = Path(path).expanduser().absolute()
    check(not path.is_symlink(), "expected a non-symlink directory")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    check(
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid(),
        "private directory must be owned by this user",
    )
    if info.st_mode & 0o077:
        path.chmod(0o700)
    private_dir(path)
    return path


def parse_token(raw):
    check(type(raw) is str, "configure WECHAT_NATIVE_TOKEN")
    token = raw.strip()
    check(
        bool(token) and re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,2}", token) is not None,
        "invalid Native token format",
    )
    return token


def endpoint(url):
    check(
        type(url) is str and all(ord(c) > 32 for c in url) and "?" not in url and "#" not in url,
        "invalid Native URL",
    )
    try:
        parsed = urlsplit(url)
        host = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except ValueError:
        raise BridgeError("use an HTTP loopback IP and explicit port") from None
    check(
        parsed.scheme == "http"
        and host.is_loopback
        and port
        and parsed.username is None
        and parsed.path in ("", "/")
        and "%" not in str(host),
        "use http://127.0.0.1:PORT",
    )
    return str(host), port


def identifier(value):
    return (
        type(value) is str
        and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,255}", value) is not None
    )


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "duplicate JSON field")
    return result


def parse_groups(values):
    groups = {}
    for raw in values:
        room, sep, members = raw.partition("=")
        check(
            sep and room and members and room not in groups,
            "use --group ROOM@chatroom=MEMBER[,MEMBER] once per group",
        )
        groups[room] = members.split(",")
    return groups


def _parse_int(value, label, low, high):
    if type(value) is str:
        text = value.strip()
        check(re.fullmatch(r"[0-9]+", text) is not None, f"{label} must be {low}..{high}")
        value = int(text)
    check(type(value) is int and low <= value <= high, f"{label} must be {low}..{high}")
    return value


def scoped_value(services, name, default=""):
    try:
        value = services.secrets.get(name)
    except Exception:
        # Never expose backend details or retry outside the owning profile.
        raise BridgeError("Hermes profile secrets unavailable") from None
    check(value is None or type(value) is str, "invalid profile secret")
    return default if value is None else value


def read_sdk_setting(services, key, extra, default):
    value = services.settings.get(key)
    if value is not None:
        return _thaw(value)
    if key in extra:
        return _thaw(extra[key])
    return default


KINDS = ("image", "file", "sticker", "voice")
MAX_MEDIA_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class ProactiveOptions:
    """Opt-in owner-only proactive delivery policy (cron / notifications)."""

    enabled: bool = False
    max_per_hour: int = 12
    max_per_day: int = 60

    @classmethod
    def parse(cls, raw):
        raw = _thaw(raw)
        check(
            type(raw) is dict and raw.keys() <= {"enabled", "max_per_hour", "max_per_day"},
            "invalid proactive configuration",
        )
        enabled = raw.get("enabled", False)
        check(type(enabled) is bool, "proactive.enabled must be boolean")
        max_per_hour = _parse_int(raw.get("max_per_hour", 12), "proactive.max_per_hour", 1, 120)
        max_per_day = _parse_int(raw.get("max_per_day", 60), "proactive.max_per_day", 1, 500)
        check(max_per_day >= max_per_hour, "proactive.max_per_day must be >= max_per_hour")
        return cls(enabled=enabled, max_per_hour=max_per_hour, max_per_day=max_per_day)


@dataclass(frozen=True)
class FriendPolicyOptions:
    """Tiered policy and usage quotas for allowlisted non-owner DM friends."""

    allow_media: bool = False
    max_per_hour: int = 20
    max_per_day: int = 100

    @classmethod
    def parse(cls, raw):
        raw = _thaw(raw)
        check(
            type(raw) is dict and raw.keys() <= {"allow_media", "max_per_hour", "max_per_day"},
            "invalid friend_policy configuration",
        )
        allow_media = raw.get("allow_media", False)
        check(type(allow_media) is bool, "friend_policy.allow_media must be boolean")
        max_per_hour = _parse_int(raw.get("max_per_hour", 20), "friend_policy.max_per_hour", 1, 200)
        max_per_day = _parse_int(raw.get("max_per_day", 100), "friend_policy.max_per_day", 1, 1000)
        check(max_per_day >= max_per_hour, "friend_policy.max_per_day must be >= max_per_hour")
        return cls(allow_media=allow_media, max_per_hour=max_per_hour, max_per_day=max_per_day)


@dataclass(frozen=True)
class GroupContextOptions:
    """In-memory bounded buffer of recent non-trigger group messages for mention/quote turns."""

    enabled: bool = True
    max_messages: int = 12
    max_age_seconds: int = 1800
    max_chars_per_message: int = 300
    allow_unlisted_members: bool = False

    @classmethod
    def parse(cls, raw):
        raw = _thaw(raw)
        check(
            type(raw) is dict
            and raw.keys()
            <= {
                "enabled",
                "max_messages",
                "max_age_seconds",
                "max_chars_per_message",
                "allow_unlisted_members",
            },
            "invalid group_context configuration",
        )
        enabled = raw.get("enabled", True)
        check(type(enabled) is bool, "group_context.enabled must be boolean")
        allow_unlisted = raw.get("allow_unlisted_members", False)
        check(
            type(allow_unlisted) is bool,
            "group_context.allow_unlisted_members must be boolean",
        )
        max_messages = _parse_int(raw.get("max_messages", 12), "group_context.max_messages", 0, 50)
        max_age = _parse_int(
            raw.get("max_age_seconds", 1800), "group_context.max_age_seconds", 60, 86400
        )
        max_chars = _parse_int(
            raw.get("max_chars_per_message", 300),
            "group_context.max_chars_per_message",
            50,
            1000,
        )
        return cls(
            enabled=enabled,
            max_messages=max_messages,
            max_age_seconds=max_age,
            max_chars_per_message=max_chars,
            allow_unlisted_members=allow_unlisted,
        )


@dataclass(frozen=True)
class ReplyOptions:
    """Native WeChat reply ergonomics (quoted replies, group @mentions, 1:1 typing status)."""

    quote_in_groups: bool = True
    quote_in_dm: bool = False
    mention_sender_in_groups: bool = True
    typing_indicator: bool = True

    @classmethod
    def parse(cls, raw):
        raw = _thaw(raw)
        check(
            type(raw) is dict
            and raw.keys()
            <= {
                "quote_in_groups",
                "quote_in_dm",
                "mention_sender_in_groups",
                "typing_indicator",
            },
            "invalid reply configuration",
        )
        quote_in_groups = raw.get("quote_in_groups", True)
        quote_in_dm = raw.get("quote_in_dm", False)
        mention_sender = raw.get("mention_sender_in_groups", True)
        typing_indicator = raw.get("typing_indicator", True)
        check(
            type(quote_in_groups) is bool
            and type(quote_in_dm) is bool
            and type(mention_sender) is bool
            and type(typing_indicator) is bool,
            "reply options must be boolean",
        )
        return cls(
            quote_in_groups=quote_in_groups,
            quote_in_dm=quote_in_dm,
            mention_sender_in_groups=mention_sender,
            typing_indicator=typing_indicator,
        )


@dataclass(frozen=True)
class MediaOptions:
    receive: tuple[str, ...] = ()
    send: tuple[str, ...] = ()
    groups: bool = False
    tts: bool = False
    auto_voice_reply: bool = False
    max_bytes: int = 8 * 1024 * 1024
    library: dict = field(default_factory=dict)

    @property
    def needs_media(self):
        # Native v4.14 allows creating a preparation with send, but reading its
        # async job requires media even for a local sticker upload.
        return bool(
            self.receive
            or any(
                entry["kind"] == "sticker" and "file" in entry for entry in self.library.values()
            )
        )

    @classmethod
    def parse(cls, raw):
        raw = _thaw(raw)
        check(
            type(raw) is dict
            and raw.keys()
            <= {"receive", "send", "groups", "tts", "auto_voice_reply", "max_bytes", "library"},
            "invalid media configuration",
        )
        cfg = cls(**raw)
        for key in ("receive", "send"):
            kinds = raw.get(key, [])
            check(
                type(kinds) is list
                and all(k in KINDS for k in kinds)
                and len(kinds) == len(set(kinds)),
                "invalid media kinds",
            )
        check(
            type(cfg.groups) is bool
            and type(cfg.tts) is bool
            and type(cfg.auto_voice_reply) is bool
            and (not cfg.tts or "voice" in cfg.send)
            and (not cfg.auto_voice_reply or (cfg.tts and "voice" in cfg.send)),
            "TTS and auto_voice_reply require voice sending and tts=true",
        )
        check(
            type(cfg.max_bytes) is int and 1 <= cfg.max_bytes <= MAX_MEDIA_BYTES,
            "invalid media byte limit",
        )
        check(type(cfg.library) is dict and len(cfg.library) <= 100, "invalid media library")
        for alias, entry in cfg.library.items():
            check(
                re.fullmatch(r"[\w-]{1,48}", alias)
                and type(entry) is dict
                and entry.get("kind") in cfg.send,
                "invalid library alias or disabled kind",
            )
            if entry["kind"] == "sticker" and set(entry) == {"kind", "saved"}:
                check(
                    type(entry["saved"]) is str and re.fullmatch("[0-9a-f]{32}", entry["saved"]),
                    "invalid saved sticker ID",
                )
            else:
                check(
                    set(entry) == {"kind", "file"}
                    and type(entry["file"]) is str
                    and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,126}", entry["file"]),
                    "use a single safe filename in the outbox",
                )
        return cls(**{**raw, "receive": tuple(cfg.receive), "send": tuple(cfg.send)})


@dataclass(frozen=True)
class Settings:
    directory: Path
    url: str
    account: str
    owner: str
    groups: dict = field(default_factory=dict)
    poll_seconds: int = 2
    max_age_seconds: int = 300
    media: MediaOptions = field(default_factory=MediaOptions)
    proactive: ProactiveOptions = field(default_factory=ProactiveOptions)
    friends: tuple[str, ...] = ()
    friend_policy: FriendPolicyOptions = field(default_factory=FriendPolicyOptions)
    group_context: GroupContextOptions = field(default_factory=GroupContextOptions)
    reply: ReplyOptions = field(default_factory=ReplyOptions)
    max_concurrent_turns: int = 4
    token_value: str | None = field(default=None, repr=False)
    outbox: Path | None = None

    @classmethod
    def from_mapping(cls, directory, raw, *, token=None, outbox=None):
        directory = Path(directory)
        private_dir(directory)
        required = {"account", "owner", "url"}
        optional = {
            "groups",
            "poll_seconds",
            "max_age_seconds",
            "media",
            "proactive",
            "friends",
            "friend_policy",
            "group_context",
            "reply",
            "max_concurrent_turns",
        }
        check(
            type(raw) is dict and required <= raw.keys() <= required | optional,
            "missing or unknown configuration fields",
        )
        data = dict(raw)
        data.setdefault("groups", {})
        data["poll_seconds"] = _parse_int(data.get("poll_seconds", 2), "poll_seconds", 1, 60)
        data["max_age_seconds"] = _parse_int(
            data.get("max_age_seconds", 300), "max_age_seconds", 1, 3600
        )
        data["max_concurrent_turns"] = _parse_int(
            data.get("max_concurrent_turns", 4), "max_concurrent_turns", 1, 16
        )
        data["media"] = MediaOptions.parse(data.get("media", {}))
        data["proactive"] = ProactiveOptions.parse(data.get("proactive", {}))
        raw_friends = _thaw(data.get("friends", []))
        check(
            type(raw_friends) is list
            and len(raw_friends) <= 100
            and all(identifier(f) for f in raw_friends)
            and len(set(raw_friends)) == len(raw_friends),
            "friends require exact unique contact IDs",
        )
        data["friends"] = tuple(raw_friends)
        data["friend_policy"] = FriendPolicyOptions.parse(data.get("friend_policy", {}))
        data["group_context"] = GroupContextOptions.parse(data.get("group_context", {}))
        data["reply"] = ReplyOptions.parse(data.get("reply", {}))
        cfg = cls(
            directory,
            **data,
            token_value=token,
            outbox=Path(outbox).expanduser().absolute() if outbox else None,
        )
        endpoint(cfg.url)
        check(identifier(cfg.account) and identifier(cfg.owner), "invalid account or owner ID")
        check(cfg.owner not in cfg.friends, "owner must not be listed in friends")
        check(type(cfg.groups) is dict and len(cfg.groups) <= 100, "invalid groups")
        for room, members in cfg.groups.items():
            check(
                room.endswith("@chatroom")
                and identifier(room.removesuffix("@chatroom"))
                and type(members) is list
                and 0 < len(members) <= 100
                and all(identifier(m) for m in members)
                and len(set(members)) == len(members),
                "groups require a chatroom ID and exact member IDs",
            )
        return cfg

    @classmethod
    def from_sdk(
        cls,
        services,
        platform_settings=None,
        *,
        directory=None,
        groups_override=None,
        proactive_override=None,
        friends_override=None,
        friend_policy_override=None,
    ):
        extra = getattr(platform_settings, "extra", None) or {}
        check(isinstance(extra, Mapping), "invalid platform extra configuration")
        url = scoped_value(services, ENV_URL).strip() or extra.get("url") or DEFAULT_URL
        account = scoped_value(services, ENV_ACCOUNT).strip() or extra.get("account", "")
        owner = scoped_value(services, ENV_OWNER).strip() or extra.get("owner", "")
        groups = (
            _thaw(groups_override)
            if groups_override is not None
            else read_sdk_setting(services, "groups", extra, {})
        )
        media_cfg = read_sdk_setting(services, "media", extra, {})
        proactive_cfg = (
            _thaw(proactive_override)
            if proactive_override is not None
            else read_sdk_setting(services, "proactive", extra, {})
        )
        friends_cfg = (
            _thaw(friends_override)
            if friends_override is not None
            else read_sdk_setting(services, "friends", extra, [])
        )
        friend_policy_cfg = (
            _thaw(friend_policy_override)
            if friend_policy_override is not None
            else read_sdk_setting(services, "friend_policy", extra, {})
        )
        group_context_cfg = read_sdk_setting(services, "group_context", extra, {})
        reply_cfg = read_sdk_setting(services, "reply", extra, {})
        raw = {
            "url": url,
            "account": account,
            "owner": owner,
            "groups": groups,
            "media": media_cfg,
            "proactive": proactive_cfg,
            "friends": friends_cfg,
            "friend_policy": friend_policy_cfg,
            "group_context": group_context_cfg,
            "reply": reply_cfg,
        }
        max_conc = read_sdk_setting(services, "max_concurrent_turns", extra, None)
        if max_conc is not None:
            raw["max_concurrent_turns"] = max_conc
        env_poll = scoped_value(services, ENV_POLL_SECONDS).strip()
        if env_poll:
            raw["poll_seconds"] = env_poll
        else:
            poll = read_sdk_setting(services, "poll_seconds", extra, None)
            if poll is not None:
                raw["poll_seconds"] = poll
        env_age = scoped_value(services, ENV_MAX_AGE_SECONDS).strip()
        if env_age:
            raw["max_age_seconds"] = env_age
        else:
            age = read_sdk_setting(services, "max_age_seconds", extra, None)
            if age is not None:
                raw["max_age_seconds"] = age
        target = ensure_private_dir(directory if directory is not None else services.data_dir)
        outbox_raw = scoped_value(services, ENV_OUTBOX).strip()
        token_raw = scoped_value(services, ENV_TOKEN)
        return cls.from_mapping(
            target,
            raw,
            token=token_raw,
            outbox=outbox_raw or None,
        )

    def token(self):
        return parse_token(self.token_value)
