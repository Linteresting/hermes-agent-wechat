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


def _secret(services, name, default=""):
    value = services.secrets.get(name)
    return default if value is None else str(value)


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
    token_value: str | None = field(default=None, repr=False)
    outbox: Path | None = None

    @classmethod
    def from_mapping(cls, directory, raw, *, token=None, outbox=None):
        directory = Path(directory)
        private_dir(directory)
        required = {"account", "owner", "url"}
        check(
            type(raw) is dict
            and required
            <= raw.keys()
            <= required | {"groups", "poll_seconds", "max_age_seconds", "media", "proactive"},
            "missing or unknown configuration fields",
        )
        data = dict(raw)
        data.setdefault("groups", {})
        data["poll_seconds"] = _parse_int(data.get("poll_seconds", 2), "poll_seconds", 1, 60)
        data["max_age_seconds"] = _parse_int(
            data.get("max_age_seconds", 300), "max_age_seconds", 1, 3600
        )
        data["media"] = MediaOptions.parse(data.get("media", {}))
        data["proactive"] = ProactiveOptions.parse(data.get("proactive", {}))
        cfg = cls(
            directory,
            **data,
            token_value=token,
            outbox=Path(outbox).expanduser().absolute() if outbox else None,
        )
        endpoint(cfg.url)
        check(identifier(cfg.account) and identifier(cfg.owner), "invalid account or owner ID")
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
    ):
        extra = getattr(platform_settings, "extra", None) or {}
        check(isinstance(extra, Mapping), "invalid platform extra configuration")
        url = _secret(services, ENV_URL).strip() or extra.get("url") or DEFAULT_URL
        account = _secret(services, ENV_ACCOUNT).strip() or extra.get("account", "")
        owner = _secret(services, ENV_OWNER).strip() or extra.get("owner", "")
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
        raw = {
            "url": url,
            "account": account,
            "owner": owner,
            "groups": groups,
            "media": media_cfg,
            "proactive": proactive_cfg,
        }
        env_poll = _secret(services, ENV_POLL_SECONDS).strip()
        if env_poll:
            raw["poll_seconds"] = env_poll
        else:
            poll = read_sdk_setting(services, "poll_seconds", extra, None)
            if poll is not None:
                raw["poll_seconds"] = poll
        env_age = _secret(services, ENV_MAX_AGE_SECONDS).strip()
        if env_age:
            raw["max_age_seconds"] = env_age
        else:
            age = read_sdk_setting(services, "max_age_seconds", extra, None)
            if age is not None:
                raw["max_age_seconds"] = age
        target = ensure_private_dir(directory if directory is not None else services.data_dir)
        outbox_raw = _secret(services, ENV_OUTBOX).strip()
        token_raw = services.secrets.get(ENV_TOKEN)
        return cls.from_mapping(
            target,
            raw,
            token="" if token_raw is None else str(token_raw),
            outbox=outbox_raw or None,
        )

    def token(self):
        raw = self.token_value if self.token_value is not None else os.getenv(ENV_TOKEN, "")
        return parse_token(raw)
