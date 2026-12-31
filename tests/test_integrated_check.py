"""Black-box checks for docs/INTEGRATED-CHECK.md and ticket 274 regressions.

Use real local branches and unittest callbacks. Plain text examples exercise
the documented wrapper interface independently of installed test runners.
Each valid invocation must give the caller the right Git evidence, command
result and checker exit, even when the command cannot run (W8, W20).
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


def suite(methods, *options, no_site=False):
    # -S bypasses sitecustomize, so only the real runner's text is available.
    flags = ["-S"] if no_site else []
    source = "import unittest\nclass Cases(unittest.TestCase):\n"
    source += indent(dedent(methods), "    ") + "\nunittest.main()"
    return [PYTHON, "-B", *flags, "-c", source, *options]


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
            "GIT_AUTHOR_NAME": "fixture-author",
            "GIT_AUTHOR_EMAIL": "author@example.invalid",
            "GIT_COMMITTER_NAME": "fixture-committer",
            "GIT_COMMITTER_EMAIL": "committer@example.invalid",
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

    def invoke(self, *arguments, extra_env=None):
        # Decode the captured bytes independently of the locale given to Git.
        result = subprocess.run(
            [PYTHON, "-B", str(CHECKER), *arguments],
            cwd=self.root,
            env={**self.env, **(extra_env or {})},
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual(set(self.root.iterdir()), {self.repo, self.tmp})
        return result

    def check_report(
        self,
        command,
        status,
        count,
        exit_code,
        *,
        base="main",
        head="topic",
        repository=None,
        extra_env=None,
    ):
        refs = self.git("show-ref")
        status_args = ("status", "--porcelain", "--branch", "--untracked-files=all")
        checkout = self.git(*status_args)
        result = self.invoke(
            str(repository or self.repo), base, head, "--", *command, extra_env=extra_env
        )
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(self.git(*status_args), checkout)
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

    def test_help_and_missing_arguments_have_distinct_exits(self):
        for flag in ("-h", "--help"):
            with self.subTest(flag=flag):
                result = self.invoke(flag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage", (result.stdout + result.stderr).lower())
        # A usage error shares exit 2 with a conflict but has no JSON report.
        positions = (str(self.repo), "main", "topic")
        for args in ((), positions[:2], positions, (*positions, "--")):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("usage", result.stderr.lower())

    def test_command_sees_detached_union_before_its_own_edits(self):
        (self.repo / "right").write_text("dirty")
        (self.repo / "extra").touch()
        support = self.repo / "caller modules"
        support.mkdir()
        (support / "fixture_support.py").write_text('value = "caller"\n')
        probe = dedent("""
            import os, subprocess, sys
            from pathlib import Path
            def git(*args):
                return subprocess.check_output(
                    ["git", *args], env={"PATH": os.environ["PATH"]}, text=True, timeout=5
                ).strip()
            source, base, tree, *args = sys.argv[1:]
            assert args == ["two words", "", "$HOME", "*", "--help"]
            assert Path.cwd() != Path(source)
            assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"
            assert sys.dont_write_bytecode
            assert git("rev-parse", "HEAD") == base
            assert git("rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
            assert git("write-tree") == tree
            assert not git("remote")
            assert Path("left").read_text() == "base"
            assert Path("right").read_text() == "head"
            assert not Path("extra").exists()
            assert not git("ls-files", "--others")
            for obj in Path(".git/objects").glob("*/*"):
                original = Path(source) / obj
                assert not original.exists() or not original.samefile(obj)
            import fixture_support, sitecustomize
            assert fixture_support.value == "caller"
            observer = Path(sitecustomize.__file__).resolve()
            first = os.environ["PYTHONPATH"].split(os.pathsep)[0]
            assert Path(first).resolve() == observer.parent
            assert observer == Path.cwd().parent / "observer" / "sitecustomize.py"
            print("observer=", observer, sep="")
            print("clone=", Path.cwd(), sep="")
            Path("left").write_text("changed")
            git("add", "left")
            print("probe diagnostic", file=sys.stderr)
            print("7 passed")
        """)
        literal = ["two words", "", "$HOME", "*", "--help"]
        command = [PYTHON, "-c", probe, str(self.repo), self.base, self.tree, *literal]
        _, diagnostics = self.check_report(
            command, "passed", 7, 0, head=self.head, extra_env={"PYTHONPATH": str(support)}
        )
        self.assertIn("probe diagnostic", diagnostics)
        self.assertIn("7 passed", diagnostics)
        for label in ("clone=", "observer="):
            self.assertIn(label, diagnostics)
            path = Path(diagnostics.split(label, 1)[1].splitlines()[0])
            self.assertIn(self.tmp, path.resolve().parents)
            self.assertTrue(path.is_absolute())
            self.assertFalse(path.exists())
        self.assertEqual((self.repo / "right").read_text(), "dirty")

    def check_command_not_run(self, status, **revisions):
        # A null exit_code alone cannot prove the command had no side effects.
        marker = self.root / "ran"
        probe = "import sys\nfrom pathlib import Path\nPath(sys.argv[1]).touch()"
        command = [PYTHON, "-c", probe + "\nprint('unexpected', 'execution')", str(marker)]
        _, diagnostics = self.check_report(command, status, None, None, **revisions)
        self.assertFalse(marker.exists())
        self.assertTrue(diagnostics.strip())
        self.assertNotIn("unexpected execution", diagnostics)
        return diagnostics

    def test_unresolved_merge_never_runs_command(self):
        self.head = self.commit("shared", "topic edit")
        self.git("checkout", "-q", "main")
        self.base = self.commit("shared", "main edit")
        self.tree = None
        diagnostics = self.check_command_not_run("conflict")
        self.assertIn("CONFLICT", diagnostics)
        self.assertIn("shared", diagnostics)

    def test_conflict_preserves_filename_bytes_under_ascii_locale(self):
        """Regression W8. Decoding Git as ASCII must not turn a conflict into an error."""
        filename = "report-雪.txt"
        self.head = self.commit(filename, "topic edit")
        self.git("checkout", "-q", "main")
        self.base = self.commit(filename, "main edit")
        self.tree = None
        ascii_env = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
        diagnostics = self.check_command_not_run("conflict", extra_env=ascii_env)
        self.assertIn("CONFLICT", diagnostics)
        self.assertIn(filename, diagnostics)

    def test_missing_and_cyclic_repository_paths_stop_before_resolution(self):
        """Regression W8. A loop must return the setup error report even on Python 3.12."""
        first, second = self.repo / "first", self.repo / "second"
        first.symlink_to(second.name)
        second.symlink_to(first.name)
        self.base = self.head = self.tree = None
        for path in (self.root / "absent", first):
            with self.subTest(repository=path):
                self.check_command_not_run("error", repository=path)

    def test_unknown_revision_has_no_tree_or_execution(self):
        self.head = self.tree = None
        self.check_command_not_run("error", head="missing")

    def test_launch_error_retains_merged_tree(self):
        _, diagnostics = self.check_report(["./absent-command"], "error", None, None)
        self.assertTrue(diagnostics.strip())

    def native_exit(self, command):
        # unittest's own exit for an empty suite varies with the interpreter.
        return subprocess.run(
            command,
            cwd=self.repo,
            env={"PATH": self.env["PATH"]},
            capture_output=True,
            timeout=15,
            check=False,
        ).returncode

    def test_class_fixture_error(self):
        """Regression: a broken fixture must never look like empty discovery."""
        command = suite("""
            @classmethod
            def setUpClass(cls):
                raise RuntimeError("fixture broke")
            def test_blocked(self):
                pass
        """)
        native = self.native_exit(command)
        self.assertIn(native, (1, 5))
        report, diagnostics = self.check_report(command, "failed", 0, 1)
        self.assertIn("fixture broke", diagnostics)
        self.assertIn("FAILED (errors=1)", diagnostics)
        if native == 5:
            self.assertEqual(report["raw_exit_code"], 5)

    def test_explicit_zero_run_errors_normalize_five_on_any_python(self):
        output = "Ran 0 tests in 0.001s\n\nFAILED (errors=2)\nlog line 57"
        report, diagnostics = self.check_report(summary(output, 5), "failed", 0, 1)
        self.assertEqual(report["raw_exit_code"], 5)
        self.assertIn("log line 57", diagnostics)

    def test_empty_discovery_preserves_process_exit(self):
        command = suite("pass")
        native = self.native_exit(command)
        self.assertIn(native, (0, 5))
        self.check_report(command, "zero_tests", 0, native)

    def test_trailing_diagnostic_preserves_observed_count_and_clean_clone(self):
        """A hidden success must survive a skip without leaving evidence in the clone."""
        runner = suite("""
            def test_parts(self):
                from pathlib import Path
                with self.subTest(part=1):
                    self.skipTest("unused")
                with self.subTest(part=2):
                    self.assertEqual(Path("left").read_text(), "base")
        """)
        # Check the documented files after the runner exits, before checker cleanup.
        # The wrapper ignores sitecustomize so only the runner can record the skip.
        wrapper = dedent("""
            import os, subprocess, sys
            from pathlib import Path
            keys = ("PATH", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE")
            env = {key: os.environ[key] for key in keys}
            result = subprocess.run(sys.argv[1:], env=env, timeout=15, check=False)
            counts = Path.cwd().parent / "observer" / "counts"
            assert counts.is_file() and counts.stat().st_size > 0
            files = subprocess.check_output(
                ["git", "ls-files", "--others"], env={"PATH": env["PATH"]}, timeout=5
            )
            assert not files, files
            print("finished batch 84", file=sys.stderr)
            raise SystemExit(result.returncode)
        """)
        command = [PYTHON, "-S", "-c", wrapper, *runner]
        _, diagnostics = self.check_report(command, "passed", 1, 0)
        self.assertIn("OK (skipped=1)", diagnostics)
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
        methods = """
            def test_parts(self):
                for i in range(3):
                    with self.subTest(i=i):
                        if i == 1:
                            self.skipTest("unused")
                        self.assertGreaterEqual(i, 0)
            def test_skip(self):
                self.skipTest("whole method")
        """
        # Only the observer can see the two successes within each invocation.
        for copies, skipped in ((0, 2), (1, 1), (2, 1)):
            with self.subTest(copies=copies, skipped=skipped):
                selections = ["Cases.test_parts"] * copies + ["Cases.test_skip"] * skipped
                command = suite(methods, "-v", *selections)
                status = "passed" if copies else "zero_tests"
                _, diagnostics = self.check_report(command, status, copies, 0)
                self.assertEqual(diagnostics.count("skipped 'whole method'"), skipped)
                self.assertEqual(diagnostics.count("skipped 'unused'"), copies)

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
            def tearDownModule():
                raise unittest.SkipTest("module cleanup")
            class Blocked(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise unittest.SkipTest("fixture")
                def test_blocked(self):
                    raise AssertionError("blocked method ran")
            class Active(unittest.TestCase):
                def test_live(self):
                    pass
                def test_skip(self):
                    "skipped on this platform"
                    self.skipTest("method")
                @classmethod
                def tearDownClass(cls):
                    raise unittest.SkipTest("class cleanup")
            unittest.main()
        """)
        with self.subTest(mode="observer"):
            self.check_report([PYTHON, "-c", source], "passed", 1, 0)
        with self.subTest(mode="verbose fallback"):
            # Of four skips, only the method skip is included in "Ran 2 tests".
            command = [PYTHON, "-S", "-c", source, "-v"]
            _, diagnostics = self.check_report(command, "passed", 1, 0)
            for name in ("setUpClass", "tearDownClass", "tearDownModule"):
                self.assertIn(name, diagnostics)
            self.assertIn("OK (skipped=4)", diagnostics)
        with self.subTest(mode="fixture names are not prefixes"):
            # Both explicit selections appear in Ran. Neither is a fixture.
            command = suite("""
                def setUpClassCase(self):
                    self.skipTest("method")
                def tearDownModuleCase(self):
                    self.skipTest("method")
            """, "-v", "Cases.setUpClassCase", "Cases.tearDownModuleCase", no_site=True)
            _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
            self.assertIn("Ran 2 tests in ", diagnostics)
            self.assertIn("OK (skipped=2)", diagnostics)

    def test_without_observer_progress_proves_one_execution(self):
        command = suite("""
            def test_live(self):
                pass
            def test_parts(self):
                for i in range(2):
                    with self.subTest(i=i):
                        self.skipTest("unused")
        """, no_site=True)
        self.check_report(command, "passed", 1, 0)

    def test_skipped_docstring_without_observer(self):
        """Regression W9. A description starting with 'skipped' cannot undo a method skip."""
        command = suite("""
            def test_unavailable(self):
                "skipped on this platform"
                self.skipTest("whole method")
        """, "-v", no_site=True)
        _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
        self.assertIn("skipped on this platform ... skipped 'whole method'", diagnostics)

    def test_unicode_separators_cannot_finish_a_verbose_description(self):
        """Regression W9/T13. Each apparent 'ok' belongs to a method that skipped."""
        for separator in ("\u2028", "\u2029", "\x85"):
            with self.subTest(separator=separator):
                description = f"Connection ... ok{separator}offline"
                command = suite(f"""
                    def test_connection(self):
                        {description!r}
                        self.skipTest("unavailable")
                """, "-v", no_site=True)
                _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
                self.assertIn(f"{description} ... skipped 'unavailable'", diagnostics)

    def test_multiline_subtest_labels_cannot_supply_progress(self):
        """Regression W9/T13. Quoted records and dot rows are part of the skipped label."""
        for label in (
            "log\n...\nend",
            "log\n.s\nend",
            "log\ntest_echo (__main__.Cases.test_echo) ... ok\nend",
        ):
            with self.subTest(label=label):
                command = suite(f"""
                    def test_part(self):
                        with self.subTest({label!r}):
                            self.skipTest("unused")
                """, "-v", no_site=True)
                _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
                self.assertIn(f"[{label}] ... skipped 'unused'", diagnostics)

        # With two skipped parts, subtracting skips would lose the real success.
        # The quoted '..ss' also accounts for both skips but invents a second success.
        command = suite(r"""
            def test_parts(self):
                "part description"
                for index in range(2):
                    with self.subTest("log\n..ss\nend", index=index):
                        self.skipTest("unused")
            def test_ready(self):
                pass
        """, "-v", no_site=True)
        _, diagnostics = self.check_report(command, "passed", 1, 0)
        self.assertEqual(diagnostics.count("part description ... skipped 'unused'"), 2)
        self.assertIn("test_ready (", diagnostics)

    def test_contradictory_progress_falls_back_to_summary(self):
        """Inconsistent method or skip totals require max(0, run - skipped)."""
        ok = "test_live (__main__.Cases.test_live) ... ok\n"
        skip = "test_skip (__main__.Cases.test_skip) ... skipped 'unused'\n"
        for progress, ran, skipped in (
            (".s\n", 2, 3),  # The row accounts for just one skip.
            (ok * 3 + skip, 2, 1),  # More completed methods than invocations.
            (ok + skip * 2, 3, 1),  # More verbose skips than reported.
        ):
            with self.subTest(progress=progress):
                output = (
                    f"{progress}{'-' * 70}\nRan {ran} tests in 0.01s\n\nOK (skipped={skipped})"
                )
                count = max(0, ran - skipped)
                status = "passed" if count else "zero_tests"
                self.check_report(summary(output, 0), status, count, 0)

    def test_repeated_skipped_subtests_without_observer(self):
        """Regression W9. Each selection has its own group, even across a live method."""
        methods = """
            def test_parts(self):
                for part in range(2):
                    with self.subTest(part=part):
                        self.skipTest("unused part")
            def test_live(self):
                "skipped on this platform"
        """
        parts, live = "Cases.test_parts", "Cases.test_live"
        for selections, status, count in (
            ((parts, parts), "zero_tests", 0),
            ((parts, live, parts, live), "passed", 2),
        ):
            with self.subTest(selections=selections):
                command = suite(methods, "-v", *selections, no_site=True)
                _, diagnostics = self.check_report(command, status, count, 0)
                self.assertIn(f"Ran {len(selections)} tests in ", diagnostics)
                self.assertEqual(diagnostics.count("skipped 'unused part'"), 4)
                self.assertEqual(diagnostics.count("skipped on this platform ... ok"), count)

    def test_repeated_outer_errors_and_failures_without_observer(self):
        """Regression. A skipped part cannot hide either enclosing invocation."""
        for outcome, label in (
            ("raise ValueError('outer error')", "ERROR"),
            ("self.fail('outer failure')", "FAIL"),
        ):
            with self.subTest(outcome=outcome):
                command = suite(f"""
                    def test_outer(self):
                        with self.subTest(part=1):
                            self.skipTest("unused part")
                        {outcome}
                """, "-v", "Cases.test_outer", "Cases.test_outer", no_site=True)
                _, diagnostics = self.check_report(command, "failed", 2, 1)
                self.assertEqual(diagnostics.count(f"{label}: test_outer ("), 2)
                self.assertEqual(diagnostics.count("skipped 'unused part'"), 2)

    def test_adjacent_errors_and_grouped_subtest_errors_without_observer(self):
        """Regression W20/T8. Identical totals can describe three executions or two."""
        for runs, count in (
            (("outer", "error", "error"), 3),  # A skipped part never cancels an outer error.
            (("parts", "error", "skip"), 2),  # Both part errors belong to one invocation.
        ):
            with self.subTest(runs=runs):
                command = suite(f"""
                    runs = iter({runs!r})
                    def test_repeat(self):
                        run = next(self.runs)
                        if run == "skip":
                            self.skipTest("whole method")
                        if run == "outer":
                            with self.subTest(step=0):
                                self.skipTest("unused part")
                        if run == "parts":
                            for step in range(2):
                                with self.subTest(step=step):
                                    raise RuntimeError("part error")
                            return
                        raise RuntimeError("method error")
                """, "-v", *(["Cases.test_repeat"] * len(runs)), no_site=True)
                _, diagnostics = self.check_report(command, "failed", count, 1)
                self.assertIn("Ran 3 tests in ", diagnostics)
                self.assertIn("FAILED (errors=3, skipped=1)", diagnostics)
                self.assertEqual(diagnostics.count("ERROR: test_repeat ("), 3)

    def test_repeated_failing_subtests_without_observer(self):
        """Regression. Two failures per active invocation still count only once each."""
        # An all-skipped invocation between failures also rules out capping
        # the number of failure reports at the number of methods selected.
        for active in ((True, True), (False, True), (True, False, True)):
            with self.subTest(active=active):
                selections = ["Cases.test_parts"] * len(active)
                command = suite(f"""
                    runs = iter({active!r})
                    def test_parts(self):
                        enabled = next(self.runs)
                        for part in range(3):
                            with self.subTest(part=part):
                                if not enabled or part == 0:
                                    self.skipTest("unused part")
                                self.fail("failed part")
                """, "-v", *selections, no_site=True)
                count = sum(active)
                _, diagnostics = self.check_report(command, "failed", count, 1)
                self.assertIn(f"Ran {len(active)} tests in ", diagnostics)
                self.assertEqual(diagnostics.count("FAIL: test_parts ("), 2 * count)

    def test_last_summary_excludes_skips_and_deselections(self):
        for totals, code, status, count in (
            ("2 failed, 3 passed, 4 skipped, 6 deselected", 8, "failed", 5),
            ("4 skipped, 6 deselected", 0, "zero_tests", 0),
        ):
            with self.subTest(totals=totals):
                output = f"91 passed\n=== {totals} in 0.02s ===\nend 9"
                _, diagnostics = self.check_report(summary(output, code), status, count, code)
                self.assertIn("end 9", diagnostics)

    def test_collection_error_does_not_invent_an_execution(self):
        """Regression W5/T13. A final collection error must also erase an import-time count."""
        for output in (
            "=== 1 error in 0.03s ===",
            "91 passed\n1 error in 0.03s",
            "Ran 4 tests in 0.01s\n\nOK\n=== 2 errors in 0.03s ===\ncollection stopped",
        ):
            with self.subTest(output=output):
                _, diagnostics = self.check_report(summary(output, 2), "failed", None, 2)
                self.assertIn(output, diagnostics)

    def test_warning_only_exit_five_means_empty(self):
        for prefix in ("", "91 passed\n"):
            with self.subTest(prefix=prefix):
                output = prefix + "=== 2 warnings in 0.03s ==="
                self.check_report(summary(output, 5), "zero_tests", 0, 5)

    def test_zero_count_only_excuses_zero_and_five(self):
        for code, status in [(0, "zero_tests"), (5, "zero_tests"), (7, "failed")]:
            with self.subTest(code=code):
                self.check_report(summary("0 passed", code), status, 0, code)

    def test_positive_count_cannot_excuse_exit_five(self):
        self.check_report(summary("2 passed", 5), "failed", 2, 5)

    def test_missing_summary_never_passes(self):
        for code, status in [(0, "unknown_count"), (5, "failed"), (9, "failed")]:
            with self.subTest(code=code):
                self.check_report(summary("processed 12 items", code), status, None, code)

    def test_missing_base_stops_before_valid_head(self):
        self.base = self.head = self.tree = None
        self.check_command_not_run("error", base="missing")

    def test_unrelated_histories_are_not_unresolved_entries(self):
        self.git("switch", "--orphan", "isolated")
        self.head = self.commit("separate", "different root")
        self.tree = None
        self.check_command_not_run("error", head="isolated")

    def test_git_policy_is_preserved_only_for_command(self):
        # Denying file transport here must not prevent the checker's local clone.
        config = self.repo / "caller.config"
        config.write_text('[protocol "file"]\nallow = never\n[probe]\nkey = synthetic\n')
        system = self.repo / "system.config"
        system.write_text("[merge]\nff = only\n[probe]\nsystem = enabled\n")
        overrides = {
            "GIT_DIR": ".git",
            "GIT_WORK_TREE": ".",
            "GIT_COMMON_DIR": ".git",
            "GIT_INDEX_FILE": ".git/index",
            "GIT_OBJECT_DIRECTORY": ".git/objects",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": ".git/objects",
        }
        extra = {
            **{name: str(self.repo / path) for name, path in overrides.items()},
            "GIT_ALLOW_PROTOCOL": "https",
            "GIT_PROTOCOL_FROM_USER": "0",
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_SYSTEM": str(system),
            "GIT_CONFIG_NOSYSTEM": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "probe.inline",
            "GIT_CONFIG_VALUE_0": "retained",
        }
        probe = dedent("""
            import os, subprocess, sys
            from pathlib import Path
            assert not set(sys.argv[1:]).intersection(os.environ)
            assert os.environ["GIT_ALLOW_PROTOCOL"] == "https"
            assert os.environ["GIT_PROTOCOL_FROM_USER"] == "0"
            env = {key: os.environ[key] for key in (
                "PATH", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
                "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0",
                "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
            )}
            def git(*args):
                return subprocess.check_output(
                    ["git", *args], env=env, text=True, timeout=5
                ).strip()
            assert Path(git("rev-parse", "--show-toplevel")).resolve() == Path.cwd()
            assert git("config", "protocol.file.allow") == "never"
            assert git("config", "probe.key") == "synthetic"
            assert git("config", "probe.system") == "enabled"
            assert git("config", "probe.inline") == "retained"
            for role in ("AUTHOR", "COMMITTER"):
                name = role.lower()
                assert git("var", "GIT_" + role + "_IDENT").startswith(
                    f"fixture-{name} <{name}@example.invalid> "
                )
            print("1 passed")
        """)
        self.check_report([PYTHON, "-c", probe, *overrides], "passed", 1, 0, extra_env=extra)

    def test_generated_incomplete_durations_never_supply_counts(self):
        # T13: alter only the duration of otherwise recognizable summaries.
        for duration in ("1st round", "1", "1.2s later", "NaNs", "1s\x00", "0.2s (0:01"):
            with self.subTest(duration=duration):
                self.check_report(summary(f"1 passed in {duration}", 0), "unknown_count", None, 0)
        for duration in ("0.001", "0.001s extra", "infs"):
            with self.subTest(duration=duration):
                output = f"Ran 2 tests in {duration}\n\nOK"
                self.check_report(summary(output, 0), "unknown_count", None, 0)

    def test_unittest_requires_complete_result(self):
        for result in ("", "OKAY", "FAILED to start", "finished"):
            with self.subTest(result=result):
                output = f"Ran 3 tests in 0.004s\n\n{result}"
                self.check_report(summary(output, 0), "unknown_count", None, 0)

    def test_generated_count_boundaries(self):
        for template in ("{} passed", "Ran {} tests in 0.12s\n\nOK"):
            for width in (1, 17, 18, 19, 5000):
                with self.subTest(template=template, width=width):
                    output = template.format("9" * width)
                    if width <= 18:
                        self.check_report(summary(output, 0), "passed", 10**width - 1, 0)
                    else:
                        self.check_report(summary(output, 0), "unknown_count", None, 0)
            for field in ("", "-0", "１２", "0" * 18 + "1"):
                with self.subTest(template=template, field=field):
                    output = template.format(field)
                    self.check_report(summary(output, 0), "unknown_count", None, 0)

    def test_oversized_secondary_counts_invalidate_summary(self):
        for template in ("3 passed, {} skipped", "Ran 3 tests in 0.01s\n\nOK (skipped={})"):
            with self.subTest(template=template):
                output = template.format("9" * 5000)
                self.check_report(summary(output, 0), "unknown_count", None, 0)

    def test_generated_subtest_totals_do_not_change_method_count(self):
        for passed, parts in ((20, 7), (3, 31), (0, 2)):
            for suffix in ("", " in 65.00s (0:01:05)"):
                with self.subTest(passed=passed, parts=parts, suffix=suffix):
                    output = f"{passed} passed, {parts} subtests passed{suffix}"
                    status = "passed" if passed else "zero_tests"
                    self.check_report(summary(output, 0), status, passed, 0)

    def test_last_complete_summary_across_runners(self):
        output = "81 passed\nRan 4 tests in 0.02s\n\nOK (skipped=1)\n1 passed in 1st round"
        # A malformed log line cannot override unittest. A final wrapper count can.
        for suffix, count in (("", 3), ("\n12 passed", 12)):
            with self.subTest(suffix=suffix):
                self.check_report(summary(output + suffix, 0), "passed", count, 0)

    def test_verbose_docstrings_without_observer(self):
        # More skips than methods defeats subtraction. Only the two explicit
        # successes and any failing enclosing method actually executed.
        for outcome, count in (("pass", 2), ("self.fail('bad')", 3), ("raise ValueError", 3)):
            with self.subTest(outcome=outcome):
                command = suite(f"""
                    def test_first(self):
                        "first description"
                    def test_second(self):
                        "second description"
                    def test_parts(self):
                        "part description"
                        for i in range(4):
                            with self.subTest(i=i):
                                self.skipTest("unused")
                        {outcome}
                    def test_skip(self):
                        "whole description"
                        self.skipTest("unused")
                """, "-v", no_site=True)
                status, code = ("passed", 0) if outcome == "pass" else ("failed", 1)
                _, diagnostics = self.check_report(command, status, count, code)
                self.assertIn("first description ... ok", diagnostics)
                self.assertIn("part description", diagnostics)
