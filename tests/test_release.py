"""Exercise the release script without a network, credentials or a real checkout."""

import importlib.util
import json
import tempfile
import unittest
import zipfile
from contextlib import chdir
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release", ROOT / "scripts" / "release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
git = release.git


class TestRelease(unittest.TestCase):
    def test_channels(self):
        for base, distance, expected in [
            ("0.2.0a2", 0, ("0.2.0a2", "v0.2.0-alpha.2")),
            ("0.2.0b1", 2, ("0.2.0b3", "v0.2.0-beta.3")),
            ("0.2.0rc1", 1, ("0.2.0rc2", "v0.2.0-rc.2")),
            ("1.0.0", 3, ("1.0.3", "v1.0.3")),
        ]:
            self.assertEqual(release.version_pair(base, distance), expected)
        for invalid in ("v1.0", "1.0.0a", "1.0.0+local", "1.0.0rc00"):
            with self.assertRaises(ValueError):
                release.version_pair(invalid, 0)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(chdir(tmp.name))
        git("init", "-q", "-b", "main")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        git("config", "commit.gpgsign", "false")

    def commit(self):
        git("add", ".")
        git("commit", "-qm", "test", "--allow-empty")
        return git("rev-parse", "HEAD")

    def test_first_parent_and_reset(self):
        project = Path("pyproject.toml")
        project.write_text('[project]\nversion = "0.2.0a2"\n')
        anchor = self.commit()
        git("switch", "-qc", "topic")
        self.commit()
        project.write_text(project.read_text() + 'description = "test"\n')
        self.commit()
        git("switch", "-q", "main")
        git("merge", "-q", "--no-ff", "topic", "-m", "merge")
        self.assertEqual(release.plan(git("rev-parse", "HEAD"))[2], "v0.2.0-alpha.3")
        sha = self.commit()
        self.assertEqual(release.plan(sha)[2], "v0.2.0-alpha.4")
        self.assertEqual(release.plan(sha)[2], "v0.2.0-alpha.4")
        with self.assertRaises(ValueError):
            release.plan(anchor)
        git("switch", "-qc", "stable")
        project.write_text('[project]\nversion = "1.0.0"\n')
        self.commit()
        git("switch", "-q", "main")
        git("merge", "-q", "--no-ff", "stable", "-m", "promote")
        self.assertEqual(release.plan(git("rev-parse", "HEAD"))[2], "v1.0.0")

    def test_archive_only_contains_versioned_tracked_files(self):
        names = [
            "pyproject.toml",
            "README.md",
            "catalog/wechat-native.yaml",
            "hermes_wechat/plugin.yaml",
        ]
        for name in names:
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / path).read_bytes())
        Path(".gitignore").write_text(".env\n")
        self.commit()
        sha = self.commit()
        Path(".env").write_text("sample")
        work = Path("work")
        release.prepare(sha, work)
        meta = json.loads((work / "assets/validation.json").read_text())
        base, version, tag = release.plan(sha)
        self.assertNotEqual(base, version)
        self.assertEqual((meta["version"], meta["tag"], meta["revision"]), (version, tag, sha))
        with zipfile.ZipFile(next((work / "assets").glob("*.zip"))) as archive:
            self.assertEqual(
                {p.split("/", 1)[1] for p in archive.namelist()}, set(names) | {".gitignore"}
            )
            old_tag = release.version_pair(base, 0)[1]
            for name in names:
                staged = archive.read(f"{release.PROJECT}-{version}/{name}")
                self.assertEqual(staged, (work / "source" / name).read_bytes())
                self.assertTrue(version in staged.decode() or tag in staged.decode(), name)
                self.assertTrue(base in Path(name).read_text() or old_tag in Path(name).read_text())
        git("add", "--force", ".env")
        with self.assertRaises(ValueError):
            release.prepare(sha, Path("blocked"))
