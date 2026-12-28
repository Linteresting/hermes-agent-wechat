"""Entrypoint for a dedicated Compose volume, never a host Hermes profile."""

import argparse
import fcntl
import ipaddress
import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

import hermes_wechat
from hermes_wechat.commands import check_friends
from hermes_wechat.config import (
    ENV_OUTBOX,
    ENV_TOKEN,
    BridgeError,
    Settings,
    check,
    ensure_private_dir,
    private_dir,
    unique,
)
from hermes_wechat.ledger import summary
from hermes_wechat.media import check_library
from hermes_wechat.native import Native

HOME = Path("/data/user")
PROFILE = HOME / "profile"
STATE = PROFILE / "plugin-data" / "wechat-native"
SECRETS = Path("/run/secrets")
RUN = Path("/tmp/bridge")
LEDGER = STATE / "state.db"


def read_private(path, limit=65536):
    path = Path(path)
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


def model_config(value):
    check(
        type(value) is dict and value.keys() == {"name", "base_url"},
        "model must have name and base_url",
    )
    name, base = value["name"], value["base_url"]
    check(
        type(name) is str
        and 0 < len(name) <= 200
        and name != "REPLACE_MODEL"
        and not any(c.isspace() or ord(c) < 32 for c in name),
        "set model.name",
    )
    check(
        type(base) is str and not any(c.isspace() or ord(c) < 32 for c in base), "invalid model URL"
    )
    parsed = urlsplit(base)
    try:
        local = ipaddress.ip_address(parsed.hostname or "").is_loopback
    except ValueError:
        local = False
    check(
        parsed.hostname
        and parsed.username is None
        and not parsed.query
        and not parsed.fragment
        and parsed.port != 0
        and (parsed.scheme == "https" or (parsed.scheme == "http" and local)),
        "model.base_url requires HTTPS or numeric loopback HTTP",
    )
    return {
        "provider": "custom",
        "default": name,
        "base_url": base.rstrip("/"),
        "api_mode": "chat_completions",
    }


def read_token(text):
    if text.startswith("{"):
        # wx tokens create --json returns a token and non-secret grant metadata.
        payload = json.loads(text, object_pairs_hook=unique)
        check(type(payload) is dict, "invalid token response")
        text = payload.get("token")
    check(type(text) is str and text.strip(), "configure local/native.token")
    return text.strip()


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data.encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def prepare(folder, lookup=False):
    raw = json.loads(read_private(SECRETS / "bridge.json"), object_pairs_hook=unique)
    check(type(raw) is dict and "token_file" not in raw, "invalid bridge.json")
    model = raw.pop("model", None)
    # Existing Compose installations keep typing off unless explicitly enabled.
    reply = raw.setdefault("reply", {})
    if isinstance(reply, dict):
        reply.setdefault("typing_indicator", False)
    if lookup:
        raw.update(owner="directory-query", groups={})
    else:
        check(raw.get("owner") != "REPLACE_OWNER", "set owner to the exact direct chat ID")
        model = model_config(model)
    token = read_token(read_private(SECRETS / "native.token", 4096).strip())
    cfg = Settings.from_mapping(folder, raw, token=token, outbox=os.environ.get(ENV_OUTBOX))
    cfg.token()
    return cfg, model


def validate(api):
    api.permissions()
    own = api.identity()
    _, head = api.page()
    cfg = api.cfg
    check_library(cfg)
    info = summary(LEDGER, scope=(cfg.account, own, cfg.owner))
    if "cursor" in info:
        check(head >= info["cursor"], "Native log moved backwards")
        api.page(info["cursor"])
    check_friends(api, own)
    for chat in [cfg.owner, *cfg.groups]:
        thread = api.thread(chat)
        check(
            thread
            and thread.get("accountId") == cfg.account
            and thread.get("id") == thread.get("peerId") == chat
            and not thread.get("deleted")
            and thread.get("kind") == ("direct" if chat == cfg.owner else "group"),
            "owner or group thread not found; verify IDs and sync Native",
        )
        for member in cfg.groups.get(chat, []):
            check(member != own and api.member(chat, member), "unconfirmed group member")
    print(
        f"Native online. Owner, {len(cfg.friends)} friend(s) and {len(cfg.groups)} group(s) "
        "verified. No send attempted."
    )


def _platform_extra(cfg):
    return {
        "url": cfg.url,
        "account": cfg.account,
        "owner": cfg.owner,
        "groups": cfg.groups,
        "friends": list(cfg.friends),
        "friend_policy": asdict(cfg.friend_policy),
        "group_context": asdict(cfg.group_context),
        "reply": asdict(cfg.reply),
        "max_concurrent_turns": cfg.max_concurrent_turns,
        "allow_from": [cfg.owner, *cfg.friends],
        "group_allow_from": sorted({u for members in cfg.groups.values() for u in members}),
        "poll_seconds": cfg.poll_seconds,
        "max_age_seconds": cfg.max_age_seconds,
        "media": {
            "receive": list(cfg.media.receive),
            "send": list(cfg.media.send),
            "groups": cfg.media.groups,
            "tts": cfg.media.tts,
            "auto_voice_reply": cfg.media.auto_voice_reply,
            "max_bytes": cfg.media.max_bytes,
            "library": cfg.media.library,
        },
        "proactive": {
            "enabled": cfg.proactive.enabled,
            "max_per_hour": cfg.proactive.max_per_hour,
            "max_per_day": cfg.proactive.max_per_day,
        },
    }


