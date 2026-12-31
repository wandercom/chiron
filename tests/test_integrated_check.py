"""Black-box checks for docs/INTEGRATED-CHECK.md and ticket 274 regressions.

Use real local branches, unittest callbacks and pytest reports. Plain text
examples also exercise the wrapper interface without either observer.
Each valid invocation must give the caller the right Git evidence, command
result and checker exit, even when the command cannot run (W8, W20).
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, suppress
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from textwrap import dedent, indent

CHECKER = Path(__file__).resolve().parents[1] / "harness" / "integrated_check.py"
PYTHON = sys.executable
CODES = {"passed": 0, "failed": 1, "conflict": 2, "zero_tests": 3, "unknown_count": 4, "error": 5}
PYTEST_OPTIONS = ("-p", "no:cacheprovider", "--color=no")
PYTEST_NO_TERMINAL = ("-p", "no:cacheprovider", "-p", "no:terminal")
HAS_PYTEST = find_spec("pytest") is not None
requires_pytest = unittest.skipUnless(HAS_PYTEST, "requires the project's pytest dependency")
requires_subtests = unittest.skipUnless(
    HAS_PYTEST and int(version("pytest").split(".")[0]) >= 9, "requires native pytest subtests"
)


def suite(methods, *options, no_site=False):
    # -S bypasses sitecustomize, so only the real runner's text is available.
    flags = ["-S"] if no_site else []
    source = "import unittest\nclass Cases(unittest.TestCase):\n"
    source += indent(dedent(methods), "    ") + "\nunittest.main()"
    return [PYTHON, "-B", *flags, "-c", source, *options]


def summary(output, code):
    return [PYTHON, "-c", f"print({output!r}); raise SystemExit({code})"]


def inspect_observer(runner, *, trailer=""):
    # Only the runner loads sitecustomize. Inspect the documented files after
    # its exit, while the checker still owns the temporary directory.
    wrapper = dedent("""
        import os, subprocess, sys
        from pathlib import Path
        keys = ("PATH", "HOME", "TMPDIR", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE")
        env = {key: os.environ[key] for key in keys}
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        if "PYTEST_ADDOPTS" in os.environ:
            env["PYTEST_ADDOPTS"] = os.environ["PYTEST_ADDOPTS"]
        result = subprocess.run(sys.argv[2:], env=env, timeout=15, check=False)
        observer = Path.cwd().parent / "observer"
        assert (observer / "sitecustomize.py").is_file()
        assert (observer / "_integrated_pytest.py").is_file()
        counts = observer / "counts"
        recorded = counts.exists()
        if recorded:
            data = counts.read_bytes()
            assert data and b"private_" not in data and b"Traceback" not in data, data
            if data.strip() == b"pytest collectonly":
                print("observed collection mode", file=sys.stderr)
        files = subprocess.check_output(
            ["git", "ls-files", "--others"],
            env={"PATH": env["PATH"], "HOME": env["HOME"], "GIT_CONFIG_NOSYSTEM": "1"},
            timeout=5,
        )
        assert not files, files
        evidence = "with counts" if recorded else "without counts"
        print("finished batch 84", evidence, file=sys.stderr)
        if sys.argv[1]:
            print(sys.argv[1])
        raise SystemExit(result.returncode)
    """)
    return [PYTHON, "-S", "-c", wrapper, trailer, *runner]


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
        self.add_topic_file("right", "head")

    def add_topic_file(self, name, contents):
        self.head = self.commit(name, dedent(contents))
        # Independent tree oracle: stage the union directly, without a merge.
        self.git("checkout", "main", "--", "left")
        self.tree = self.git("write-tree")
        self.git("restore", "--source=HEAD", "--staged", "--worktree", "left")

    def add_pytest_file(self, name, contents, *, addopts=""):
        # T35. A TMPDIR inside another project must not pick up its pytest
        # options. Even a second -q can suppress the only execution summary.
        (self.repo / "pytest.ini").write_text(f"[pytest]\naddopts = {addopts}\n")
        self.git("add", "pytest.ini")
        self.add_topic_file(name, contents)

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, env=self.env, text=True, timeout=15
        ).strip()

    def commit(self, name, contents):
        (self.repo / name).write_text(contents)
        self.git("add", "--", name)
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")

    def invoke(self, *arguments, extra_env=None, stdin=None):
        # Decode the captured bytes independently of the locale given to Git.
        result = subprocess.run(
            [PYTHON, "-B", str(CHECKER), *arguments],
            cwd=self.root,
            env={**self.env, **(extra_env or {})},
            input=stdin,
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
        stdin=None,
    ):
        refs = self.git("show-ref")
        status_args = ("status", "--porcelain", "--branch", "--untracked-files=all")
        checkout = self.git(*status_args)
        result = self.invoke(
            str(repository or self.repo),
            base,
            head,
            "--",
            *command,
            extra_env=extra_env,
            stdin=stdin,
        )
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(self.git(*status_args), checkout)
        return self.assert_report(result, command, status, count, exit_code)

    def assert_report(self, result, command, status, count, exit_code):
        self.assertEqual(result.returncode, CODES[status], (result.stdout, result.stderr))
        self.assertTrue(result.stdout.strip(), result.stderr)
        report = json.loads(result.stdout)
        self.assertIsInstance(report, dict)
        expected = dict(
            base=self.base,
            head=self.head,
            merged_tree=self.tree,
            command=command,
            count=count,
            exit_code=exit_code,
            status=status,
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
        (self.repo / "right").write_text("staged")
        self.git("add", "right")
        (self.repo / "right").write_text("dirty")
        (self.repo / "extra").touch()
        support = self.repo / "caller modules"
        support.mkdir()
        (support / "fixture_support.py").write_text('value = "caller"\n')
        probe = dedent("""
            import os, subprocess, sys
            from pathlib import Path
            env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
                   "GIT_CONFIG_NOSYSTEM": "1"}
            def git(*args):
                return subprocess.check_output(
                    ["git", *args], env=env, text=True, timeout=5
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
        self.assertEqual(self.git("show", ":right"), "staged")

    def test_fast_forwardable_head_stays_staged_on_the_detached_base(self):
        """A fast-forward would give the right tree but silently move HEAD to the topic."""
        self.base = self.git("rev-parse", "topic^")
        self.tree = self.git("rev-parse", "topic^{tree}")
        command = ["git", "status", "--porcelain=v2", "--branch"]
        _, diagnostics = self.check_report(command, "unknown_count", None, 0, base=self.base)
        lines = diagnostics.splitlines()
        self.assertIn(f"# branch.oid {self.base}", lines)
        self.assertIn("# branch.head (detached)", lines)
        self.assertTrue(
            any(line.startswith("1 A. ") and line.endswith(" right") for line in lines),
            diagnostics,
        )

    def test_revision_evidence_uses_the_selected_commits_even_behind_branch_tips(self):
        """An annotated tag's own ID and a newer tip both describe the wrong input."""
        self.git("tag", "-a", "base-tag", "-m", "fixture base", "main")
        self.commit("later", "outside the requested head")
        command = ["git", "ls-files"]
        _, diagnostics = self.check_report(
            command, "unknown_count", None, 0, base="base-tag", head="topic~1"
        )
        self.assertIn("left\nright\nshared", diagnostics)
        self.assertNotIn("later", diagnostics.splitlines())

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
        # Even a locally available object must resolve to a commit.
        for ref in ("missing", self.git("rev-parse", "topic^{tree}")):
            with self.subTest(head=ref):
                self.check_command_not_run("error", head=ref)

    def test_launch_error_retains_merged_tree(self):
        _, diagnostics = self.check_report(["./absent-command"], "error", None, None)
        self.assertTrue(diagnostics.strip())

    @contextmanager
    def running_check(self, name):
        # Publish readiness atomically after installing the release handler.
        # The alarm only bounds a leaked fixture if the checker itself breaks.
        ready = self.root / name
        probe = dedent("""
            import json, os, signal, sys
            from pathlib import Path
            def finish(*args):
                assert Path("left").read_text() == "base"
                assert Path("right").read_text() == "head"
                assert (Path.cwd().parent / "observer" / "_integrated_pytest.py").is_file()
                print("1 passed")
                raise SystemExit(0)
            signal.signal(signal.SIGUSR1, finish)
            signal.alarm(45)
            print("91 passed", flush=True)
            ready = Path(sys.argv[1])
            pending = ready.with_suffix(".pending")
            pending.write_text(json.dumps([os.getpid(), os.getppid(), str(Path.cwd())]))
            pending.replace(ready)
            signal.pause()
        """)
        command = [PYTHON, "-c", probe, str(ready)]
        args = [PYTHON, "-B", str(CHECKER), str(self.repo), "main", "topic", "--", *command]
        with subprocess.Popen(
            args,
            cwd=self.root,
            env=self.env,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        ) as checker:
            try:
                self.wait_for_command(checker, ready)
                pid, parent, cwd = json.loads(ready.read_text())
                self.assertEqual(parent, checker.pid)
                clone = Path(cwd)
                self.assertIn(self.tmp, clone.parents)
                self.assertTrue((clone / "right").is_file())
                self.assertTrue((clone.parent / "observer" / "sitecustomize.py").is_file())
                yield checker, command, pid, clone.parent
            except BaseException:
                # Only the fixture's private session, and only on failure.
                with suppress(ProcessLookupError):
                    os.killpg(checker.pid, signal.SIGKILL)
                raise

    def wait_for_command(self, checker, ready):
        deadline = time.monotonic() + 15
        while not ready.exists():
            if checker.poll() is not None:
                self.fail(f"checker exited before {ready.name}: {checker.communicate(timeout=5)}")
            if time.monotonic() >= deadline:
                self.fail(f"command did not publish {ready.name}")
            with suppress(subprocess.TimeoutExpired):
                checker.wait(timeout=0.05)

    def finish_check(self, checker, command, status, count, exit_code):
        stdout, stderr = checker.communicate(timeout=15)
        result = subprocess.CompletedProcess(checker.args, checker.returncode, stdout, stderr)
        return self.assert_report(result, command, status, count, exit_code)

    def test_sigterm_reaps_child_and_cleans_only_the_cancelled_check(self):
        """Regression W8/A46. Ignore partial output and leave another active clone usable."""
        caller = self.tmp / "caller-data"
        caller.write_text("keep")
        with self.running_check("peer") as (peer, other_command, other_pid, other_directory):
            with self.running_check("target") as (checker, command, pid, directory):
                self.assertNotEqual(directory, other_directory)
                checker.terminate()
                _, diagnostics = self.finish_check(checker, command, "error", None, None)
                self.assertIn("SIGTERM", diagnostics)
                # A live or unreaped child still has a process table entry.
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                self.assertFalse(directory.exists())
                self.assertEqual(caller.read_text(), "keep")
                self.assertTrue(other_directory.is_dir())
                self.assertIsNone(peer.poll())
            os.kill(other_pid, signal.SIGUSR1)
            self.finish_check(peer, other_command, "passed", 1, 0)
        self.assertEqual(list(self.tmp.iterdir()), [caller])
        self.assertEqual(caller.read_text(), "keep")

    def native_exit(self, command):
        # unittest's own exit for an empty suite varies with the interpreter.
        return subprocess.run(
            command,
            cwd=self.repo,
            env={"PATH": self.env["PATH"], "HOME": str(self.root)},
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
        self.assertIs(type(report["raw_exit_code"]), int)
        self.assertEqual(report["raw_exit_code"], 5)
        self.assertIn("log line 57", diagnostics)
        # Only the last summary may trigger normalization of the process exit.
        empty = output + "\nRan 0 tests in 0.002s\n\nNO TESTS RAN"
        self.check_report(summary(empty, 5), "zero_tests", 0, 5)
        # An error after a method started is not the broken-fixture exception.
        started = "Ran 1 test in 0.002s\n\nFAILED (errors=1)"
        self.check_report(summary(started, 5), "failed", 1, 5)

    def test_empty_discovery_preserves_process_exit(self):
        command = suite("pass")
        native = self.native_exit(command)
        self.assertIn(native, (0, 5))
        self.check_report(command, "zero_tests", 0, native)

    def test_trailing_diagnostic_preserves_observed_count_and_clean_clone(self):
        """Count a hidden success, without persisting method names, labels or skip reasons."""
        runner = suite(
            """
            def test_private_parts(self):
                from pathlib import Path
                with self.subTest("private_label", part=1):
                    self.skipTest("private_reason")
                with self.subTest(part=2):
                    self.assertEqual(Path("left").read_text(), "base")
        """,
            "-v",
        )
        _, diagnostics = self.check_report(inspect_observer(runner), "passed", 1, 0)
        self.assertIn("test_private_parts", diagnostics)
        self.assertIn("[private_label]", diagnostics)
        self.assertIn("private_reason", diagnostics)
        self.assertIn("OK (skipped=1)", diagnostics)
        self.assertIn("finished batch 84 with counts", diagnostics)

    def test_explicit_result_class_keeps_its_own_start_and_stop_callbacks(self):
        """W20/T16. Delegating to the runner's default must preserve reporter state."""
        source = dedent("""
            import sys, unittest
            seen = []
            class Start(unittest.TextTestResult):
                def startTest(self, test):
                    seen.append(test.id())
                    unittest.TestResult.startTest(self, test)
            class Stop(unittest.TextTestResult):
                def stopTest(self, test):
                    seen.append(test.id())
            class Delegating(unittest.TextTestRunner.resultclass):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    self._finished = []
                def stopTest(self, test):
                    super().stopTest(test)
                    self._finished.append(test.id())
            class Cases(unittest.TestCase):
                def test_live(self):
                    pass
                def test_skip(self):
                    self.skipTest("unused")
            reporter = {"start": Start, "stop": Stop, "delegate": Delegating}[sys.argv[1]]
            runner = unittest.TextTestRunner(resultclass=reporter)
            result = runner.run(unittest.defaultTestLoader.loadTestsFromTestCase(Cases))
            assert type(result) is reporter
            completed = result._finished if reporter is Delegating else seen
            print(sys.argv[1], *completed)
            raise SystemExit(not result.wasSuccessful())
        """)
        for callback in ("start", "stop", "delegate"):
            with self.subTest(callback=callback):
                command = inspect_observer([PYTHON, "-c", source, callback])
                _, diagnostics = self.check_report(command, "passed", 1, 0)
                self.assertIn(
                    f"{callback} __main__.Cases.test_live __main__.Cases.test_skip",
                    diagnostics.splitlines(),
                )
                self.assertIn("OK (skipped=1)", diagnostics)
                self.assertIn("finished batch 84 without counts", diagnostics)

    def test_pytest_arguments_to_a_unittest_wrapper_do_not_request_collection(self):
        """W5/T8. Only interpreter options before the program can select pytest."""
        wrapper = dedent("""
            import sys, unittest
            print("wrapper received", *sys.argv[1:])
            class Cases(unittest.TestCase):
                def test_parts(self):
                    with self.subTest(part=0):
                        self.skipTest("unavailable")
                    with self.subTest(part=1):
                        print("second part ran")
            unittest.main(argv=["wrapper"], verbosity=2)
        """)
        self.add_topic_file("wrapper.py", wrapper)
        # After -- even a file called -m is a script, not a module switch.
        self.add_topic_file("-m", wrapper)
        for program, arguments, stdin in (
            (["wrapper.py"], ["-m", "pytest", "--co"], None),
            (["-c", wrapper], ["-m", "pytest", "--collect-only"], None),
            (["-c", wrapper], ["-mpytest", "--collect-only"], None),
            (["-"], ["-m", "pytest", "--collectonly"], wrapper),
            (["--", "-m"], ["pytest", "--co"], None),
        ):
            with self.subTest(program=program[0], arguments=arguments):
                command = [PYTHON, *program, *arguments]
                _, diagnostics = self.check_report(command, "passed", 1, 0, stdin=stdin)
                self.assertIn("wrapper received " + " ".join(arguments), diagnostics)
                self.assertIn("second part ran", diagnostics)
                self.assertIn("OK (skipped=1)", diagnostics)

    def test_observer_requires_skips_and_complete_invocations(self):
        """A partial observation must not replace the runner's progress with zero."""
        incomplete = dedent("""
            import unittest
            class Cases(unittest.TestCase):
                def test_skip(self):
                    self.skipTest("unused")
            class Partial(unittest.TestCase):
                def run(self, result):
                    result.startTest(self)
                    result.addSuccess(self)
                    # Deliberately omit stopTest for just this invocation.
            cases = unittest.TestSuite([Cases("test_skip"), Partial()])
            unittest.TextTestRunner().run(cases)
        """)
        for runner, result_line in (
            (suite("def test_live(self): pass"), "OK"),
            ([PYTHON, "-c", incomplete], "OK (skipped=1)"),
        ):
            with self.subTest(result=result_line):
                _, diagnostics = self.check_report(inspect_observer(runner), "passed", 1, 0)
                self.assertIn(result_line, diagnostics.splitlines())
                self.assertIn("finished batch 84 without counts", diagnostics)

    def test_observer_totals_must_both_match_the_reported_summary(self):
        """An observation for one run with two skips cannot override a different summary."""
        source = dedent("""
            import io, sys, unittest
            class Cases(unittest.TestCase):
                def test_parts(self):
                    for step in range(3):
                        with self.subTest(step=step):
                            if step < 2:
                                self.skipTest("unused")
            result = unittest.TextTestRunner(stream=io.StringIO()).run(Cases("test_parts"))
            assert result.testsRun == 1 and len(result.skipped) == 2 and result.wasSuccessful()
            print(sys.argv[1])
        """)
        # Only the matching report can use the hidden success. Otherwise use run - skips.
        for ran, skipped, count in (("1 test", 2, 1), ("1 test", 1, 0), ("4 tests", 2, 2)):
            with self.subTest(ran=ran, skipped=skipped):
                output = f"Ran {ran} in 0.01s\n\nOK (skipped={skipped})"
                command = inspect_observer([PYTHON, "-c", source, output])
                status = "passed" if count else "zero_tests"
                _, diagnostics = self.check_report(command, status, count, 0)
                self.assertIn(output, diagnostics)
                self.assertIn("finished batch 84 with counts", diagnostics)

    def test_skipped_subtest_cannot_hide_enclosing_failure_or_error(self):
        """Regression: both outcomes execute the enclosing method once."""
        for outcome in ("self.fail('outer failure')", "raise ValueError('outer error')"):
            with self.subTest(outcome=outcome):
                command = suite(
                    f"""
                    def test_outer(self):
                        with self.subTest(part=1):
                            self.skipTest("skip part")
                        {outcome}
                """,
                    "-v",
                )
                _, diagnostics = self.check_report(command, "failed", 1, 1)
                self.assertIn("skip part", diagnostics)
                self.assertIn("outer ", diagnostics)

    def test_only_skipped_subtests_count_zero(self):
        self.check_report(
            suite("""
            def test_parts(self):
                for i in range(2):
                    with self.subTest(i=i):
                        self.skipTest("unused")
        """),
            "zero_tests",
            0,
            0,
        )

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
        self.check_report(
            suite("""
            def test_parts(self):
                for i in range(3):
                    with self.subTest(i=i):
                        if i == 0:
                            self.skipTest("unused")
                        self.fail("failed part")
        """),
            "failed",
            1,
            1,
        )

    def test_unittest_expected_failures_and_unexpected_successes_both_execute(self):
        """Standard result details must not hide an execution beside a whole-method skip."""
        for body, detail, status, code in (
            ("self.fail('expected')", "expected failures=1", "passed", 0),
            ("pass", "unexpected successes=1", "failed", 1),
        ):
            with self.subTest(detail=detail):
                command = suite(
                    f"""
                    @unittest.expectedFailure
                    def test_expected(self):
                        {body}
                    def test_blocked(self):
                        self.skipTest("unused")
                """,
                    no_site=True,
                )
                _, diagnostics = self.check_report(command, status, 1, code)
                self.assertIn(detail, diagnostics)
                self.assertIn("skipped=1", diagnostics)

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
            command = suite(
                """
                def setUpClassCase(self):
                    self.skipTest("method")
                def tearDownModuleCase(self):
                    self.skipTest("method")
            """,
                "-v",
                "Cases.setUpClassCase",
                "Cases.tearDownModuleCase",
                no_site=True,
            )
            _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
            self.assertIn("Ran 2 tests in ", diagnostics)
            self.assertIn("OK (skipped=2)", diagnostics)

    def test_explicitly_selected_set_up_module_is_a_method_skip(self):
        """Regression W9/T13. Treating this as a fixture would invent a passing test."""
        methods = """
            def setUpModule(self):
                self.skipTest("selected method")
        """
        command = suite(methods, "-v", "Cases.setUpModule", no_site=True)
        _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
        self.assertIn(
            "setUpModule (__main__.Cases.setUpModule) ... skipped 'selected method'", diagnostics
        )
        self.assertIn("Ran 1 test in ", diagnostics)
        # A real module fixture names only its owner. The same run and skip
        # totals must now leave the live method intact.
        fixture = (
            "setUpModule (test_blocked) ... skipped 'module unavailable'\n"
            "test_live (test_active.Cases.test_live) ... ok\n\n"
            f"{'-' * 70}\nRan 1 test in 0.01s\n\nOK (skipped=1)"
        )
        self.check_report(summary(fixture, 0), "passed", 1, 0)

    def test_without_observer_progress_proves_one_execution(self):
        command = suite(
            """
            def test_live(self):
                pass
            def test_parts(self):
                for i in range(2):
                    with self.subTest(i=i):
                        self.skipTest("unused")
        """,
            no_site=True,
        )
        self.check_report(command, "passed", 1, 0)

    def test_skipped_docstring_without_observer(self):
        """Regression W9. A description starting with 'skipped' cannot undo a method skip."""
        command = suite(
            """
            def test_unavailable(self):
                "skipped on this platform"
                self.skipTest("whole method")
        """,
            "-v",
            no_site=True,
        )
        _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
        self.assertIn("skipped on this platform ... skipped 'whole method'", diagnostics)

    def test_bracketed_descriptions_do_not_absorb_completed_methods(self):
        """W5/T13. A description ending in ] is not the end of a subtest message."""
        methods = """
            def test_live(self):
                "[available]"
            def test_parts(self):
                "[pending]"
                for part in range(2):
                    with self.subTest(part=part):
                        self.skipTest("unused")
            def test_skip(self):
                "whole [offline]"
                self.skipTest("unavailable")
        """
        # Three skips for three selections would give zero by subtraction.
        command = suite(methods, "-v", no_site=True)
        _, diagnostics = self.check_report(command, "passed", 1, 0)
        self.assertIn("[available] ... ok", diagnostics)
        self.assertEqual(diagnostics.count("[pending] ... skipped 'unused'"), 2)
        self.assertIn("whole [offline] ... skipped 'unavailable'", diagnostics)

    def test_unicode_separators_cannot_finish_a_verbose_description(self):
        """Regression W9/T13. Each apparent 'ok' belongs to a method that skipped."""
        for separator in ("\u2028", "\u2029", "\x85"):
            with self.subTest(separator=separator):
                description = f"Connection ... ok{separator}offline"
                command = suite(
                    f"""
                    def test_connection(self):
                        {description!r}
                        self.skipTest("unavailable")
                """,
                    "-v",
                    no_site=True,
                )
                _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
                self.assertIn(f"{description} ... skipped 'unavailable'", diagnostics)

    def test_multiline_subtest_labels_cannot_supply_progress(self):
        """Regression W9/T13. Quoted records and dot rows are part of the skipped label."""
        for label in (
            "log\n...\nend",
            "log\n.s\nend",
            "log\ntest_echo (__main__.Cases.test_echo) ... ok\nend",
            "log\nRan 1 test in 0.001s\n.s\nend",
        ):
            with self.subTest(label=label):
                command = suite(
                    f"""
                    def test_part(self):
                        with self.subTest({label!r}):
                            self.skipTest("unused")
                """,
                    "-v",
                    no_site=True,
                )
                _, diagnostics = self.check_report(command, "zero_tests", 0, 0)
                self.assertIn(f"[{label}] ... skipped 'unused'", diagnostics)

        # With two skipped parts, subtracting skips would lose the real success.
        # The quoted '..ss' also accounts for both skips but invents a second success.
        command = suite(
            r"""
            def test_parts(self):
                "part description"
                for index in range(2):
                    with self.subTest("log\n..ss\nend", index=index):
                        self.skipTest("unused")
            def test_ready(self):
                pass
        """,
            "-v",
            no_site=True,
        )
        _, diagnostics = self.check_report(command, "passed", 1, 0)
        self.assertEqual(diagnostics.count("part description ... skipped 'unused'"), 2)
        self.assertIn("test_ready (", diagnostics)

    def test_generated_method_names_keep_dot_rows_inside_skipped_labels(self):
        """Regression W9/T13. A space or parenthesis must not hide a subtest heading."""
        source = dedent(r"""
            import sys, unittest
            parts = int(sys.argv.pop(1))
            class Cases(unittest.TestCase):
                def test_live(self):
                    pass
                def part(self):
                    for _ in range(parts):
                        with self.subTest("log\n.s\nend"):
                            self.skipTest("unused")
            setattr(Cases, "test route (edge)", Cases.part)
            unittest.main()
        """)
        # In the second run, falling back to two methods minus two skips
        # would conceal the independent success.
        for parts, extra, status, count in (
            (1, [], "zero_tests", 0),
            (2, ["Cases.test_live"], "passed", 1),
        ):
            with self.subTest(parts=parts):
                runner = [PYTHON, "-S", "-c", source, str(parts), "-v"]
                command = [*runner, "Cases.test route (edge)", *extra]
                _, diagnostics = self.check_report(command, status, count, 0)
                self.assertIn("test route (edge) (__main__.Cases.test route (edge))", diagnostics)
                self.assertEqual(diagnostics.count("[log\n.s\nend] ... skipped 'unused'"), parts)

    def test_quoted_run_and_traceback_boundaries_keep_prior_success(self):
        """Regression W9/T13. Splitting inside the label loses the only real success."""
        for line in ("Ran 8 tests in 0.01s", "=" * 70, "-" * 70):
            with self.subTest(quoted=line):
                # Cutting progress at the quoted line leaves two skips for two
                # methods. Subtracting those skips would give a false zero.
                label = f"start\n{line}\nend"
                methods = f"""
                    def test_live(self):
                        pass
                    def test_parts(self):
                        for part in range(2):
                            with self.subTest({label!r}, part=part):
                                self.skipTest("unused")
                """
                command = suite(methods, "-v", no_site=True)
                _, diagnostics = self.check_report(command, "passed", 1, 0)
                self.assertEqual(diagnostics.count(f"[{label}]"), 2)
                self.assertIn("OK (skipped=2)", diagnostics)

    def test_quoted_retry_inside_skipped_message_is_not_an_execution(self):
        """Regression W9/T13. Only a real second invocation can turn this run green."""
        heading = "test_retry (__main__.Cases.test_retry)"
        skipped = f"  {heading} [attempt] ... skipped 'quoted'"
        # Both a repeated heading and a bare annotation can occur in a message.
        labels = (
            f"log\n{skipped}\n{'-' * 70}\nRan 1 test in 0.001s\n\nOK (skipped=1)\n"
            f"{heading} ... ok\nend",
            f"log\n  [attempt] (part=1) ... skipped 'quoted'\n{heading} ... ok\n"
            f"{'-' * 70}\nRan 2 tests in 0.001s\n\nOK (skipped=1)\nend",
        )
        for label in labels:
            methods = f"""
                attempts = iter((1, 2))
                def test_retry(self):
                    if next(self.attempts) == 1:
                        with self.subTest({label!r}):
                            self.skipTest("actual")
            """
            for copies, status, count in ((1, "zero_tests", 0), (2, "passed", 1)):
                with self.subTest(label=label, copies=copies):
                    selections = ["Cases.test_retry"] * copies
                    command = suite(methods, "-v", *selections, no_site=True)
                    _, diagnostics = self.check_report(command, status, count, 0)
                    self.assertIn(f"[{label}] ... skipped 'actual'", diagnostics)
                    self.assertEqual(diagnostics.count(f"{heading} ... ok"), copies)

    def test_generated_method_tracebacks_separate_errors_from_subtests(self):
        """Regression W20/T8. Same compact sEE row and totals, different executions."""
        source = dedent("""
            import sys, unittest
            name, mode = sys.argv[1:3]
            del sys.argv[1:3]
            class Cases(unittest.TestCase):
                calls = iter((1, 2))
                def generated(self):
                    first = next(self.calls) == 1
                    if mode == "grouped":
                        if first:
                            self.skipTest("whole")
                        for part in range(2):
                            with self.subTest(part=part):
                                raise RuntimeError("part error")
                    else:
                        if first:
                            with self.subTest(part=0):
                                self.skipTest("unused")
                        raise RuntimeError("method error")
            setattr(Cases, name, Cases.generated)
            unittest.main()
        """)
        for name in ("test_total(x)", "test_total (x)"):
            for mode, count in (("separate", 2), ("grouped", 1)):
                with self.subTest(name=name, mode=mode):
                    selected = f"Cases.{name}"
                    command = [PYTHON, "-S", "-c", source, name, mode, selected, selected]
                    _, diagnostics = self.check_report(command, "failed", count, 1)
                    self.assertIn("sEE", diagnostics.splitlines())
                    self.assertIn("FAILED (errors=2, skipped=1)", diagnostics)
                    self.assertEqual(diagnostics.count(f"ERROR: {name} (__main__.{selected})"), 2)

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
                output = f"{progress}{'-' * 70}\nRan {ran} tests in 0.01s\n\nOK (skipped={skipped})"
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
                command = suite(
                    f"""
                    def test_outer(self):
                        with self.subTest(part=1):
                            self.skipTest("unused part")
                        {outcome}
                """,
                    "-v",
                    "Cases.test_outer",
                    "Cases.test_outer",
                    no_site=True,
                )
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
                command = suite(
                    f"""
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
                """,
                    "-v",
                    *(["Cases.test_repeat"] * len(runs)),
                    no_site=True,
                )
                _, diagnostics = self.check_report(command, "failed", count, 1)
                self.assertIn("Ran 3 tests in ", diagnostics)
                self.assertIn("FAILED (errors=3, skipped=1)", diagnostics)
                self.assertEqual(diagnostics.count("ERROR: test_repeat ("), 3)

    def test_separate_selection_and_enclosing_error_have_different_run_totals(self):
        """Regression W20/T8. Only a separate selection adds a second execution."""
        # In the first two cases even the order of the progress lines is identical.
        for runs in (("both",), ("parts", "error"), ("error", "parts")):
            with self.subTest(runs=runs):
                methods = f"""
                    runs = iter({runs!r})
                    def test_repeat(self):
                        run = next(self.runs)
                        if run in ("parts", "both"):
                            with self.subTest(step=0):
                                self.skipTest("unused")
                            with self.subTest(step=1):
                                self.fail("part failed")
                        if run in ("error", "both"):
                            raise RuntimeError("method error")
                """
                selections = ["Cases.test_repeat"] * len(runs)
                command = suite(methods, "-v", *selections, no_site=True)
                _, diagnostics = self.check_report(command, "failed", len(runs), 1)
                self.assertIn(f"Ran {len(runs)} test", diagnostics)
                self.assertIn("FAILED (failures=1, errors=1, skipped=1)", diagnostics)

    def test_repeated_failing_subtests_without_observer(self):
        """Regression. Two failures per active invocation still count only once each."""
        # An all-skipped invocation between failures also rules out capping
        # the number of failure reports at the number of methods selected.
        for active in ((True, True), (False, True), (True, False, True)):
            with self.subTest(active=active):
                selections = ["Cases.test_parts"] * len(active)
                command = suite(
                    f"""
                    runs = iter({active!r})
                    def test_parts(self):
                        enabled = next(self.runs)
                        for part in range(3):
                            with self.subTest(part=part):
                                if not enabled or part == 0:
                                    self.skipTest("unused part")
                                self.fail("failed part")
                """,
                    "-v",
                    *selections,
                    no_site=True,
                )
                count = sum(active)
                _, diagnostics = self.check_report(command, "failed", count, 1)
                self.assertIn(f"Ran {len(active)} tests in ", diagnostics)
                self.assertEqual(diagnostics.count("FAIL: test_parts ("), 2 * count)

    def test_compact_method_error_and_grouped_failures_in_either_order(self):
        """W20/T8. The same sFFE progress can describe one invocation or two."""
        for runs, progress, count in (
            (("both",), "sFFE", 1),
            (("parts", "error"), "sFFE", 2),
            (("error", "parts"), "EsFF", 2),
            (("skip", "parts", "error"), "ssFFE", 2),
            (("error", "parts", "skip"), "EsFFs", 2),
        ):
            with self.subTest(runs=runs):
                methods = f"""
                    runs = iter({runs!r})
                    def test_repeat(self):
                        run = next(self.runs)
                        if run == "skip":
                            self.skipTest("whole method")
                        if run in ("parts", "both"):
                            with self.subTest(step=0):
                                self.skipTest("unused")
                            for step in (1, 2):
                                with self.subTest(step=step):
                                    self.fail("part failed")
                        if run in ("error", "both"):
                            raise RuntimeError("method error")
                """
                selections = ["Cases.test_repeat"] * len(runs)
                command = suite(methods, *selections, no_site=True)
                _, diagnostics = self.check_report(command, "failed", count, 1)
                self.assertIn(progress, diagnostics.splitlines())
                self.assertEqual(diagnostics.count("FAIL: test_repeat ("), 2)
                self.assertEqual(diagnostics.count("ERROR: test_repeat ("), 1)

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

    def test_collection_summary_replaces_import_time_counts(self):
        """Regression W5/W9. A wrapper may print a valid count before collection ends."""
        for final, code in (
            ("1 test collected in 0.01s", 0),
            ("=== 7 tests collected in 0.01s ===", 0),
            ("1/7 tests collected (6 deselected) in 0.01s", 0),
            ("no tests collected (7 deselected) in 0.01s", 5),
        ):
            with self.subTest(final=final):
                output = f"91 passed\n\n{final}"
                _, diagnostics = self.check_report(summary(output, code), "zero_tests", 0, code)
                self.assertIn(output, diagnostics)

    @requires_pytest
    def test_quiet_collection_flags_cannot_promote_an_import_time_pass(self):
        """Regression W5/W9. Extra-quiet collection can omit the final summary entirely."""
        self.add_pytest_file(
            "test_items.py",
            """
            print("91 passed")
            def test_item():
                print("item ran")
        """,
        )
        for flag in ("--collect-only", "--collectonly", "--co"):
            with self.subTest(flag=flag):
                command = [PYTHON, "-m", "pytest", *PYTEST_OPTIONS, "-qq", "-s", flag]
                _, diagnostics = self.check_report(
                    command, "zero_tests", 0, 0, extra_env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
                )
                self.assertIn("91 passed", diagnostics)
                self.assertNotIn("item ran", diagnostics)
        # With no startup hook and no listing, only the launcher's own
        # arguments distinguish this command from a successful run.
        for launcher in (("-B", "-I", "-mpytest"), ("-I", "-Bm", "pytest"), ("-IBqmpytest",)):
            with self.subTest(launcher=launcher):
                command = [PYTHON, *launcher, *PYTEST_NO_TERMINAL, "-s", "--co"]
                _, diagnostics = self.check_report(
                    command, "zero_tests", 0, 0, extra_env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
                )
                self.assertIn("91 passed", diagnostics.splitlines())
                self.assertNotIn("test_items.py: 1", diagnostics)
                self.assertNotIn("item ran", diagnostics)
        # The same argument is just data for another executable.
        self.check_report([*summary("2 passed", 0), "--co"], "passed", 2, 0)

    @requires_pytest
    def test_configured_collection_overrides_import_output_even_in_isolation(self):
        """W9/T13. Neither hidden collection nor a quiet listing can certify a run."""
        module = """
            print("91 passed")
            def test_private_first():
                print("body reached")
            def test_private_second():
                print("body reached")
        """
        # Without the terminal plugin, only the observer sees the effective
        # setting. Conversely -I leaves just the quiet per-file listing.
        quiet = ["-m", "pytest", *PYTEST_OPTIONS, "-qq", "-s"]
        commands = (
            ("direct", [PYTHON, "-m", "pytest", *PYTEST_NO_TERMINAL, "-s"]),
            ("isolated", [PYTHON, "-I", "-B", *quiet]),
            ("observer", inspect_observer([PYTHON, *quiet])),
        )
        for source, addopts, env in (
            ("environment", "", {"PYTEST_ADDOPTS": "--co"}),
            ("pytest.ini", "--collect-only", {}),
        ):
            self.add_pytest_file("test_private_scan.py", module, addopts=addopts)
            for mode, command in commands:
                with self.subTest(source=source, mode=mode):
                    _, diagnostics = self.check_report(
                        command,
                        "zero_tests",
                        0,
                        0,
                        extra_env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", **env},
                    )
                    self.assertIn("91 passed", diagnostics.splitlines())
                    listing = "test_private_scan.py: 2"
                    self.assertEqual(listing in diagnostics.splitlines(), mode != "direct")
                    self.assertNotIn("body reached", diagnostics)
                    if mode == "observer":
                        self.assertIn("observed collection mode", diagnostics)

    def test_warning_only_exit_five_means_empty(self):
        for prefix in ("", "91 passed\n"):
            with self.subTest(prefix=prefix):
                output = prefix + "=== 2 warnings in 0.03s ==="
                self.check_report(summary(output, 5), "zero_tests", 0, 5)

    def test_pytest_empty_discovery_overrides_an_earlier_pass(self):
        """An empty pytest run must not inherit an execution from an earlier summary."""
        for final in ("no tests ran", "3 deselected"):
            with self.subTest(final=final):
                output = f"91 passed\n=== {final} in 0.01s ==="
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

    def test_invalid_caller_git_config_does_not_break_the_local_merge(self):
        """A malformed caller file would stop Git before the command could run."""
        config = self.repo / "invalid.config"
        config.write_text("[unclosed\n")
        probe = dedent("""
            import os, sys
            from pathlib import Path
            assert Path(os.environ[sys.argv[1]]) == Path(sys.argv[2])
            print("1 passed")
        """)
        for key in ("GIT_CONFIG_SYSTEM", "GIT_CONFIG_GLOBAL"):
            with self.subTest(key=key):
                env = {"GIT_CONFIG_NOSYSTEM": "0", "GIT_CONFIG_SYSTEM": os.devnull}
                env[key] = str(config)
                command = [PYTHON, "-c", probe, key, str(config)]
                self.check_report(command, "passed", 1, 0, extra_env=env)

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

    def test_visible_pytest_subtests_count_executed_parents(self):
        """Regressions W9/T13 and W5/T13. The parent PASSED row alone is misleading."""
        # Plain pytest 9 -vv -s rows keep this input available to unittest-only
        # callers and older pytest versions that cannot emit subtest progress.
        skipped = dedent("""
            test_parts.py::Cases::test_skips SUBSKIPPED(index=0) (unused)
            test_parts.py::Cases::test_skips SUBSKIPPED(index=1) (unused)
            test_parts.py::Cases::test_skips PASSED
        """).strip()
        failed = dedent("""
            test_parts.py::Cases::test_failures SUBFAILED(index=0)
            test_parts.py::Cases::test_failures SUBFAILED(index=1)
            test_parts.py::Cases::test_failures PASSED
        """).strip()
        mixed = dedent("""
            test_parts.py::Cases::test_mixed SUBSKIPPED(index=0) (unused)
            test_parts.py::Cases::test_mixed SUBPASSED(index=1)
            test_parts.py::Cases::test_mixed SUBPASSED(index=2)
            test_parts.py::Cases::test_mixed PASSED
            test_parts.py::Cases::test_whole SKIPPED (unavailable)
            test_parts.py::Cases::test_live PASSED
        """).strip()
        # Mixed and live each contribute one. An independent failure must
        # survive grouping the two failed parts in the last run.
        successes = f"{skipped}\n{mixed}"
        failures = f"{mixed}\ntest_parts.py::Cases::test_error FAILED\n{failed}"
        for rows, totals, code, status, count in (
            (skipped, "1 passed, 2 skipped", 0, "zero_tests", 0),
            (failed, "2 failed, 1 passed", 1, "failed", 1),
            (successes, "3 passed, 4 skipped, 2 subtests passed", 0, "passed", 2),
            (failures, "3 failed, 3 passed, 2 skipped, 2 subtests passed", 1, "failed", 4),
        ):
            with self.subTest(totals=totals):
                self.check_pytest_report(rows, totals, code, status, count)

    def check_pytest_report(self, rows, totals, code, status, count):
        # A plain wrapper has no observation. These are pytest's terminal
        # records, including the misleading PASSED after skipped/failed parts.
        output = f"{rows}\n\n=== {totals} in 0.01s ==="
        _, diagnostics = self.check_report(summary(output, code), status, count, code)
        self.assertIn(output, diagnostics)

    def check_pytest_part_pair(self, node, label):
        for outcome, reason, totals, code, status, count in (
            ("SUBSKIPPED", " (unused)", "1 passed, 2 skipped", 0, "zero_tests", 0),
            ("SUBFAILED", "", "2 failed, 1 passed", 1, "failed", 1),
        ):
            with self.subTest(node=node, label=label, outcome=outcome):
                rows = [f"{node} {outcome}{label}(index={index}){reason}" for index in range(2)]
                rows.append(f"{node} PASSED")
                self.check_pytest_report("\n".join(rows), totals, code, status, count)

    def test_multiline_pytest_labels_cannot_reset_parent_progress(self):
        """Regression W9/T13. Neither a runner result nor a whole count ends the label."""
        for line in ("OK", "91 passed"):
            self.check_pytest_part_pair("test_parts.py::Cases::test_pair", f"[log\n{line}\nend] ")

    def test_pytest_reads_outcome_after_complete_generated_id(self):
        """Regression W5/W9. An outcome word inside the parameter ID is data."""
        for label in ("row PASSED value", "row SUBPASSED(part=1) value", "row SUBFAILED(x)"):
            self.check_pytest_part_pair(f"test_parts.py::Cases::test_pair[{label}]", "")

    @requires_subtests
    def test_isolated_pytest_consumes_multiline_messages_and_parameter_values(self):
        """W9/T13. Ignore apparent progress inside either portion of a real part report."""
        self.add_pytest_file(
            "test_labels.py",
            r"""
            import pytest
            class Value:
                def __repr__(self):
                    return "start\n91 passed\nend"

            @pytest.mark.parametrize("mode", ["skip", "fail"])
            def test_pair(mode, subtests):
                for part in range(2):
                    with subtests.test(msg="log\nOK\nend", part=part, value=Value()):
                        if mode == "skip":
                            pytest.skip("unused")
                        pytest.fail("bad part")
        """,
        )
        # Bypassing sitecustomize forces the checker to use the printed rows.
        runner = [PYTHON, "-I", "-B", "-m", "pytest", *PYTEST_OPTIONS, "-vv", "-s", "--tb=no"]
        for mode, outcome, status, count, code in (
            ("skip", "SUBSKIPPED", "zero_tests", 0, 0),
            ("fail", "SUBFAILED", "failed", 1, 1),
        ):
            with self.subTest(mode=mode):
                command = [*runner, "-rN", f"test_labels.py::test_pair[{mode}]"]
                _, diagnostics = self.check_report(
                    command, status, count, code, extra_env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
                )
                self.assertEqual(diagnostics.count(f"{outcome}[log\nOK\nend]"), 2)
                self.assertEqual(diagnostics.count("value=start\n91 passed\nend"), 2)

    def test_uncaptured_output_separates_pytest_parent_and_part_outcome(self):
        """Regression W9/T14. With -vv -s a print can push the result onto its own line."""
        node = "test_parts.py::Cases::test_split"
        for part, totals, code, status, count in (
            ("SUBSKIPPED(index=0) (later)", "1 passed, 1 skipped", 0, "zero_tests", 0),
            ("SUBFAILED(index=0)", "1 failed, 1 passed", 1, "failed", 1),
        ):
            with self.subTest(part=part):
                rows = f"{node} inside part\n{part}\n{node} PASSED"
                self.check_pytest_report(rows, totals, code, status, count)

    def test_interleaved_pytest_workers_have_independent_parents_for_one_node(self):
        """Two workers can run the same node with --dist=each. Neither owns the other's parts."""
        node = "test_pair.py::Cases::test_pair"
        for outcome, totals, code, status, count in (
            ("SUBSKIPPED", "2 passed, 4 skipped", 0, "zero_tests", 0),
            ("SUBFAILED", "4 failed, 2 passed", 1, "failed", 2),
        ):
            with self.subTest(outcome=outcome):
                rows = [node]
                for index in range(2):
                    for worker in ("gw0", "gw1"):
                        rows.append(f"[{worker}] [100%] {outcome}(index='{index}') {node}")
                rows.extend([f"[gw1] [100%] PASSED {node}", f"[gw0] [100%] PASSED {node}"])
                self.check_pytest_report("\n".join(rows), totals, code, status, count)

    def test_pytest_notrun_is_excluded_once_across_verbose_and_short_reports(self):
        """Regression W5/W9. Repeating the reason cannot erase an executed xfail."""
        node = "test_flags.py::test_blocked"
        verbose = f"{node} XFAIL ([NOTRUN] blocked)"
        short = "=== short test summary info ===\n" + f"XFAIL at setup of {node} - [NOTRUN] blocked"
        for rows in (f"{verbose}       [100%]", short):
            with self.subTest(rows=rows):
                self.check_pytest_report(rows, "1 xfailed", 0, "zero_tests", 0)
        ran = "test_flags.py::test_ran"
        both = f"{verbose}\n{ran} XFAIL (expected)\n{short}\nXFAIL {ran} - expected"
        self.check_pytest_report(both, "2 xfailed", 0, "passed", 1)

    def test_fixture_xfails_in_short_reports_without_a_section_heading(self):
        """W9/T13. Fixture reports cannot supply a call or erase a completed one."""
        setup = "XFAIL at setup of test_stage.py::test_blocked - unavailable"
        teardown = "XFAIL at teardown of test_stage.py::test_live - cleanup"
        call = "XFAIL test_stage.py::test_expected - expected"
        for rows, totals, status, count in (
            (setup, "1 xfailed", "zero_tests", 0),
            (teardown, "1 passed, 1 xfailed", "passed", 1),
            (f"{setup}\n{call}\n{teardown}", "1 passed, 3 xfailed", "passed", 2),
        ):
            with self.subTest(rows=rows):
                self.check_pytest_report(rows, totals, 0, status, count)

    @requires_pytest
    def test_pytest_xfails_follow_call_entry_even_with_a_notrun_reason(self):
        """W5/T8. Fixture xfails and a real call can have identical xfailed totals."""
        self.add_pytest_file(
            "test_stage.py",
            """
            import pytest

            @pytest.fixture
            def blocked():
                pytest.xfail("setup unavailable")

            @pytest.fixture
            def cleanup():
                yield
                pytest.xfail("cleanup unavailable")

            def test_setup(blocked):
                print("entered body")

            def test_teardown(cleanup):
                print("entered body")

            @pytest.mark.xfail(reason="[NOTRUN] supplied")
            def test_call():
                print("entered body")
                pytest.fail("expected failure")
        """,
        )
        for case, options, status, count in (
            ("setup", ["-q"], "zero_tests", 0),
            ("teardown", ["-q"], "passed", 1),
            ("call", ["-vv", "-rx"], "passed", 1),
        ):
            with self.subTest(case=case):
                node = f"test_stage.py::test_{case}"
                command = [PYTHON, "-m", "pytest", *PYTEST_OPTIONS, "-s", *options, node]
                _, diagnostics = self.check_report(
                    command, status, count, 0, extra_env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
                )
                self.assertIn("1 xfailed", diagnostics)
                self.assertEqual("entered body" in diagnostics, bool(count))
                if case == "call":
                    self.assertIn("[NOTRUN] supplied", diagnostics)
                if case == "teardown":
                    self.assertIn("1 passed", diagnostics)

    @requires_pytest
    def test_hidden_xfail_reason_and_caller_plugins_in_real_pytest(self):
        """Regression W5/W9. Quiet xfails look alike even when only one body can run."""
        self.add_pytest_file(
            "test_flags.py",
            """
            import os, pytest
            print("caller plugins=" + repr(os.environ.get("PYTEST_PLUGINS")))

            @pytest.mark.xfail(run=False, reason="disabled")
            def test_blocked():
                print("blocked body ran")

            @pytest.mark.xfail(reason="expected")
            def test_live():
                print("live body ran")
                pytest.fail("expected")
        """,
        )
        support = self.repo / "caller plugins"
        support.mkdir()
        (support / "fixture_hook.py").write_text(
            "def pytest_sessionstart(session):\n    print('caller hook loaded')\n"
        )
        # Exercise the installed console scripts from the same environment as
        # the module runner. No ambient plugin or developer config is required.
        for launcher, plugins, case, status, count in (
            ([PYTHON, "-m", "pytest"], None, "blocked", "zero_tests", 0),
            ([PYTHON, "-mpytest"], "fixture_hook", "blocked", "zero_tests", 0),
            ([PYTHON, "-Bm", "pytest"], None, "blocked", "zero_tests", 0),
            ([PYTHON, "-Bqsmpytest"], "", "blocked", "zero_tests", 0),
            ([str(Path(PYTHON).with_name("pytest"))], "fixture_hook", "blocked", "zero_tests", 0),
            ([str(Path(PYTHON).with_name("py.test"))], "", "blocked", "zero_tests", 0),
            ([PYTHON, "-m", "pytest"], "fixture_hook", "live", "passed", 1),
        ):
            with self.subTest(launcher=launcher, plugins=plugins, case=case):
                env = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONPATH": str(support)}
                if plugins is not None:
                    env["PYTEST_PLUGINS"] = plugins
                node = f"test_flags.py::test_{case}"
                command = [*launcher, *PYTEST_OPTIONS, "-s", "-q", node]
                _, diagnostics = self.check_report(command, status, count, 0, extra_env=env)
                self.assertIn(f"caller plugins={plugins!r}", diagnostics)
                self.assertEqual("caller hook loaded" in diagnostics, bool(plugins))
                self.assertIn("1 xfailed", diagnostics)
                self.assertNotIn("[NOTRUN]", diagnostics)
                self.assertNotIn("blocked body ran", diagnostics)
                self.assertEqual("live body ran" in diagnostics, case == "live")

    @requires_subtests
    def test_xpass_with_only_skipped_parts_is_not_an_execution(self):
        """W5/W9. A non-strict XPASS hides skipped parts in both quiet and verbose runs."""
        self.add_pytest_file(
            "test_parts.py",
            """
            import pytest
            @pytest.mark.xfail(strict=False, reason="allowed")
            def test_parts(subtests):
                for part in range(2):
                    with subtests.test(part=part):
                        pytest.skip("unused")

            @pytest.mark.xfail(strict=False, reason="allowed")
            def test_live():
                print("ordinary body ran")
        """,
        )
        for flags, verbosity, case, status, count in (
            ([], "-q", "parts", "zero_tests", 0),
            (["-I", "-B"], "-vv", "parts", "zero_tests", 0),
            ([], "-q", "live", "passed", 1),
        ):
            with self.subTest(flags=flags, case=case):
                node = f"test_parts.py::test_{case}"
                runner = [PYTHON, *flags, "-m", "pytest", *PYTEST_OPTIONS, "-s", verbosity, node]
                _, diagnostics = self.check_report(
                    runner, status, count, 0, extra_env={"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
                )
                self.assertIn("1 xpassed", diagnostics)
                self.assertEqual("ordinary body ran" in diagnostics, case == "live")
                if case == "parts":
                    self.assertIn("2 skipped", diagnostics)
                if flags:
                    self.assertEqual(diagnostics.count("SUBSKIPPED"), 2)
                    self.assertIn(f"{node} XPASS", diagnostics)

    @requires_subtests
    def test_quiet_pytest_groups_parts_and_records_only_matching_totals(self):
        """The observer must distinguish hidden skips, discard stale totals and omit labels."""
        self.add_pytest_file(
            "test_private.py",
            """
            import pytest
            @pytest.mark.parametrize("state", ("skip", "mixed", "fail"))
            def test_private_parts(state, subtests):
                for part in range(2):
                    with subtests.test(msg="private_label", part=part):
                        if state == "skip" or (state == "mixed" and part == 0):
                            pytest.skip("private_reason")
                        if state == "fail":
                            pytest.fail("private_failure")
        """,
        )
        runner = [PYTHON, "-m", "pytest", *PYTEST_OPTIONS, "-q", "--tb=short"]
        skipped = [*runner, "test_private.py::test_private_parts[skip]"]
        # Without a matching observation these are ordinary tests and skips.
        for trailer, status, count in (
            ("", "zero_tests", 0),
            ("1 passed, 1 skipped in 0.01s", "passed", 1),
            ("2 passed, 2 skipped in 0.01s", "passed", 2),
            ("1 passed, 2 skipped, 1 xfailed in 0.01s", "passed", 2),
        ):
            with self.subTest(trailer=trailer):
                command = inspect_observer(skipped, trailer=trailer)
                _, diagnostics = self.check_report(command, status, count, 0)
                self.assertIn("1 passed, 2 skipped", diagnostics)
                self.assertIn("finished batch 84 with counts", diagnostics)
                if trailer:
                    self.assertIn(trailer, diagnostics)
        # Check each contribution before repeating the whole file. Otherwise
        # losing the mixed parent and counting two failures could cancel out.
        for selection, status, count, code in (
            (["test_private.py::test_private_parts[mixed]"], "passed", 1, 0),
            (["test_private.py::test_private_parts[fail]"], "failed", 1, 1),
            (["test_private.py", "test_private.py"], "failed", 4, 1),
        ):
            with self.subTest(selection=selection):
                command = inspect_observer([*runner, "--keep-duplicates", *selection])
                _, diagnostics = self.check_report(command, status, count, code)
                if code:
                    self.assertIn("private_failure", diagnostics)
                    self.assertIn("private_label", diagnostics)
                self.assertIn("finished batch 84 with counts", diagnostics)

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
                command = suite(
                    f"""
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
                """,
                    "-v",
                    no_site=True,
                )
                status, code = ("passed", 0) if outcome == "pass" else ("failed", 1)
                _, diagnostics = self.check_report(command, status, count, code)
                self.assertIn("first description ... ok", diagnostics)
                self.assertIn("part description", diagnostics)
