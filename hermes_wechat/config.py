"""Private configuration for a single Native account and an explicit sender list."""

import ipaddress
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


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


def read_private(path, limit=65536):
    check(path.is_absolute() and path.resolve() == path, "invalid private path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        check(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o077
            and info.st_nlink == 1
            and info.st_size <= limit,
            "expected a private regular file (0600)",
        )
        data = os.read(fd, limit + 1)
        check(len(data) == info.st_size, "private file changed during read")
        return data.decode("utf-8")
    finally:
        os.close(fd)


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


@dataclass(frozen=True)
class Settings:
    directory: Path
    url: str
    token_file: Path
    account: str
    owner: str
    groups: dict
    poll_seconds: int = 2
    max_age_seconds: int = 300

    @classmethod
    def load(cls, path):
        path = Path(path)
        private_dir(path.parent)
        raw = json.loads(read_private(path), object_pairs_hook=unique)
        required = {"account", "owner", "url", "token_file"}
        check(
            type(raw) is dict
            and required <= raw.keys() <= required | {"groups", "poll_seconds", "max_age_seconds"},
            "missing or unknown configuration fields",
        )
        check(type(raw["token_file"]) is str, "token_file must be a path")
        raw["token_file"] = Path(raw["token_file"])
        raw.setdefault("groups", {})
        cfg = cls(path.parent, **raw)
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
        check(
            type(cfg.poll_seconds) is int and 1 <= cfg.poll_seconds <= 60,
            "poll_seconds must be 1..60",
        )
        check(
            type(cfg.max_age_seconds) is int and 1 <= cfg.max_age_seconds <= 3600,
            "max_age_seconds must be 1..3600",
        )
        return cfg

    def token(self):
        token = read_private(self.token_file, 4096).strip()
        check(re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,2}", token), "invalid Native token format")
        return token
