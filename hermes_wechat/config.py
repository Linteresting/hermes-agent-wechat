"""Private configuration for a single Native account and an explicit sender list."""

import ipaddress
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ENV_URL = "WECHAT_NATIVE_URL"
ENV_ACCOUNT = "WECHAT_NATIVE_ACCOUNT"
ENV_OWNER = "WECHAT_NATIVE_OWNER"
ENV_TOKEN = "WECHAT_NATIVE_TOKEN"
ENV_POLL_SECONDS = "WECHAT_NATIVE_POLL_SECONDS"
ENV_MAX_AGE_SECONDS = "WECHAT_NATIVE_MAX_AGE_SECONDS"

PLUGIN_DATA_NAME = "wechat-native"
DEFAULT_URL = "http://127.0.0.1:6174"


class BridgeError(Exception):
    """A diagnostic safe to show without including message or credential data."""


def check(ok, reason):
    if not ok:
        raise BridgeError(reason)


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


def default_state_dir():
    try:
        from plugins.plugin_storage import plugin_data_dir

        return ensure_private_dir(plugin_data_dir(PLUGIN_DATA_NAME))
    except ImportError:
        home = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")).expanduser().absolute()
        return ensure_private_dir(home / "plugin-data" / PLUGIN_DATA_NAME)


def get_scoped_env(name, default=""):
    try:
        from gateway.platforms._shared import get_scoped_secret

        value = get_scoped_secret(name, default)
    except ImportError:
        value = os.getenv(name, default)
    return default if value is None else str(value)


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


KINDS = ("image", "file", "sticker", "voice")
MAX_MEDIA_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class MediaOptions:
    receive: tuple[str, ...] = ()
    send: tuple[str, ...] = ()
    groups: bool = False
    tts: bool = False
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
        check(
            type(raw) is dict
            and raw.keys() <= {"receive", "send", "groups", "tts", "max_bytes", "library"},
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
            and (not cfg.tts or "voice" in cfg.send),
            "TTS requires voice sending",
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
    token_value: str | None = field(default=None, repr=False)

    @classmethod
    def from_mapping(cls, directory, raw, *, token=None):
        directory = Path(directory)
        private_dir(directory)
        required = {"account", "owner", "url"}
        check(
            type(raw) is dict
            and required
            <= raw.keys()
            <= required | {"groups", "poll_seconds", "max_age_seconds", "media"},
            "missing or unknown configuration fields",
        )
        data = dict(raw)
        data.setdefault("groups", {})
        data["poll_seconds"] = _parse_int(data.get("poll_seconds", 2), "poll_seconds", 1, 60)
        data["max_age_seconds"] = _parse_int(
            data.get("max_age_seconds", 300), "max_age_seconds", 1, 3600
        )
        data["media"] = MediaOptions.parse(data.get("media", {}))
        cfg = cls(directory, **data, token_value=token)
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
    def from_platform_config(cls, config, *, directory=None):
        extra = getattr(config, "extra", None) or {}
        check(type(extra) is dict, "invalid platform extra configuration")
        raw = {
            "url": get_scoped_env(ENV_URL, "").strip() or extra.get("url") or DEFAULT_URL,
            "account": get_scoped_env(ENV_ACCOUNT, "").strip() or extra.get("account", ""),
            "owner": get_scoped_env(ENV_OWNER, "").strip() or extra.get("owner", ""),
            "groups": extra.get("groups", {}),
            "media": extra.get("media", {}),
        }
        env_poll = get_scoped_env(ENV_POLL_SECONDS, "").strip()
        if env_poll:
            raw["poll_seconds"] = env_poll
        elif "poll_seconds" in extra:
            raw["poll_seconds"] = extra["poll_seconds"]
        env_age = get_scoped_env(ENV_MAX_AGE_SECONDS, "").strip()
        if env_age:
            raw["max_age_seconds"] = env_age
        elif "max_age_seconds" in extra:
            raw["max_age_seconds"] = extra["max_age_seconds"]
        target = ensure_private_dir(directory) if directory is not None else default_state_dir()
        return cls.from_mapping(target, raw)

    def token(self):
        raw = self.token_value if self.token_value is not None else get_scoped_env(ENV_TOKEN, "")
        return parse_token(raw)
