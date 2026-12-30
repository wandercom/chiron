"""Black-box checks for docs/INTEGRATED-CHECK.md and the two ticket regressions.

Use real local branches and unittest callbacks. Plain text examples exercise
the documented wrapper interface independently of installed test runners.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent, indent

CHECKER = Path(__file__).resolve().parents[1] / "harness" / "integrated_check.py"
PYTHON = sys.executable
CODES = {"passed": 0, "failed": 1, "conflict": 2, "zero_tests": 3, "unknown_count": 4, "error": 5}


def suite(methods, *options):
    source = "import unittest\nclass Cases(unittest.TestCase):\n"
    source += indent(dedent(methods), "    ") + "\nunittest.main()"
    return [PYTHON, "-B", "-c", source, *options]


def summary(output, code):
    return [PYTHON, "-c", f"print({output!r}); raise SystemExit({code})"]


class IntegratedCheck(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.root = Path(space.name).resolve()
        self.repo = self.root / "local repo"
        self.tmp = self.root / "scratch"
        self.repo.mkdir()
        self.tmp.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "TMPDIR": str(self.tmp),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }
        self.git("init", "-q", "-b", "main")
        self.commit("shared", "original")
        self.git("branch", "topic")
        self.base = self.commit("left", "base")
        self.git("checkout", "-q", "topic")
        self.head = self.commit("right", "head")
        # Independent tree oracle: stage the union directly, without a merge.
        self.git("checkout", "main", "--", "left")
        self.tree = self.git("write-tree")
        self.git("restore", "--source=HEAD", "--staged", "--worktree", "left")

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, env=self.env, text=True, timeout=15
        ).strip()

    def commit(self, name, contents):
        (self.repo / name).write_text(contents)
        self.git("add", name)
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")

    def check_report(self, command, status, count, exit_code, *, head="topic"):
        refs = self.git("show-ref")
        files = self.git("status", "--porcelain", "--untracked-files=all")
        result = subprocess.run(
            [PYTHON, "-B", str(CHECKER), str(self.repo), "main", head, "--", *command],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual(set(self.root.iterdir()), {self.repo, self.tmp})
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), files)
        self.assertEqual(result.returncode, CODES[status], (result.stdout, result.stderr))
        self.assertTrue(result.stdout.strip(), result.stderr)
        report = json.loads(result.stdout)
        self.assertIsInstance(report, dict)
        expected = dict(
            base=self.base, head=self.head, merged_tree=self.tree, command=command,
            count=count, exit_code=exit_code, status=status,
        )
        for key, value in expected.items():
            self.assertIn(key, report)
            self.assertIs(type(report[key]), type(value), key)
            self.assertEqual(report[key], value, (key, result.stderr))
        return report, result.stderr

    def test_command_sees_detached_union_before_its_own_edits(self):
        (self.repo / "right").write_text("dirty")
        (self.repo / "extra").touch()
        probe = dedent("""
            import os, subprocess, sys
            from pathlib import Path
            def git(*args):
                return subprocess.check_output(
                    ["git", *args], env={"PATH": os.environ["PATH"]}, text=True
                ).strip()
            source, base, tree, arg = sys.argv[1:]
            assert arg == "two words"
            assert Path.cwd() != Path(source)
            assert git("rev-parse", "HEAD") == base
            assert git("rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
            assert git("write-tree") == tree
            assert not git("remote")
            assert Path("left").read_text() == "base"
            assert Path("right").read_text() == "head"
            assert not Path("extra").exists()
            assert not git("ls-files", "--others")
            for obj in Path(".git/objects").glob("??/*"):
                original = Path(source) / obj
                assert not original.exists() or not original.samefile(obj)
            import sitecustomize
            observer = Path(sitecustomize.__file__).resolve()
            assert Path.cwd() not in observer.parents
            print("observer=", observer, sep="")
            print("clone=", Path.cwd(), sep="")
            Path("left").write_text("changed")
            git("add", "left")
            print("probe diagnostic", file=sys.stderr)
            print("7 passed")
        """)
        command = [PYTHON, "-B", "-c", probe, str(self.repo), self.base, self.tree, "two words"]
        _, diagnostics = self.check_report(command, "passed", 7, 0, head=self.head)
        self.assertIn("probe diagnostic", diagnostics)
        self.assertIn("7 passed", diagnostics)
        for label in ("clone=", "observer="):
            self.assertIn(label, diagnostics)
            path = Path(diagnostics.split(label, 1)[1].splitlines()[0])
            self.assertTrue(path.is_absolute())
            self.assertFalse(path.exists())
        self.assertEqual((self.repo / "right").read_text(), "dirty")

    def test_unresolved_merge_never_runs_command(self):
        self.head = self.commit("shared", "topic edit")
        self.git("checkout", "-q", "main")
        self.base = self.commit("shared", "main edit")
        self.tree = None
        marker = self.root / "ran"
        command = [PYTHON, "-c", f"open({str(marker)!r}, 'w').close()"]
        _, diagnostics = self.check_report(command, "conflict", None, None)
        self.assertFalse(marker.exists())
        self.assertTrue(diagnostics.strip())

    def test_unknown_revision_has_no_tree_or_execution(self):
        self.head = self.tree = None
        _, diagnostics = self.check_report(summary("1 passed", 0), "error", None, None,
                                           head="missing")
        self.assertTrue(diagnostics.strip())

    def test_launch_error_retains_merged_tree(self):
        _, diagnostics = self.check_report(["./absent-command"], "error", None, None)
        self.assertTrue(diagnostics.strip())

    def test_class_fixture_error(self):
        """Regression: a broken fixture must never look like empty discovery."""
        command = suite("""
            @classmethod
            def setUpClass(cls):
                raise RuntimeError("fixture broke")
            def test_blocked(self):
                pass
        """)
        # Different unittest releases return different codes for the same error.
        native = subprocess.run(
            command, cwd=self.repo, env=self.env, capture_output=True, timeout=15, check=False
        )
        self.assertIn(native.returncode, (1, 5))
        report, diagnostics = self.check_report(command, "failed", 0, 1)
        self.assertIn("fixture broke", diagnostics)
        self.assertIn("FAILED (errors=1)", diagnostics)
        if native.returncode == 5:
            self.assertEqual(report["raw_exit_code"], 5)

    def test_explicit_zero_run_errors_normalize_five_on_any_python(self):
        output = "Ran 0 tests in 0.001s\n\nFAILED (errors=2)\nlog line 57"
        report, diagnostics = self.check_report(summary(output, 5), "failed", 0, 1)
        self.assertEqual(report["raw_exit_code"], 5)
        self.assertIn("log line 57", diagnostics)

    def test_empty_discovery_preserves_process_exit(self):
        command = suite("pass")
        native = subprocess.run(
            command, cwd=self.repo, env=self.env, capture_output=True, timeout=15, check=False
        )
        self.assertIn(native.returncode, (0, 5))
        self.check_report(command, "zero_tests", 0, native.returncode)

    def test_trailing_diagnostic_preserves_observed_count_and_clean_clone(self):
        source = dedent("""
            import os, subprocess, sys, unittest
            class Cases(unittest.TestCase):
                def test_parts(self):
                    with self.subTest(part=1):
                        self.skipTest("unused")
                    with self.subTest(part=2):
                        self.assertTrue(os.path.isfile("left"))
            try:
                unittest.main()
            finally:
                print("finished batch 84", file=sys.stderr)
                files = subprocess.check_output(
                    ["git", "ls-files", "--others"], env={"PATH": os.environ["PATH"]}
                )
                if files:
                    raise RuntimeError(files)
        """)
        _, diagnostics = self.check_report([PYTHON, "-B", "-c", source], "passed", 1, 0)
        self.assertIn("finished batch 84", diagnostics)

    def test_skipped_subtest_cannot_hide_enclosing_failure_or_error(self):
        """Regression: both outcomes execute the enclosing method once."""
        for outcome in ("self.fail('outer failure')", "raise ValueError('outer error')"):
            with self.subTest(outcome=outcome):
                command = suite(f"""
                    def test_outer(self):
                        with self.subTest(part=1):
                            self.skipTest("skip part")
                        {outcome}
                """, "-v")
                _, diagnostics = self.check_report(command, "failed", 1, 1)
                self.assertIn("skip part", diagnostics)
                self.assertIn("outer ", diagnostics)

    def test_only_skipped_subtests_count_zero(self):
        self.check_report(suite("""
            def test_parts(self):
                for i in range(2):
                    with self.subTest(i=i):
                        self.skipTest("unused")
        """), "zero_tests", 0, 0)

    def test_verbose_successes_beside_skip_count_once(self):
        self.check_report(suite("""
            def test_parts(self):
                for i in range(3):
                    with self.subTest(i=i):
                        if i == 1:
                            self.skipTest("unused")
                        self.assertGreaterEqual(i, 0)
            def test_skip(self):
                self.skipTest("whole method")
        """, "-v"), "passed", 1, 0)

    def test_multiple_failed_subtests_count_one_method(self):
        self.check_report(suite("""
            def test_parts(self):
                for i in range(3):
                    with self.subTest(i=i):
                        if i == 0:
                            self.skipTest("unused")
                        self.fail("failed part")
        """), "failed", 1, 1)

    def test_fixture_skip_does_not_cancel_completed_method(self):
        source = dedent("""
            import unittest
            class Blocked(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise unittest.SkipTest("fixture")
                def test_blocked(self):
                    pass
            class Active(unittest.TestCase):
                def test_live(self):
                    pass
            unittest.main()
        """)
        self.check_report([PYTHON, "-c", source], "passed", 1, 0)

    def test_without_observer_progress_proves_one_execution(self):
        command = suite("""
            def test_live(self):
                pass
            def test_parts(self):
                for i in range(2):
                    with self.subTest(i=i):
                        self.skipTest("unused")
        """)
        command.insert(1, "-S")
        self.check_report(command, "passed", 1, 0)

    def test_last_summary_excludes_skips_and_deselections(self):
        output = "91 passed\n=== 2 failed, 3 passed, 4 skipped, 6 deselected in 0.02s ===\nend 9"
        _, diagnostics = self.check_report(summary(output, 8), "failed", 5, 8)
        self.assertIn("end 9", diagnostics)

    def test_collection_error_does_not_invent_an_execution(self):
        self.check_report(summary("=== 1 error in 0.03s ===", 2), "failed", None, 2)

    def test_warning_only_exit_five_means_empty(self):
        self.check_report(summary("=== 2 warnings in 0.03s ===", 5), "zero_tests", 0, 5)

    def test_zero_count_only_excuses_zero_and_five(self):
        for code, status in [(0, "zero_tests"), (5, "zero_tests"), (7, "failed")]:
            with self.subTest(code=code):
                self.check_report(summary("0 passed", code), status, 0, code)

    def test_positive_count_cannot_excuse_exit_five(self):
        self.check_report(summary("2 passed", 5), "failed", 2, 5)

    def test_missing_summary_never_passes(self):
        for code, status in [(0, "unknown_count"), (9, "failed")]:
            with self.subTest(code=code):
                self.check_report(summary("processed 12 items", code), status, None, code)
