"""Build a versioned source archive from a single main revision, without changing it."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tomllib
import zipfile
from pathlib import Path

PROJECT = "hermes-agent-wechat"
CHANNELS = {"a": "alpha", "b": "beta", "rc": "rc"}


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def version_pair(base, distance):
    """One number per first-parent commit. No shared counter, clock or last-release race."""
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:(a|b|rc)(0|[1-9]\d*))?", base)
    if not match or distance < 0:
        raise ValueError("Use X.Y.Z or X.Y.ZaN / bN / rcN")
    major, minor, patch, phase, number = match.groups()
    if phase:
        n = int(number) + distance
        prefix = f"{major}.{minor}.{patch}"
        return f"{prefix}{phase}{n}", f"v{prefix}-{CHANNELS[phase]}.{n}"
    version = f"{major}.{minor}.{int(patch) + distance}"
    return version, "v" + version


def plan(sha):
    if sha != git("rev-parse", "HEAD") or git("rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("Full checkout of the triggering commit required")
    base = tomllib.loads(git("show", f"{sha}:pyproject.toml"))["project"]["version"]
    anchor = git(
        "log",
        "-1",
        "--first-parent",
        "--format=%H",
        "-G",
        "^version *=",
        sha,
        "--",
        "pyproject.toml",
    )
    if not anchor:
        raise ValueError("No version anchor found")
    distance = int(git("rev-list", "--count", "--first-parent", f"{anchor}..{sha}"))
    version, tag = version_pair(base, distance)
    return base, version, tag


def stamp(files, base, version, tag):
    """Only the staged version strings change. Fail on a stale or ambiguous template."""
    old_tag = version_pair(base, 0)[1]
    changes = {
        "pyproject.toml": [(f'version = "{base}"', f'version = "{version}"')],
        "hermes_wechat/plugin.yaml": [(f"version: {base}\n", f"version: {version}\n")],
        "hermes_wechat/cli.py": [(f'%(prog)s {base}"', f'%(prog)s {version}"')],
        "README.md": [(f"**{old_tag} ", f"**{tag} "), (f"-{base}-py3-", f"-{version}-py3-")],
    }
    for filename, replacements in changes.items():
        text = files[filename].decode()
        for old, new in replacements:
            if text.count(old) != 1:
                raise ValueError(f"Inconsistent version template in {filename}")
            text = text.replace(old, new, 1)
        files[filename] = text.encode()


def prepare(sha, work):
    base, version, tag = plan(sha)
    if git("ls-files", "--cached", "--ignored", "--exclude-standard"):
        raise ValueError("Refusing to package tracked files matching ignore rules")
    work.mkdir(parents=True, exist_ok=False)
    root = work / "source"
    assets = work / "assets"
    assets.mkdir()
    raw = work / "tracked.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(raw), sha], check=True)
    with zipfile.ZipFile(raw) as archive:
        timestamp = archive.infolist()[0].date_time
        files = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    stamp(files, base, version, tag)
    prefix = f"{PROJECT}-{version}"
    with zipfile.ZipFile(assets / f"{prefix}-source.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            info = zipfile.ZipInfo(f"{prefix}/{name}", timestamp)
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    metadata = {
        "revision": sha,
        "version": version,
        "tag": tag,
        "checks": ["Python 3.11", "Python 3.14", "Docker Compose"],
        "scope": "Offline tests and image build only. No live WeChat or external model tests.",
    }
    (assets / "validation.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(f"Prepared {tag} for {sha}")


def finish(work):
    assets = work / "assets"
    version = json.loads((assets / "validation.json").read_text())["version"]
    wheel = f"hermes_agent_wechat-{version}-py3-none-any.whl"
    shutil.copyfile(work / "source" / "dist" / wheel, assets / wheel)
    if {p.name for p in assets.iterdir()} != {
        wheel,
        f"{PROJECT}-{version}-source.zip",
        "validation.json",
    }:
        raise ValueError("Unexpected release files")
    lines = [
        f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n"
        for f in sorted(assets.iterdir())
    ]
    (assets / "SHA256SUMS").write_text("".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("--sha")
    args = parser.parse_args()
    if args.sha:
        prepare(args.sha, args.work)
    else:
        finish(args.work)