def configure(cfg, model):
    # Only disposable generated configuration is updated. State survives image upgrades.
    for directory in (HOME, PROFILE, PROFILE / "plugins", STATE):
        ensure_private_dir(directory)
    marker = PROFILE / ".managed-by-hermes-agent-wechat"
    if not marker.exists():
        check(
            not (PROFILE / "config.yaml").exists()
            and not (PROFILE / "plugins" / "wechat-native").exists(),
            "refusing an unmanaged Hermes profile",
        )
        write(marker, "1")
    check(read_private(marker) == "1", "unsupported managed profile")
    fd = os.open(STATE / "consumer.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plugin = PROFILE / "plugins" / "wechat-native"
        with tempfile.TemporaryDirectory(dir=plugin.parent) as tmp:
            stage = Path(tmp) / "wechat-native"
            shutil.copytree(Path(hermes_wechat.__file__).parent, stage)
            if plugin.exists():
                check(plugin.is_dir() and not plugin.is_symlink(), "unsafe managed plugin")
                plugin.rename(Path(tmp) / "previous")
            stage.rename(plugin)
        RUN.mkdir(mode=0o700, exist_ok=True)
        private_dir(RUN)
        profile = dict(
            model=model,
            updates={"check": False},
            memory={"memory_enabled": False, "user_profile_enabled": False},
            auxiliary={"title_generation": {"enabled": False}},
            plugins={"enabled": ["wechat-native"]},
            platform_toolsets={"wechat_native": ["no_mcp"]},
            platforms={
                "wechat_native": dict(
                    enabled=True,
                    typing_indicator=cfg.reply.typing_indicator,
                    gateway_restart_notification=False,
                    extra=_platform_extra(cfg),
                )
            },
        )
        if "image" in cfg.media.receive or "sticker" in cfg.media.receive:
            profile["model"]["supports_vision"] = True
            profile["agent"] = {"image_input_mode": "native"}
        # Audio always uses the explicitly configured provider origin.
        if "voice" in cfg.media.receive:
            profile["stt"] = {
                "enabled": True,
                "provider": "openai",
                "openai": {"base_url": model["base_url"], "model": "whisper-1"},
            }
        if cfg.media.tts:
            profile["tts"] = {
                "provider": "openai",
                "openai": {"base_url": model["base_url"], "model": "tts-1", "voice": "alloy"},
            }
        write(PROFILE / "config.yaml", json.dumps(profile))
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "doctor", "lookup", "health", "status"))
    parser.add_argument("--search")
    parser.add_argument("--kind", choices=("direct", "group"), default="direct")
    parser.add_argument("--room")
    args = parser.parse_args()
    os.umask(0o077)
    check(os.geteuid() != 0, "use a non-root BRIDGE_UID")
    if args.command in ("health", "status"):
        report = summary(LEDGER)
        if args.command == "status":
            print(json.dumps(report))
            return
        state = json.loads((PROFILE / "gateway_state.json").read_text())
        adapter = state.get("platforms", {}).get("wechat_native", {})
        check(
            state.get("gateway_state") == "running"
            and adapter.get("state") == "connected"
            and state.get("pid") == adapter.get("writer_pid")
            and state["pid"] == int((RUN / "pid").read_text())
            and report.get("status") in ("running", "processing")
            and 0 <= report["heartbeat_age"] < (330 if report["status"] == "processing" else 130),
            "gateway or bridge not ready",
        )
        os.kill(state["pid"], 0)
        return
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        cfg, model = prepare(folder, lookup=args.command == "lookup")
        api = Native(cfg)
        if args.command == "lookup":
            check(args.search, "lookup requires --search")
            api.permissions(directory=True)
            print(json.dumps(api.lookup(args.search, args.kind, args.room), ensure_ascii=False))
            return
        key = read_private(SECRETS / "model.key", 8192).strip()
        check(
            key and key.isascii() and not any(c.isspace() or ord(c) < 32 for c in key),
            "configure local/model.key",
        )
        validate(api)
        if args.command == "doctor":
            print("Model settings present. Model connectivity has not been tested.")
            return
        configure(cfg, model)
        write(RUN / "pid", str(os.getpid()))
        os.environ.update(
            OPENAI_API_KEY=key,
            OPENAI_BASE_URL=model["base_url"],
            **{ENV_TOKEN: cfg.token()},
        )
    os.execv("/opt/hermes/.venv/bin/hermes", ["hermes", "gateway", "run"])


if __name__ == "__main__":
    try:
        main()
    except BridgeError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        sys.exit(
            f"Check local files, private permissions, UID and configuration ({type(exc).__name__})"
        )
