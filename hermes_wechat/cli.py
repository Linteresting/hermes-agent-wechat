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
from .config import BridgeError, Settings, check, private_dir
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


def init(path, args):
    check(not path.exists() and not path.is_symlink(), "bridge.json exists; edit it explicitly")
    token = args.token_file or input("Absolute Native token file path (not the token): ").strip()
    raw = dict(
        account=args.account or input("Native account ID: ").strip(),
        owner=args.owner or input("Owner's direct thread ID: ").strip(),
        url=args.url,
        token_file=token,
        groups={},
        poll_seconds=2,
        max_age_seconds=300,
    )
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
            restored = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False).encode()
        print(f"Remove {dest} and settings from {config}. Keep bridge credentials and ledger.")
        if apply:
            check(old == config.read_bytes(), "config changed during uninstall")
            write(config, restored)
            shutil.rmtree(dest)
            stamp.unlink()
            backup.unlink()
    print("Applied." if apply else "Dry run. Use --apply to write.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="hermes-wechat")
    parser.add_argument(
        "--home", type=Path, required=True, help="dedicated Hermes profile directory"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("init")
    create.add_argument("--account")
    create.add_argument("--owner")
    create.add_argument("--url", default="http://127.0.0.1:6174")
    create.add_argument("--token-file")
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
        if args.command == "init":
            init(path, args)
        elif args.command == "status":
            private_dir(path.parent)
            print(json.dumps(summary(path.parent / "state.db")))
        elif args.command == "doctor":
            api = Native(Settings.load(path))
            api.identity()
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
            for room in api.cfg.groups:
                group = api.thread(room)
                check(
                    group
                    and group.get("peerId") == group.get("id") == room
                    and group.get("accountId") == api.cfg.account
                    and group.get("kind") == "group"
                    and not group.get("deleted"),
                    "configured group thread not found",
                )
            info = summary(path.parent / "state.db")
            if "cursor" in info:
                check(newest >= info["cursor"], "Native cursor moved backwards")
                api.page(info["cursor"])
            print(
                f"Native online, owner thread verified, newest cursor {newest}. No send attempted."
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
