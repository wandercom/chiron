"""Exercise real local merges and the command-line report."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "harness" / "integrated_check.py"


class IntegratedCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q", "-b", "main")
        self.commit("common", "original")
        self.git("checkout", "-qb", "topic")
        self.commit("topic", "change")
        self.git("checkout", "-q", "main")
        self.commit("base", "today")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Tester", "-c", "user.email=test@example.invalid", *args],
            cwd=self.repo, env=self.env, text=True,
        ).strip()

    def commit(self, path, value):
        (self.repo / path).write_text(value)
        self.git("add", path)
        self.git("commit", "-qm", value)

    def check(self, script, code, status, count, exit_code):
        refs = self.git("show-ref")
        command = [sys.executable, "-c", script]
        run = subprocess.run(
            [sys.executable, CHECK, self.repo, "main", "topic", "--", *command],
            env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(run.returncode, code, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["command"], command)
        self.assertEqual(report["base"], self.git("rev-parse", "main"))
        self.assertEqual(report["head"], self.git("rev-parse", "topic"))
        self.assertEqual(report["status"], status)
        self.assertEqual(report["count"], count)
        self.assertEqual(report["exit_code"], exit_code)
        self.assertEqual(self.git("show-ref"), refs)
        self.assertFalse((self.repo / "topic").exists())
        return report["merged_tree"], run.stderr

    def test_combined_tree(self):
        (self.repo / "base").write_text("dirty")
        tree, log = self.check("""
import subprocess, unittest
from pathlib import Path
print('clone=', Path.cwd(), flush=True)
class Case(unittest.TestCase):
    def test_files(self):
        self.assertEqual(Path('base').read_text(), 'today')
        self.assertEqual(Path('topic').read_text(), 'change')
        self.assertFalse(subprocess.check_output(['git', 'remote']))
        print('tree=', subprocess.check_output(['git', 'write-tree'], text=True))
unittest.main()
""", 0, "passed", 1, 0)
        self.assertIn("tree= " + tree, log)
        self.assertFalse(Path(log.split("clone= ")[1].splitlines()[0]).exists())
        self.assertEqual((self.repo / "base").read_text(), "dirty")

    def test_conflict(self):
        self.commit("common", "base edit")
        self.git("checkout", "-q", "topic")
        self.commit("common", "other edit")
        self.git("checkout", "-q", "main")
        tree, log = self.check("print('unexpected execution')", 2, "conflict", None, None)
        self.assertIsNone(tree)
        self.assertNotIn("unexpected execution", log)

    def test_failure(self):
        self.check("print('1 failed in 0.1s'); exit(7)", 1, "failed", 1, 7)

    def test_empty(self):
        script = "import unittest as u; u.TextTestRunner().run(u.TestSuite())"
        self.check(script, 3, "zero_tests", 0, 0)

    def test_class_fixture_error(self):
        self.check("""
import unittest
class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError('broken fixture')
    def test_unreachable(self):
        pass
unittest.main()
""", 1, "failed", 0, 1)

    def test_diagnostic_after_skip_summary(self):
        self.check("""
import unittest
class Case(unittest.TestCase):
    def test_skip(self):
        self.skipTest('unavailable')
unittest.main(exit=False)
print('1 item')
""", 3, "zero_tests", 0, 0)

    def test_no_collection(self):
        self.check("print('no tests ran in 0.01s'); exit(5)", 3, "zero_tests", 0, 5)

    def test_warning_only_no_collection(self):
        self.check("print('=== 1 warning in 0.01s ==='); exit(5)", 3, "zero_tests", 0, 5)

    def test_warning_only_success_is_unknown(self):
        self.check("print('1 warning in 0.01s')", 4, "unknown_count", None, 0)

    def test_error_only_is_failure(self):
        self.check("print('1 error in 0.01s'); exit(2)", 1, "failed", None, 2)

    def test_logging_after_fixture_skip(self):
        self.check("""
import sys, unittest
class Missing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest('fixture unavailable')
    def test_missing(self):
        pass
class Passing(unittest.TestCase):
    def test_ok(self):
        print('checking', file=sys.stderr)
unittest.main()
""", 0, "passed", 1, 0)

    def test_skipped(self):
        self.check("print('Ran 2 tests in 0.01s\\nOK (skipped=2)')", 3, "zero_tests", 0, 0)

    def test_class_skip_preserves_pass(self):
        for verbosity in (1, 2):
            with self.subTest(verbosity=verbosity):
                self.check(f"""
import unittest
class Passing(unittest.TestCase):
    def test_ok(self):
        pass
class Unavailable(Passing):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest('fixture unavailable')
unittest.main(verbosity={verbosity})
""", 0, "passed", 1, 0)

    def test_skipped_subtests_preserve_sibling_pass(self):
        for verbosity in (1, 2):
            with self.subTest(verbosity=verbosity):
                self.check(f"""
import unittest
class Case(unittest.TestCase):
    def test_ok(self):
        pass
    def test_unavailable(self):
        for i in range(2):
            with self.subTest(i=i):
                self.skipTest('unavailable')
unittest.main(verbosity={verbosity})
""", 0, "passed", 1, 0)

    def test_failure_with_summary_only(self):
        self.check("print('Ran 1 test in 0.01s\\nFAILED (failures=1, skipped=1)'); exit(1)",
                   1, "failed", 1, 1)

    def test_mixed_subtests(self):
        for verbosity in (1, 2):
            for code, status in ((0, "passed"), (1, "failed")):
                with self.subTest(verbosity=verbosity, status=status):
                    self.check(f"""
import unittest
class Case(unittest.TestCase):
    def test_mixed(self):
        with self.subTest(i=1):
            self.skipTest('unavailable')
        with self.subTest(i=2):
            self.assertEqual({code}, 0)
unittest.main(verbosity={verbosity})
""", code, status, 1, code)

    def test_verbose_skips_are_grouped_by_method(self):
        script = """
import unittest
class Case(unittest.TestCase):
    def test_first(self):
        for i in range(2):
            with self.subTest(i=i):
                self.skipTest('unavailable')
    test_second = test_first
"""
        run = "unittest.main(verbosity=2)"
        self.check(script + run, 3, "zero_tests", 0, 0)
        self.check(script + "    def test_ok(self): pass\n" + run, 0, "passed", 1, 0)

    def test_unknown(self):
        self.check("print('done')", 4, "unknown_count", None, 0)
