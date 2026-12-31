"""A-chiron-275 and COMMIT-ALLOWED-PATHS.md, exercised through the trusted CLI.

Each refusal starts with an otherwise committable edit. A false success, missing
diagnostic, moved HEAD or premature staging falsifies the named refusal.
"""

import ast
import itertools
import os
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "commit_allowed_paths.py"


class Checkout(unittest.TestCase):
    temp_parent = None

    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(dir=self.temp_parent)
        self.addCleanup(sandbox.cleanup)
        self.home = Path(sandbox.name)
        self.cli_path = os.environ["PATH"]
        self.root = self.home / "tree"
        self.root.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "LC_ALL": "C",
        }
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.file = self.root / "item"
        self.file.write_text("complete\n")
        self.head = ""

    def git(self, *args, data=None):
        return subprocess.run(
            ["git", *args],
            cwd=self.root,
            env=self.env,
            input=data,
            text=True,
            capture_output=True,
            check=True,
            timeout=10,
        ).stdout

    def invoke(self, *args, trace=None, cwd=None):
        env = self.env.copy()
        env["PATH"] = self.cli_path
        if trace:
            env["GIT_TRACE"] = trace
        # A regression can leave Git blocked opening a FIFO even after the
        # Python process dies. Bound the whole invocation, including Git.
        with subprocess.Popen(
            [sys.executable, "-I", str(SCRIPT), *args],
            cwd=cwd or self.root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        ) as child:
            try:
                stdout, stderr = child.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.communicate()
                raise
            return subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)

    def hook(self, name, body):
        hook = self.root / ".git" / "hooks" / name
        hook.write_text("#!/bin/sh\nset -e\n" + body + "\n")
        hook.chmod(0o755)

    def watch_refusal(self, action=":", *, entry="item"):
        self.reached = self.root / ".git/reached"
        self.staged = self.root / ".git/staged"
        self.hook("pre-commit", "echo veto >&2\ntouch .git/reached\nexit 1")
        self.watch_staging(action, entry=entry)

    def watch_staging(self, action=":", *, entry="item"):
        # A status refresh can also fire this hook. Compare the entry with its
        # starting state to catch even partial staging that is later rolled back.
        initial = self.git("ls-files", "--stage", "--", entry).rstrip("\n")
        self.hook(
            "post-index-change",
            f"""
if test ! -f .git/staged &&
    test "$(git ls-files --stage -- {shlex.quote(entry)})" != {shlex.quote(initial)}; then
    touch .git/staged
    {action}
fi""",
        )

    def refs(self):
        return self.git("for-each-ref", "--format=%(objectname)", "refs/heads/main").strip()

    def seed_tracked(self, name, contents="original"):
        """Give Git a real rename source in HEAD and an independent unstaged edit."""
        self.other = self.root / name
        self.other.write_text(contents)
        self.file.write_text("initial")
        self.git("add", "--", "item", name)
        self.git("commit", "-qm", "seed")
        self.head = self.refs()
        self.file.write_text("complete\n")

    def reject(self, diagnostic, *paths, trace=None, before_stage=True):
        index = self.git("ls-files", "-svz")
        result = self.invoke("-m", "update", "--", "item", *paths, trace=trace)
        self.assertEqual(result.returncode, 1, result)
        self.assertIn(diagnostic, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.refs(), self.head)
        self.assertEqual(self.file.read_text(), "complete\n")
        if before_stage:
            self.assertEqual(self.git("ls-files", "-svz"), index)
        return result

    def assert_path_diagnostic(self, stderr, *names):
        # Commas can be part of a name. Check the quoted spelling as well as
        # the multiset so neither escaped substitutes nor duplicates pass.
        label = "refused path " if len(names) == 1 else "refused paths "
        prefix, marker, payload = stderr.partition(label)
        self.assertEqual(marker, label, stderr)
        self.assertNotIn("refused path", prefix)
        payload = payload.strip()
        try:
            reported = ast.literal_eval(f"[{payload}]")
        except (ValueError, SyntaxError):
            self.fail(f"Malformed refusal diagnostic: {stderr!r}")
        self.assertCountEqual(reported, names, stderr)
        self.assertEqual(payload, ", ".join(map(repr, reported)))

    def reject_paths(self, *names, allowed=None, before_stage=True):
        listed = names if allowed is None else allowed
        result = self.reject("refused path", *listed, before_stage=before_stage)
        self.assert_path_diagnostic(result.stderr, *names)
        return result

    def assert_initial_refusal(self, *names, allowed=None):
        """A seeded edit must still be unstaged and the veto hook untouched."""
        # Fixture staging is complete. Watch every path, including an
        # offending file that might be staged and then restored before exit.
        self.watch_refusal(entry=".")
        entries = os.listdir(self.root)
        result = self.reject_paths(*names, allowed=allowed)
        self.assertFalse(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.git("show", ":item"), "initial")
        self.assertIn("item", self.git("diff", "--name-only", "-z").split("\0"))
        self.assertCountEqual(os.listdir(self.root), entries)
        return result

    def success(self, *args, trace=None):
        result = self.invoke(*args, trace=trace)
        self.assertEqual(result.returncode, 0, result)
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), self.head)
        self.assertEqual(self.git("log", "-1", "--format=%B").strip(), "full update")
        self.assertIn(self.git("rev-parse", "--short", "HEAD").strip(), result.stdout)
        self.assertIn("full update", result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")
        return result


class SocketTests(Checkout):
    # A short checkout path lets bind create the socket in place, even across mounts.
    temp_parent = "/tmp"

    def test_listed_socket_is_not_a_regular_file(self):
        with socket.socket(socket.AF_UNIX) as endpoint:
            try:
                endpoint.bind(str(self.root / "endpoint"))
            except PermissionError:
                self.skipTest("sandbox denies Unix socket creation")
            self.reject_paths("endpoint")


class EnumerationTests(Checkout):
    def test_help_flags_print_usage_and_exit_successfully(self):
        for flag in ("-h", "--help"):
            with self.subTest(flag=flag):
                result = self.invoke(flag)
                self.assertEqual(result.returncode, 0, result)
                usage = result.stdout + result.stderr
                self.assertIn("usage", usage.lower())
                self.assertIn("-m", usage)
                self.assertIn("--", usage)
                self.assertNotIn("Traceback", usage)
                self.assertFalse(self.refs())
                self.assertFalse(self.git("ls-files"))

    def test_empty_checkout_reports_nothing_to_commit_without_history(self):
        self.file.unlink()
        result = self.invoke("-m", "empty", "--", "item")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("nothing to commit", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.refs())
        self.assertFalse(self.git("ls-files"))
        self.assertFalse(self.file.exists())

    def test_invalid_arguments_never_run_git(self):
        self.assertTrue(SCRIPT.is_file(), SCRIPT)
        cases = [(), ("--", "item")]
        for flag in ("-m", "--message"):
            cases.extend([(flag,), (flag, "--", "item")])
            for tail in [(), ("--",), ("item",), ("item", "--", "item")]:
                cases.append((flag, "edit", *tail))
        trace = self.home / "git.trace"
        for args in cases:
            with self.subTest(args=args):
                result = self.invoke(*args, trace=str(trace))
                self.assertEqual(result.returncode, 2, result)
                self.assertIn("usage", result.stderr.lower())
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(trace.exists() and trace.stat().st_size)
                self.assertFalse(self.refs())
                self.assertFalse(self.git("ls-files"))

    def test_subdirectory_cannot_authorize_root_edit(self):
        folder = self.root / "box"
        folder.mkdir()
        self.file.rename(folder / "item")
        result = self.invoke("-m", "edit", "--", "item", cwd=folder)
        self.assertEqual(result.returncode, 1, result)
        self.assertTrue(result.stderr.strip())
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.refs())
        self.assertFalse(self.git("ls-files"))

    def test_git_cannot_write_locked_index(self):
        lock = self.root / ".git/index.lock"
        lock.write_text("busy")
        self.hook("pre-commit", "touch .git/reached; exit 1")
        result = self.invoke("-m", "edit", "--", "item")
        self.assertEqual(result.returncode, 1, result)
        self.assertTrue(result.stderr.strip())
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.refs())
        self.assertFalse(self.git("ls-files"))
        self.assertEqual(lock.read_text(), "busy")
        self.assertFalse((self.root / ".git/reached").exists())

    def test_directory_and_glob_do_not_authorize_child(self):
        (self.root / "box").mkdir()
        (self.root / "box/note").write_text("extra")
        for entry in ("box", "box/*", "item"):
            with self.subTest(entry=entry):
                self.reject_paths("box/note", allowed=(entry,))

    def test_extra_pipe_hidden_from_status(self):
        (self.root / "box").mkdir()
        os.mkfifo(self.root / "box/pipe")
        self.assertNotIn("pipe", self.git("status", "--porcelain"))
        self.reject_paths("box/pipe", allowed=())

    def test_pipe_symlink_and_unlisted_file_share_one_refusal(self):
        self.seed_tracked("stable")
        os.mkfifo(self.root / "pipe")
        (self.root / "pointer").symlink_to("item")
        (self.root / "extra").write_text("outside\n")
        records = self.git("status", "--porcelain", "-z", "-uall")
        self.assertNotIn("pipe", records)
        self.assertIn("?? extra\0", records)
        self.assertIn("?? pointer\0", records)

        result = self.assert_initial_refusal(
            "extra", "pipe", "pointer", allowed=("pipe", "pointer")
        )
        self.assertIn("refused paths 'extra', 'pipe', 'pointer'", result.stderr)
        self.assertTrue((self.root / "pipe").is_fifo())
        self.assertEqual(os.readlink(self.root / "pointer"), "item")
        self.assertEqual((self.root / "extra").read_text(), "outside\n")

    def test_ignored_directory_still_requires_read_access(self):
        (self.root / ".git/info/exclude").write_text("closed/\n")
        closed = self.root / "closed"
        closed.mkdir()
        self.addCleanup(closed.chmod, 0o700)
        closed.chmod(0)
        if os.access(closed, os.R_OK):
            self.skipTest("process can read mode-zero directories")
        self.reject("closed")

    def test_status_warning_survives_trace_suppression(self):
        broken = self.home / "excludes"
        broken.symlink_to(broken)
        self.git("config", "core.excludesFile", str(broken))
        status = subprocess.run(
            ["git", "status", "--porcelain", "-z"],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        self.assertIn("warning:", status.stderr)
        self.reject("warning:", trace="1")

    def test_staged_link_disguised_as_regular_file(self):
        self.git("config", "core.symlinks", "false")
        (self.root / "alias").write_text("item")
        blob = self.git("hash-object", "-w", "alias").strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{blob},alias")
        self.assertTrue(self.git("ls-files", "-s", "alias").startswith("120000 "))
        self.reject_paths("alias")

    def test_index_becomes_symlink_during_add_while_disk_stays_regular(self):
        # Neither the file contents nor Git's added status reveal the mode change.
        self.git("config", "core.symlinks", "false")
        self.watch_refusal('git update-index --cacheinfo "120000,$(git rev-parse :item),item"')
        self.reject_paths("item", allowed=(), before_stage=False)
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertTrue(self.git("ls-files", "-s", "item").startswith("120000 "))
        self.assertFalse(self.file.is_symlink())
        self.assertFalse(self.reached.exists())

    def test_untracked_symlink(self):
        (self.root / "pointer").symlink_to("item")
        self.reject_paths("pointer")

    def test_conflicted_index(self):
        ids = [self.git("hash-object", "-w", "--stdin", data=s).strip() for s in "abc"]
        stages = "".join(f"100644 {oid} {i}\tclash\n" for i, oid in enumerate(ids, 1))
        self.git("update-index", "--index-info", data=stages)
        (self.root / "clash").write_text("resolution")
        self.reject_paths("clash")


class LoopingParentTests(Checkout):
    """Following a looping ancestor first would hide the affected paths behind ELOOP."""

    def setUp(self):
        super().setUp()
        self.folder = self.root / "folder"
        (self.folder / "book").mkdir(parents=True)
        self.child = "folder/book/hidden"
        self.seed_tracked(self.child, "kept\n")

    def assert_preserved(self):
        self.assertEqual(os.readlink(self.folder), "folder")
        self.assertEqual(self.git("show", ":" + self.child), "kept\n")
        self.assertEqual((self.home / "saved/book/hidden").read_text(), "kept\n")
        self.assertEqual((self.root / "extra").read_text(), "unlisted\n")

    def test_looping_ancestor_reports_link_hidden_grandchild_and_extra(self):
        self.git("update-index", "--assume-unchanged", self.child)
        self.folder.rename(self.home / "saved")
        self.folder.symlink_to("folder", target_is_directory=True)
        (self.root / "extra").write_text("unlisted\n")
        records = self.git("status", "--porcelain", "-z", "-uall")
        self.assertNotIn(self.child, records)
        self.assertIn("?? folder\0", records)

        self.assert_initial_refusal("folder", self.child, "extra", allowed=("folder", self.child))
        self.assert_preserved()

    def test_new_loop_and_pipe_after_staging_do_not_mask_either_hidden_path(self):
        self.git("update-index", "--skip-worktree", self.child)
        self.watch_refusal(
            "mv folder ../saved\nln -s folder folder\nmkfifo pipe\necho unlisted > extra"
        )
        self.reject_paths("folder", self.child, "extra", "pipe", allowed=(), before_stage=False)
        self.assertTrue(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertIn(f"S {self.child}\0", self.git("ls-files", "-v", "-z"))
        self.assertTrue((self.root / "pipe").is_fifo())
        self.assert_preserved()


class SpecialGitInputTests(Checkout):
    """Git can wait forever on an active input. These pipes have no writer."""

    def setUp(self):
        super().setUp()
        (self.root / "box").mkdir()
        self.seed_tracked("box/note")
        self.other.write_text("new contents\n")

    def assert_unsafe_input(self, name, *, during_add=False):
        pipe = self.root / name
        index = self.git("ls-files", "-svz")
        allowed = ["item", "box/note"]
        if during_add:
            self.watch_refusal(f"mkfifo {shlex.quote(name)}")
        else:
            self.watch_refusal(entry=".")
            os.mkfifo(pipe)
            allowed.append(name)
        # Only the time-bounded CLI should run with the unsafe input present.
        result = self.invoke("-m", "update", "--", *allowed)
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("cannot verify checkout with special Git input", result.stderr)
        self.assertIn(name, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(pipe.is_fifo())
        pipe.unlink()

        self.assertEqual(self.refs(), self.head)
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.staged.exists(), during_add)
        self.assertEqual(self.file.read_text(), "complete\n")
        self.assertEqual(self.other.read_text(), "new contents\n")
        if during_add:
            self.assertEqual(self.git("show", ":item"), "complete\n")
        else:
            self.assertEqual(self.git("ls-files", "-svz"), index)

    def test_ignore_pipe_at_checkout_root_blocks_staging(self):
        self.assert_unsafe_input(".gitignore")

    def test_attributes_pipe_in_active_directory_blocks_staging(self):
        self.assert_unsafe_input("box/.gitattributes")

    def test_ignoring_the_input_filename_does_not_disable_attribute_processing(self):
        # Git still consults the file for box/note. Only ignoring the whole
        # directory would take it out of the scan.
        (self.root / ".git/info/exclude").write_text("/box/.gitattributes\n")
        self.assertEqual(
            self.git("check-ignore", "--no-index", "box", "box/.gitattributes"),
            "box/.gitattributes\n",
        )
        self.assert_unsafe_input("box/.gitattributes")

    def test_ignore_pipe_appearing_after_staging_blocks_commit(self):
        self.assert_unsafe_input("box/.gitignore", during_add=True)

    def test_pipes_inside_an_ignored_directory_are_inactive(self):
        (self.root / ".git/info/exclude").write_text("/ignored/\n")
        directory = self.root / "ignored"
        directory.mkdir()
        pipes = [directory / ".gitignore", directory / ".gitattributes"]
        for pipe in pipes:
            os.mkfifo(pipe)

        self.success("-m", "full update", "--", "item", "box/note")
        self.assertEqual(self.git("show", "HEAD:item"), "complete\n")
        self.assertEqual(self.git("show", "HEAD:box/note"), "new contents\n")
        for pipe in pipes:
            self.assertTrue(pipe.is_fifo())


class MetadataTests(Checkout):
    def setUp(self):
        super().setUp()
        self.entry = self.root / "box/.git"
        self.entry.parent.mkdir()
        # A veto makes reaching the hook visible even when the CLI also exits 1.
        self.hook("pre-commit", "touch .git/reached; exit 1")

    def assert_refused_before_add(self):
        self.reject_paths("box/.git", allowed=())
        self.assertFalse((self.root / ".git/reached").exists())

    def test_nested_git_fifo_without_writer(self):
        os.mkfifo(self.entry)
        self.assertNotIn("box", self.git("status", "--porcelain", "-uall"))
        self.assert_refused_before_add()
        self.assertTrue(self.entry.is_fifo())

    def test_nested_git_link_to_valid_metadata(self):
        self.entry.symlink_to(self.root / ".git", target_is_directory=True)
        self.assert_refused_before_add()
        self.assertTrue(self.entry.is_symlink())

    def test_nested_git_ordinary_file(self):
        self.entry.write_text("ordinary\n")
        self.assert_refused_before_add()

    def test_nested_git_unresolved_pointer(self):
        self.entry.write_text("gitdir: missing\n")
        self.assert_refused_before_add()

    def test_nested_git_invalid_directory(self):
        self.entry.mkdir()
        self.assert_refused_before_add()

    def test_ignored_invalid_git_directory_still_scanned(self):
        (self.root / ".git/info/exclude").write_text("box/.git/\n")
        closed = self.entry / "closed"
        closed.mkdir(parents=True)
        self.addCleanup(closed.chmod, 0o700)
        closed.chmod(0)
        if os.access(closed, os.R_OK):
            self.skipTest("process can read mode-zero directories")
        self.reject("box/.git/closed")

    def test_nested_git_fifo_appearing_during_add(self):
        self.watch_staging("mkfifo box/.git")
        self.reject_paths("box/.git", allowed=(), before_stage=False)
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertTrue(self.entry.is_fifo())
        self.assertFalse((self.root / ".git/reached").exists())


class ListingTests(Checkout):
    """T13. Remove a terminator or rename source from an otherwise real Git listing."""

    def truncate_listing(self, command, *, after_stage=False, suffix=b"\0"):
        # Restore PATH before delegating so Git and its hooks see the real tools.
        wrapper = self.home / "git"
        wait_for_stage = 'test -f .git/staged || exec git "$@"\n' if after_stage else ""
        # Leave stdin available for Git's NUL-delimited check-ignore input.
        fault = self.home / "truncate.py"
        wrapper.write_text(
            "#!/bin/sh\n"
            f"export PATH={shlex.quote(self.env['PATH'])}\n"
            f"{wait_for_stage}"
            f'case " $* " in *" {command} "*) ;; *) exec git "$@" ;; esac\n'
            f'exec {shlex.quote(sys.executable)} -I {shlex.quote(str(fault))} "$@"\n'
        )
        fault.write_text(
            f"suffix = {suffix!r}\n"
            """import os
import subprocess
import sys

listing = subprocess.run(
    ["git", *sys.argv[1:]], stdout=subprocess.PIPE,
    env={key: os.environ[key] for key in ("PATH", "HOME", "GIT_CONFIG_NOSYSTEM", "LC_ALL")},
    timeout=10,
)
if listing.returncode:
    sys.exit(listing.returncode)
if not listing.stdout.endswith(suffix):
    sys.exit("missing expected Git listing suffix")
sys.stdout.buffer.write(listing.stdout[:-len(suffix)])
"""
        )
        wrapper.chmod(0o755)
        self.cli_path = str(self.home) + os.pathsep + self.env["PATH"]

    def assert_truncated_after_stage(self, command, source):
        self.watch_refusal()
        self.truncate_listing(command, after_stage=True)
        self.reject(f"cannot verify truncated Git {source}", before_stage=False)
        self.assertTrue(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.git("show", ":item"), "complete\n")

    def test_truncated_status_after_staging_leaves_item_staged(self):
        self.assert_truncated_after_stage("status", "status")

    def test_truncated_index_after_staging_leaves_item_staged(self):
        self.assert_truncated_after_stage("ls-files", "index")

    def test_truncated_status_refused_before_staging(self):
        (self.root / "extra").write_text("second record")
        self.truncate_listing("status")
        self.reject("cannot verify truncated Git status", "extra")

    def test_truncated_index_refused_before_staging(self):
        (self.root / "stable").write_text("first record")
        self.file.write_text("partial")
        self.git("add", "stable", "item")
        self.file.write_text("complete\n")
        self.truncate_listing("ls-files")
        self.reject("cannot verify truncated Git index", "stable")

    def test_rename_without_source_is_malformed_despite_final_nul(self):
        self.seed_tracked("source")
        self.git("mv", "source", "target")
        records = self.git("status", "--porcelain", "--renames", "-z")
        self.assertTrue(records.endswith("R  target\0source\0"), records)
        self.truncate_listing("status", suffix=b"source\0")
        self.reject("cannot verify malformed Git rename", "source", "target")
        self.assertEqual((self.root / "target").read_text(), "original")

    def test_truncated_ignored_paths_block_each_check(self):
        (self.root / ".git/info/exclude").write_text("/pipe\n")
        os.mkfifo(self.root / "pipe")
        self.assertEqual(self.git("check-ignore", "-z", "--stdin", data="pipe\0"), "pipe\0")
        self.truncate_listing("check-ignore")
        self.reject("cannot verify truncated Git ignored paths")
        self.assert_truncated_after_stage("check-ignore", "ignored paths")
        self.assertTrue((self.root / "pipe").is_fifo())

    def test_empty_index_then_complete_listings_and_empty_status(self):
        self.assertEqual(self.git("ls-files", "-z"), "")
        self.assertEqual(self.git("status", "--porcelain", "-z"), "?? item\0")
        result = self.invoke("-m", "first", "--", "item")
        self.assertEqual(result.returncode, 0, result)
        self.assertIn("first", result.stdout)
        self.assertEqual(self.git("show", "HEAD:item"), "complete\n")
        self.assertEqual(self.git("ls-files", "-z"), "item\0")
        self.assertEqual(self.git("status", "--porcelain", "-z"), "")
        self.head = self.refs()
        self.reject("nothing to commit")


class RenameHistoryTests(Checkout):
    """C8 regressions. Git may repeat a name or omit the destination of a move."""

    def setUp(self):
        super().setUp()
        self.seed_tracked("README.md")

    def test_recreated_source_cannot_hide_a_staged_rename(self):
        self.git("mv", "README.md", "Handbook.md")
        self.other.write_text("replacement")
        status = ("status", "--porcelain", "--renames", "-z", "-uall")
        records = self.git(*status)
        self.assertIn("R  Handbook.md\0README.md\0", records)
        self.assertIn("?? README.md\0", records)
        self.assert_initial_refusal("README.md", "Handbook.md")
        self.assertEqual(self.git(*status), records)
        self.assertEqual(self.other.read_text(), "replacement")
        self.assertEqual((self.root / "Handbook.md").read_text(), "original")

    def stage_guide(self):
        source = self.root / "Guide, draft.md"
        target = self.root / "Handbook, final.md"
        source.write_text("chapter\n")
        self.git("add", "--", source.name)
        return source, target

    def test_unstaged_move_of_staged_addition_finds_only_the_matching_blob(self):
        source, target = self.stage_guide()
        source.rename(target)
        unrelated = self.root / "Notes, final.md"
        unrelated.write_text("another\n")
        records = self.git("status", "--porcelain", "--renames", "-z", "-uall")
        self.assertIn(f"AD {source.name}\0", records)
        self.assertIn(f"?? {target.name}\0", records)
        # A comparison that writes even the unmatched blob leaves evidence
        # in the object store despite an unchanged index.
        objects = ("cat-file", "--batch-all-objects", "--batch-check=%(objectname)")
        before = self.git(*objects)
        self.assertNotIn(self.git("hash-object", unrelated.name).strip(), before.splitlines())

        self.assert_initial_refusal(
            source.name, target.name, allowed=(source.name, unrelated.name, target.name)
        )
        self.assertEqual(self.git(*objects), before)
        self.assertFalse(source.exists())
        self.assertEqual(target.read_text(), "chapter\n")
        self.assertEqual(unrelated.read_text(), "another\n")

    def test_changed_index_blob_matches_the_move_instead_of_a_copy_of_head(self):
        # HEAD and the index disagree. The file that disappeared from the
        # worktree had the staged bytes, while Earlier.md has the old ones.
        self.other.write_text("revised draft\n")
        self.git("add", "--", "README.md")
        moved = self.other.rename(self.root / "Handbook.md")
        (self.root / "Earlier.md").write_text("original")
        self.assertIn("MD README.md\0", self.git("status", "--porcelain", "-z"))

        self.assert_initial_refusal(
            "README.md", "Handbook.md", allowed=("README.md", "Earlier.md", "Handbook.md")
        )
        self.assertEqual(moved.read_text(), "revised draft\n")
        self.assertEqual(self.git("show", ":README.md"), "revised draft\n")

    def test_missing_staged_addition_with_no_match_names_only_the_source(self):
        source, other = self.stage_guide()
        source.unlink()
        # The size and status look like an exact move. The contents differ.
        other.write_text("another\n")
        self.assert_initial_refusal(source.name, allowed=(source.name, other.name))
        self.assertFalse(source.exists())
        self.assertEqual(other.read_text(), "another\n")

    def move_guide_with_staged_copy(self):
        source, target = self.stage_guide()
        copy = self.root / "Archive.md"
        copy.write_bytes(source.read_bytes())
        self.git("add", "--", copy.name)
        source.rename(target)
        return source, target, copy

    def test_unlisted_destination_does_not_implicate_a_separately_staged_copy(self):
        source, target, copy = self.move_guide_with_staged_copy()
        # The unlisted file is already an offense, but ignoring its contents
        # would leave only the innocent, independently staged match.
        self.assert_initial_refusal(source.name, target.name, allowed=(source.name, copy.name))
        self.assertEqual(self.git("show", ":" + copy.name), "chapter\n")
        self.assertEqual(target.read_text(), "chapter\n")

    def test_all_untracked_matches_take_precedence_over_a_staged_copy(self):
        source, target, copy = self.move_guide_with_staged_copy()
        second = self.root / "Other, draft.md"
        second.write_bytes(target.read_bytes())
        # Both destinations are explicitly allowed. Only exact contents
        # implicate either one, and no observation can choose between them.
        self.assert_initial_refusal(
            source.name,
            target.name,
            second.name,
            allowed=(second.name, source.name, copy.name, target.name),
        )
        self.assertEqual(target.read_text(), "chapter\n")
        self.assertEqual(second.read_text(), "chapter\n")

    def test_unstaged_move_after_add_refuses_both_names_before_the_commit_hook(self):
        source, target = self.stage_guide()
        self.watch_refusal(f"mv {shlex.quote(source.name)} {shlex.quote(target.name)}")
        self.reject_paths(source.name, target.name, before_stage=False)
        self.assertTrue(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertEqual(self.git("show", ":" + source.name), "chapter\n")
        self.assertFalse(source.exists())
        self.assertEqual(target.read_text(), "chapter\n")

    def test_intent_to_add_move_keeps_both_comma_names(self):
        source, target = self.stage_guide()
        source.rename(target)
        self.git("add", "--intent-to-add", "--", target.name)
        status = ("status", "--porcelain", "--renames", "-z", "-uall")
        records = self.git(*status)
        self.assertIn(f"A  {source.name}\0", records)
        self.assertIn(f" R {target.name}\0{source.name}\0", records)
        self.assert_initial_refusal(source.name, target.name)
        self.assertEqual(self.git(*status), records)
        self.assertFalse(source.exists())
        self.assertEqual(target.read_text(), "chapter\n")


class HistoryTests(Checkout):
    def setUp(self):
        super().setUp()
        self.seed_tracked("stable")

    def test_ignorecase_ordinary_uppercase_git_refused_before_staging(self):
        self.git("config", "core.ignorecase", "true")
        entry = self.root / "box/.GIT"
        entry.parent.mkdir()
        entry.write_text("ordinary\n")
        self.assert_initial_refusal("box/.GIT", allowed=())
        self.assertEqual(entry.read_text(), "ordinary\n")

    def test_ignorecase_genuine_uppercase_git_file_is_allowed(self):
        self.git("config", "core.ignorecase", "true")
        metadata = self.home / "metadata"
        self.git("init", "-q", "--bare", str(metadata))
        entry = self.root / "box/.GIT"
        entry.parent.mkdir()
        # Keep box tracked so Git does not report an untracked nested repository.
        (entry.parent / "keep").write_text("tracked")
        self.git("add", "box/keep")
        self.git("commit", "-qm", "track box", "--only", "box/keep")
        self.head = self.refs()
        entry.write_text(f"gitdir: {metadata}\n")
        self.git("rev-parse", "--resolve-git-dir", "box/.GIT")
        self.success("-m", "full update", "--", "item")
        self.assertEqual(self.git("show", "HEAD:item"), "complete\n")
        self.assertEqual(self.git("diff", "--name-only", self.head, "HEAD"), "item\n")
        self.assertEqual(entry.read_text(), f"gitdir: {metadata}\n")

    def test_staged_deletion_and_listed_replacement(self):
        self.git("rm", "-q", "stable")
        self.other.write_text("replacement")
        records = self.git("status", "--porcelain", "-z", "-uall").split("\0")
        self.assertIn("D  stable", records)
        self.assertIn("?? stable", records)
        self.assert_initial_refusal("stable")
        self.assertEqual(self.other.read_text(), "replacement")
        self.assertEqual(self.git("diff", "--cached", "--name-status"), "D\tstable\n")

    def test_independent_additions_with_intent_to_add_commit_complete_files(self):
        # Same literal names as the move, but the staged addition still exists.
        # Two columns in one record are not two records for the same path.
        guide = self.root / "Guide, draft.md"
        handbook = self.root / "Handbook, final.md"
        guide.write_text("draft\n")
        self.git("add", "--", guide.name)
        guide.write_text("complete guide\n")
        handbook.write_text("independent\n")
        self.git("add", "--intent-to-add", "--", handbook.name)
        records = self.git("status", "--porcelain", "--renames", "-z").split("\0")
        self.assertIn(f"AM {guide.name}", records)
        self.assertIn(f" A {handbook.name}", records)
        self.success("-m", "full update", "--", "item", guide.name, handbook.name)
        self.assertEqual(self.git("show", "HEAD:item"), "complete\n")
        self.assertEqual(self.git("show", f"HEAD:{guide.name}"), "complete guide\n")
        self.assertEqual(self.git("show", f"HEAD:{handbook.name}"), "independent\n")

    def test_generated_literal_paths_round_trip_through_status_and_index(self):
        # One batch stresses NUL framing even when a name looks like another record.
        # macOS Git otherwise rewrites decomposed names before reporting status.
        self.git("config", "core.precomposeunicode", "false")
        pieces = ("", "-", "--", "?? ", " M ", "\t", "\n", "e\u0301", "[1]", "x" * 100)
        names = [f"{left}part{right}" for left, right in itertools.product(pieces, repeat=2)]
        for i, name in enumerate(names):
            (self.root / name).write_text(str(i))
        self.success("--message", "full update", "--", "item", *reversed(names))
        expected = {"item", "stable", *names}
        self.assertEqual(set(self.git("ls-files", "-z").split("\0")[:-1]), expected)
        tree = self.git("ls-tree", "-rz", "--name-only", "HEAD")
        self.assertEqual(set(tree.split("\0")[:-1]), expected)

    def test_ignored_nested_git_fifo_is_allowed(self):
        (self.root / "box").mkdir()
        pipe = self.root / "box/.git"
        os.mkfifo(pipe)
        (self.root / ".git/info/exclude").write_text("box/.git\n")
        self.success("-m", "full update", "--", "item")
        self.assertTrue(pipe.is_fifo())
        self.assertEqual(self.git("show", "HEAD:item"), "complete\n")

    def test_recognized_git_file_at_checkout_root(self):
        metadata = self.home / "metadata"
        self.git("init", "-q", "--separate-git-dir", str(metadata))
        self.assertTrue((self.root / ".git").is_file())
        self.git("rev-parse", "--resolve-git-dir", ".git")
        self.success("-m", "full update", "--", "item")
        self.assertEqual(self.git("show", "HEAD:item"), "complete\n")

    def test_ignored_nested_repository_metadata_is_not_scanned(self):
        (self.root / ".git/info/exclude").write_text("box/\n")
        self.git("init", "-q", "box")
        self.git("rev-parse", "--resolve-git-dir", "box/.git")
        closed = self.root / "box/.git/closed"
        closed.mkdir()
        self.addCleanup(closed.chmod, 0o700)
        closed.chmod(0)
        if os.access(closed, os.R_OK):
            self.skipTest("process can read mode-zero directories")
        self.success("-m", "full update", "--", "item")

    def test_exact_files_and_new_parent(self):
        self.file.write_text("partial")
        self.git("add", "item")
        self.file.write_text("complete\n")
        name = "new/two words"
        (self.root / "new").mkdir()
        (self.root / name).write_text("added")
        (self.root / ".git/info/exclude").write_text("ignored*\n")
        os.mkfifo(self.root / "ignored-pipe")
        (self.root / "ignored-note").write_text("private")
        self.hook("pre-commit", "echo ran >> .git/visits")
        self.hook("pre-push", "touch .git/pushed; exit 1")
        remote = self.home / "remote.git"
        self.git("init", "--bare", "-q", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("config", "push.default", "current")
        result = self.success("-m", "full update", "--", "item", name, "stable", trace="1")
        self.assertIn("git commit", result.stderr)
        self.assertNotIn("git status", result.stderr)
        self.assertEqual((self.root / ".git/visits").read_text(), "ran\n")
        self.assertFalse((self.root / ".git/pushed").exists())
        self.assertFalse(self.git("ls-remote", "origin"))
        self.assertEqual(self.git("show", "HEAD:item"), "complete\n")
        self.assertEqual(self.git("show", f"HEAD:{name}"), "added")
        self.assertEqual(self.git("show", "HEAD:stable"), "original")
        self.assertEqual(
            self.git("ls-tree", "-r", "--name-only", "HEAD").splitlines(), ["item", name, "stable"]
        )

    def test_other_stderr_trace_values_keep_commit_trace(self):
        for trace in ("2", "true", "yes"):
            with self.subTest(trace=trace):
                self.file.write_text(trace)
                result = self.success("--message", "full update", "--", "item", trace=trace)
                self.assertIn("git commit", result.stderr)
                self.assertNotIn("git status", result.stderr)
                self.assertEqual(self.git("show", "HEAD:item"), trace)
                self.head = self.refs()

    def test_file_trace_still_records_status(self):
        log = self.home / "trace"
        self.success("-m", "full update", "--", "item", trace=str(log))
        self.assertIn("git status", log.read_text())
        self.assertIn("git commit", log.read_text())

    def test_clean_checkout(self):
        self.git("restore", "item")
        result = self.invoke("-m", "update", "--", "item")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("nothing to commit", result.stderr)
        self.assertEqual(self.refs(), self.head)

    def test_case_move_of_unchanged_tracked_file_is_not_a_clean_checkout(self):
        # An early exit on empty status loses a move with no content changes.
        self.git("restore", "item")
        self.git("config", "core.ignorecase", "true")
        self.hook("pre-commit", "touch .git/reached; exit 1")
        moved = self.other.rename(self.root / "Stable")
        status = self.git("status", "--porcelain", "-z")
        if self.other.exists():
            self.assertTrue(self.other.samefile(moved))
            self.assertEqual(status, "")
        else:
            self.assertIn(" D stable\0", status)
        index = self.git("ls-files", "-svz")
        result = self.invoke("-m", "edit", "--", "stable", "Stable")
        self.assertEqual(result.returncode, 1, result)
        self.assert_path_diagnostic(result.stderr, "stable", "Stable")
        self.assertNotIn("nothing to commit", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.refs(), self.head)
        self.assertEqual(self.git("ls-files", "-svz"), index)
        self.assertFalse((self.root / ".git/reached").exists())
        self.assertIn("Stable", {entry.name for entry in self.root.iterdir()})
        self.assertEqual(moved.read_text(), "original")

    def test_extra_tracked_before_and_after_git_add(self):
        self.other.write_text("extra")
        self.reject_paths("stable", allowed=())
        self.git("add", "stable")
        self.reject_paths("stable", allowed=())

    def test_listed_deletion(self):
        self.other.unlink()
        # The contract uses the singular even though an authorized edit is pending.
        result = self.assert_initial_refusal("stable")
        self.assertIn("refused path 'stable'", result.stderr)
        self.assertFalse(self.other.exists())

    def test_separate_listed_addition_does_not_excuse_a_staged_deletion(self):
        self.git("rm", "-q", "stable")
        (self.root / "fresh").write_text("unrelated\n")
        self.git("add", "fresh")
        records = self.git("status", "--porcelain", "--renames", "-z").split("\0")
        self.assertIn("D  stable", records)
        self.assertIn("A  fresh", records)
        self.reject_paths("stable", allowed=("stable", "fresh"))
        self.assertFalse(self.other.exists())
        self.assertEqual(self.git("show", ":fresh"), "unrelated\n")

    def test_listed_move_even_without_rename_detection(self):
        self.git("mv", "stable", "moved")
        self.reject_paths("stable", "moved")
        self.git("config", "status.renames", "false")
        self.reject_paths("stable", "moved")

    def test_tracked_file_replaced_by_link(self):
        self.other.unlink()
        self.other.symlink_to("item")
        self.reject_paths("stable")

    def test_hidden_content_and_mode_mismatches_preserve_flags(self):
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                self.git("update-index", "--" + flag, "stable")
                self.other.write_text("modified")
                self.reject_paths("stable")
                self.other.write_text("original")
                self.other.chmod(0o755)
                self.reject_paths("stable")
                self.other.unlink()
                self.reject_paths("stable")
                self.other.write_text("original")
                self.other.chmod(0o644)
                self.git("update-index", "--no-" + flag, "stable")

    def test_unchanged_hidden_entries_are_allowed(self):
        self.git("update-index", "--skip-worktree", "stable")
        self.success("-m", "full update", "--", "item")
        self.assertEqual(self.git("ls-files", "-v", "stable"), "S stable\n")

    def test_literal_name_does_not_expand_to_ignored_sibling(self):
        (self.root / "part[1]").write_text("literal")
        (self.root / "part1").write_text("ignored")
        (self.root / ".git/info/exclude").write_text("part1\n")
        self.success("-m", "full update", "--", "item", "part[1]")
        self.assertEqual(self.git("show", "HEAD:part[1]"), "literal")
        self.assertNotIn("part1", self.git("ls-tree", "--name-only", "HEAD").splitlines())

    def test_hook_veto(self):
        self.hook("pre-commit", "echo veto >&2; exit 1")
        self.reject("veto", before_stage=False)

    def test_rechecks_tree_after_staging(self):
        self.watch_refusal("mkfifo late")
        self.reject_paths("late", allowed=(), before_stage=False)
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertTrue((self.root / "late").is_fifo())
        self.assertFalse(self.reached.exists())

    def test_rechecks_extra_paths_after_staging(self):
        self.watch_refusal("echo extra > unexpected")
        self.reject_paths("unexpected", allowed=(), before_stage=False)
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertEqual((self.root / "unexpected").read_text(), "extra\n")
        self.assertFalse(self.reached.exists())

    def test_hidden_entry_below_symlink_even_with_identical_bytes(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "nested").write_text("original")
        self.git("add", "folder/nested")
        self.git("commit", "-qm", "nested fixture")
        self.head = self.refs()
        self.git("update-index", "--assume-unchanged", "folder/nested")
        outside = self.home / "outside"
        folder.rename(outside)
        folder.symlink_to(outside, target_is_directory=True)
        (self.root / ".git/info/exclude").write_text("folder\n")
        self.reject("folder/nested", "folder/nested")

    def test_ignored_link_and_git_metadata_are_not_traversed(self):
        outside = self.home / "outside"
        outside.mkdir()
        os.mkfifo(outside / "pipe")
        os.mkfifo(self.root / ".git/pipe")
        (self.root / "ignored").symlink_to(outside, target_is_directory=True)
        (self.root / ".git/info/exclude").write_text("ignored\n")
        self.success("-m", "full update", "--", "item")
