"""Opt-in, explicitly targeted installation. Never starts a Gateway or sends a message."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import yaml

from . import PLATFORM
from .config import KINDS, BridgeError, Settings, check, identifier, private_dir, read_private
from .ledger import summary
from .native import Native

NAME = "wechat-native"
FILES = (
    "__init__.py",
    "adapter.py",
    "config.py",
    "engine.py",
    "ledger.py",
    "native.py",
    "media.py",
    "plugin.yaml",
)


class ProfileLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep=deep)
        check(len(result) == len(node.value), "duplicate YAML keys in Hermes config")
        return result

    def compose_node(self, parent, index):
        check(not self.check_event(yaml.AliasEvent), "YAML aliases require manual integration")
        return super().compose_node(parent, index)


@contextmanager
def edit_lock(path):
    private_dir(path.parent)
    fd = os.open(path.parent / "consumer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BridgeError("stop this bridge before changing the installation") from None
        yield
    finally:
        os.close(fd)


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def manifest(folder):
    files = {}
    for path in folder.iterdir():
        if path.name == "__pycache__" and not path.is_symlink():
            continue
        check(path.is_file() and not path.is_symlink(), "unexpected plugin contents")
        files[path.name] = sha(path.read_bytes())
    return files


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


def init(path, args):
    check(not path.exists() and not path.is_symlink(), "bridge.json exists; edit it explicitly")
    token = args.token_file or input("Absolute Native token file path (not the token): ").strip()
    raw = dict(
        account=args.account or input("Native account ID: ").strip(),
        owner=args.owner or input("Owner's direct thread ID: ").strip(),
        url=args.url,
        token_file=token,
        groups=parse_groups(args.group),
        poll_seconds=2,
        max_age_seconds=300,
    )
    if args.receive or args.send or args.tts or args.group_media:
        raw["media"] = {
            "receive": args.receive or [],
            "send": args.send or [],
            "tts": args.tts,
            "groups": args.group_media,
        }
    path.parent.mkdir(mode=0o700, exist_ok=True)
    private_dir(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent) as draft:
        draft.write((json.dumps(raw, indent=2) + "\n").encode())
        draft.flush()
        Settings.load(Path(draft.name)).token()
        os.link(draft.name, path)
    print(f"Created {path}. Run doctor before installation.")


def config_section(path):
    return dict(
        enabled=True,
        typing_indicator=False,
        gateway_restart_notification=False,
        extra={"bridge_config": str(path)},
    )


def update(home, path, install, apply):
    config = home / "config.yaml"
    plugins = home / "plugins"
    dest = plugins / NAME
    stamp = path.parent / "installation.json"
    backup = path.parent / "config.before.yaml"
    check(config.is_file() and not config.is_symlink(), "expected an existing Hermes config.yaml")
    check(not plugins.is_symlink() and not dest.is_symlink(), "refusing symlink installation")
    old = config.read_bytes()
    doc = yaml.load(old, Loader=ProfileLoader)
    check(type(doc) is dict, "invalid Hermes configuration")
    if install:
        Settings.load(path).token()
        check(
            not dest.exists() and not stamp.exists() and not backup.exists(),
            "previous installation or backup found; inspect before installing",
        )
        enabled = doc.setdefault("plugins", {}).setdefault("enabled", [])
        platforms = doc.setdefault("platforms", {})
        toolsets = doc.setdefault("platform_toolsets", {})
        check(
            type(enabled) is list
            and NAME not in enabled
            and PLATFORM not in platforms
            and PLATFORM not in toolsets
            and "agent_wechat" not in platforms
            and not (plugins / "agent-wechat").exists(),
            "existing WeChat configuration detected",
        )
        check(NAME not in doc["plugins"].get("disabled", []), "plugin is explicitly disabled")
        enabled.append(NAME)
        platforms[PLATFORM] = config_section(path)
        toolsets[PLATFORM] = ["no_mcp"]
        new = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False).encode()
        check(yaml.safe_load(new) == doc, "configuration cannot round-trip")
        print(
            f"Install {dest}, enable {PLATFORM}, restrict tools, back up and reserialize {config}"
        )
        if apply:
            plugins.mkdir(mode=0o700, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=plugins) as tmp:
                stage = Path(tmp) / NAME
                stage.mkdir(mode=0o700)
                for name in FILES:
                    shutil.copyfile(Path(__file__).with_name(name), stage / name)
                receipt = dict(files=manifest(stage), before=sha(old), after=sha(new))
                check(old == config.read_bytes(), "config changed during install")
                write(backup, old)
                write(stamp, json.dumps(receipt).encode())
                try:
                    stage.rename(dest)
                    write(config, new)
                except BaseException:
                    if dest.is_dir() and manifest(dest) == receipt["files"]:
                        shutil.rmtree(dest)
                    raise
    else:
        private_dir(path.parent)
        receipt = json.loads(stamp.read_bytes())
        check(manifest(dest) == receipt["files"], "plugin files changed; inspect manually")
        restored = backup.read_bytes()
        check(sha(restored) == receipt["before"], "backup changed")
        if sha(old) != receipt["after"]:
            # Hermes can migrate config.yaml during startup. Preserve unrelated edits.
            check(
                doc["platforms"][PLATFORM] == config_section(path)
                and doc["platform_toolsets"][PLATFORM] == ["no_mcp"]
                and NAME in doc["plugins"]["enabled"],
                "managed settings changed; inspect manually",
            )
            del doc["platforms"][PLATFORM]
            del doc["platform_toolsets"][PLATFORM]
            doc["plugins"]["enabled"].remove(NAME)
            original = yaml.load(restored, Loader=ProfileLoader)
            if not doc["plugins"]["enabled"] and "enabled" not in original.get("plugins", {}):
                del doc["plugins"]["enabled"]
            for key in ("plugins", "platforms", "platform_toolsets"):
                if key not in original and not doc[key]:
                    del doc[key]
            if doc != original:
                restored = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False).encode()
                check(yaml.safe_load(restored) == doc, "configuration cannot round-trip")
        print(f"Remove {dest} and settings from {config}. Keep bridge credentials and ledger.")
        if apply:
            check(old == config.read_bytes(), "config changed during uninstall")
            write(config, restored)
            shutil.rmtree(dest)
            stamp.unlink()
            backup.unlink()
    print("Applied." if apply else "Dry run. Use --apply to write.")


def check_groups(api, own):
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


def set_groups(path, args):
    # Clearing access must work offline, even after a token has expired.
    previous = Settings.load(path)
    raw = read_private(path)
    data = json.loads(raw)
    data["groups"] = parse_groups(args.group or [])
    payload = (json.dumps(data, indent=2) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent) as draft:
        draft.write(payload)
        draft.flush()
        candidate = Settings.load(Path(draft.name))
    if candidate.groups:
        api = Native(candidate)
        api.permissions()
        check_groups(api, api.identity())
    print(
        f"Replace the full group allowlist: {len(previous.groups)} -> {len(candidate.groups)} groups."
    )
    if args.apply:
        with edit_lock(path):
            check(read_private(path) == raw, "settings changed during verification")
            write(path, payload)
        print("Saved. Start the selected Gateway to use these settings.")
    else:
        print("Dry run. Use --apply to write.")


def verify_installation(home, path):
    stamp = path.parent / "installation.json"
    dest = home / "plugins" / NAME
    config = home / "config.yaml"
    check(config.is_file() and not config.is_symlink(), "missing Hermes config.yaml")
    doc = yaml.load(config.read_bytes(), Loader=ProfileLoader)
    check(type(doc) is dict, "invalid Hermes config.yaml")
    if not stamp.exists():
        check(
            not dest.exists() and PLATFORM not in doc.get("platforms", {}),
            "unmanaged plugin or configuration detected",
        )
        return "not installed"
    check(
        dest.is_dir()
        and not dest.is_symlink()
        and manifest(dest) == json.loads(read_private(stamp))["files"],
        "installed plugin changed; inspect before restarting",
    )
    check(
        NAME in doc.get("plugins", {}).get("enabled", [])
        and NAME not in doc.get("plugins", {}).get("disabled", [])
        and doc.get("platforms", {}).get(PLATFORM) == config_section(path)
        and doc.get("platform_toolsets", {}).get(PLATFORM) == ["no_mcp"],
        "managed Hermes settings changed",
    )
    return "verified"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="hermes-wechat")
    parser.add_argument(
        "--home", type=Path, required=True, help="dedicated Hermes profile directory"
    )
    parser.add_argument("--version", action="version", version="%(prog)s 0.2.0a1")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("init")
    create.add_argument("--account")
    create.add_argument("--owner")
    create.add_argument(
        "--receive", nargs="+", choices=KINDS, help="enable receiving these media kinds"
    )
    create.add_argument("--send", nargs="+", choices=KINDS, help="enable sending these media kinds")
    create.add_argument(
        "--tts", action="store_true", help="allow explicitly requested voice synthesis"
    )
    create.add_argument(
        "--group-media", action="store_true", help="also allow media for authorized groups"
    )
    create.add_argument("--url", default="http://127.0.0.1:6174")
    create.add_argument("--token-file")
    create.add_argument(
        "--group",
        action="append",
        default=[],
        metavar="ROOM=MEMBER[,MEMBER]",
        help="allow these exact members in one group (repeat for more rooms)",
    )
    lookup = sub.add_parser("lookup", help="read names and IDs locally; never sends")
    lookup.add_argument("--account", required=True)
    lookup.add_argument("--url", default="http://127.0.0.1:6174")
    lookup.add_argument("--token-file", type=Path, required=True)
    lookup.add_argument("--search", required=True)
    mode = lookup.add_mutually_exclusive_group()
    mode.add_argument("--kind", choices=("direct", "group"), default="direct")
    mode.add_argument("--room", help="find members of this exact group")
    groups = sub.add_parser("groups", help="replace the entire group allowlist; preview by default")
    values = groups.add_mutually_exclusive_group(required=True)
    values.add_argument("--group", action="append", metavar="ROOM=MEMBER[,MEMBER]")
    values.add_argument("--clear", action="store_true", help="disable all groups")
    groups.add_argument("--apply", action="store_true")
    for name in ("install", "uninstall"):
        sub.add_parser(name).add_argument("--apply", action="store_true")
    sub.add_parser("doctor")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    try:
        home = args.home.expanduser().absolute()
        check(
            home.is_dir()
            and home.resolve() == home
            and home.stat().st_uid == os.geteuid()
            and not home.stat().st_mode & 0o022,
            "use a private Hermes home owned by this user",
        )
        path = home / NAME / "bridge.json"
        if args.command == "lookup":
            check(identifier(args.account), "invalid account ID")
            api = Native(Settings(path.parent, args.url, args.token_file, args.account, "", {}))
            api.permissions(directory=True)
            api.identity()
            print(json.dumps(api.lookup(args.search, args.kind, args.room), ensure_ascii=False))
        elif args.command == "init":
            init(path, args)
        elif args.command == "status":
            private_dir(path.parent)
            print(json.dumps(summary(path.parent / "state.db")))
        elif args.command == "groups":
            set_groups(path, args)
        elif args.command == "doctor":
            installation = verify_installation(home, path)
            api = Native(Settings.load(path))
            api.permissions()
            own = api.identity()
            _, newest = api.page()
            thread = api.thread(api.cfg.owner)
            check(
                thread
                and thread.get("peerId") == thread.get("id") == api.cfg.owner
                and thread.get("accountId") == api.cfg.account
                and thread.get("kind") == "direct"
                and not thread.get("deleted"),
                "owner's direct thread not found",
            )
            check_groups(api, own)
            from .media import check_library

            check_library(api.cfg)
            info = summary(path.parent / "state.db", scope=(api.cfg.account, own, api.cfg.owner))
            if "cursor" in info:
                check(newest >= info["cursor"], "Native cursor moved backwards")
                api.page(info["cursor"])
            print(
                f"Installation: {installation}. Native online, scoped token, owner verified, {len(api.cfg.groups)} group(s) verified, newest cursor {newest}. No send attempted."
            )
        else:
            if args.apply:
                with edit_lock(path):
                    update(home, path, args.command == "install", True)
            else:
                update(home, path, args.command == "install", False)
    except BridgeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        sqlite3.Error,
        yaml.YAMLError,
        EOFError,
    ) as exc:
        print(f"Check files, permissions and settings ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0
