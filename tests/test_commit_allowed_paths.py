"""Exercise the outside commit step only in disposable repositories."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "commit_allowed_paths.py"


class CommitTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        for role in ("AUTHOR", "COMMITTER"):
            self.env[f"GIT_{role}_NAME"] = "Fixture"
            self.env[f"GIT_{role}_EMAIL"] = "fixture@example.invalid"
        self.git("init", "-q")
        self.file = self.root / "item"
        self.file.write_text("before")
        (self.root / "other").write_text("keep")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.file.write_text("after")

    def git(self, *args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env)

    def invoke(self, *paths: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "-m", "update", "--", "item", *paths],
            cwd=self.root, env=self.env, capture_output=True, text=True,
        )

    def refused(self, reason: str, *paths: str) -> None:
        result = self.invoke(*paths)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_exact_files_and_new_parent(self) -> None:
        name = "-new *\nfile"
        (self.root / name).write_text("new")
        self.env["GIT_TRACE"] = "1"
        result = self.invoke(name, "unused")
        self.assertNotIn("git push", result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD^"), self.base)
        self.assertEqual(self.git("diff", "--name-only", "-z", "HEAD^"), b"-new *\nfile\0item\0")
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_untracked_nested(self) -> None:
        (self.root / "dir").mkdir()
        (self.root / "dir/extra").touch()
        self.refused("dir/extra", "dir")
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_staged_extra(self) -> None:
        (self.root / "other").write_text("extra")
        self.git("add", "other")
        self.refused("other")

    def test_deleted(self) -> None:
        (self.root / "other").unlink()
        self.refused("other", "other")

    def test_assume_unchanged_deletion(self) -> None:
        self.git("update-index", "--assume-unchanged", "other")
        (self.root / "other").unlink()
        self.assertEqual(self.git("status", "--porcelain"), b" M item\n")
        self.refused("other")
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_skip_worktree_deletion(self) -> None:
        self.git("update-index", "--skip-worktree", "other")
        (self.root / "other").unlink()
        self.refused("other", "other")

    def test_assume_unchanged_symlink(self) -> None:
        self.git("update-index", "--assume-unchanged", "other")
        other = self.root / "other"
        other.unlink()
        other.symlink_to("item")
        self.assertEqual(self.git("status", "--porcelain"), b" M item\n")
        self.refused("other")
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_skip_worktree_symlink(self) -> None:
        self.git("update-index", "--skip-worktree", "other")
        other = self.root / "other"
        other.unlink()
        other.symlink_to("item")
        self.refused("other", "other")
        self.assertEqual(self.git("diff", "--cached"), b"")

    def test_assume_unchanged_edit(self) -> None:
        self.git("update-index", "--assume-unchanged", "other")
        (self.root / "other").write_text("edit")
        self.refused("other")

    def test_unchanged_flagged_file(self) -> None:
        self.git("update-index", "--assume-unchanged", "other")
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("diff", "--name-only", "HEAD^"), b"item\n")

    def test_renamed(self) -> None:
        self.git("mv", "other", "moved")
        self.refused("other", "other", "moved")

    def test_link(self) -> None:
        (self.root / "link").symlink_to("item")
        self.refused("link", "link")

    def test_staged_link(self) -> None:
        (self.root / "link").symlink_to("item")
        self.git("add", "link")
        self.refused("link", "link")

    def test_clean(self) -> None:
        self.file.write_text("before")
        self.refused("nothing to commit")

    def test_hook_veto(self) -> None:
        (self.root / ".git/hooks/pre-commit").symlink_to("/usr/bin/false")
        self.refused("non-zero exit status")
