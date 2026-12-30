"""A-chiron-275, docs/COMMIT-ALLOWED-PATHS.md — exact paths across staging.

A staged addition supplies an index spelling without creating history. The
veto distinguishes a missed refusal from a legitimate hook failure (both 1).
"""

import os

from .test_commit_allowed_paths import Checkout


class WatchedCheckout(Checkout):
    def setUp(self):
        super().setUp()
        self.git("config", "core.ignorecase", "true")
        self.reached = self.root / ".git/reached"
        self.staged = self.root / ".git/staged"
        self.hook("pre-commit", "echo veto >&2\ntouch .git/reached\nexit 1")
        self.watch_staging()

    def watch_staging(self, action=":"):
        # Record even a transient add that the helper later rolls back.
        self.hook(
            "post-index-change",
            f"""
if test ! -f .git/staged && git show :item >/dev/null 2>&1; then
    touch .git/staged
    {action}
fi""",
        )


class CaseMoveTests(WatchedCheckout):
    def setUp(self):
        super().setUp()
        self.original = self.root / "README.md"
        self.original.write_text("guide\n")
        self.git("add", "--", "README.md")

    def assert_move_refused(self, *, before_stage, tracked=()):
        result = self.reject(
            "refused paths 'README.md', 'Readme.md'",
            "README.md",
            "Readme.md",
            *tracked,
            before_stage=before_stage,
        )
        self.assertNotIn("backup", result.stderr)
        for name in tracked:
            self.assertNotIn(name, result.stderr)
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.staged.exists(), not before_stage)
        self.assertIn("Readme.md", [p.name for p in self.root.iterdir()])
        self.assertEqual(self.git("show", ":README.md"), "guide\n")

    def test_listed_case_move_blocks_unrelated_add(self):
        self.original.rename(self.root / "Readme.md")
        if self.original.exists():  # Case-insensitive volume
            self.assertEqual(self.git("status", "--porcelain", "-z"), "A  README.md\0?? item\0")
        self.assert_move_refused(before_stage=True)

    def test_move_during_add_blocks_commit_hook(self):
        self.watch_staging("mv README.md intermediate && mv intermediate Readme.md")
        self.assert_move_refused(before_stage=False)
        self.assertEqual(self.git("show", ":item"), "complete\n")

    def add_ignored_link(self):
        (self.root / ".git/info/exclude").write_text("/backup\n")
        os.link(self.original, self.root / "backup")
        self.assertEqual(self.git("check-ignore", "backup"), "backup\n")

    def test_ignored_hard_link_omitted_before_staging(self):
        self.add_ignored_link()
        self.original.rename(self.root / "Readme.md")
        self.assert_move_refused(before_stage=True)
        self.assertTrue((self.root / "backup").samefile(self.root / "Readme.md"))

    def test_ignored_hard_link_omitted_after_staging(self):
        self.add_ignored_link()
        self.watch_staging("mv README.md intermediate && mv intermediate Readme.md")
        self.assert_move_refused(before_stage=False)
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertTrue((self.root / "backup").samefile(self.root / "Readme.md"))

    def test_independently_indexed_hard_link_omitted(self):
        os.link(self.original, self.root / "archive")
        self.git("add", "--", "archive")
        self.original.rename(self.root / "Readme.md")
        self.assert_move_refused(before_stage=True, tracked=("archive",))
        self.assertEqual(self.git("show", ":archive"), "guide\n")

    def test_deleted_name_does_not_implicate_tracked_case_variant(self):
        sibling = self.root / "readme.md"
        if sibling.exists():
            self.skipTest("requires distinct case spellings")
        self.git("config", "core.ignorecase", "false")
        os.link(self.original, sibling)
        self.git("add", "--", sibling.name)
        self.git("config", "core.ignorecase", "true")
        self.original.rename(self.root / "Readme.md")
        self.assertEqual(self.git("show", ":readme.md"), "guide\n")
        self.assert_move_refused(before_stage=True, tracked=(sibling.name,))

    def test_ignored_case_variant_is_not_a_hidden_git_addition(self):
        other = self.root / "Readme.md"
        if other.exists():
            self.skipTest("requires distinct case spellings")
        self.original.unlink()
        (self.root / ".git/info/exclude").write_text("/Readme.md\n")
        other.write_text("ignored\n")
        self.assertEqual(self.git("check-ignore", "--no-index", other.name), "Readme.md\n")
        self.assertIn("AD README.md\0", self.git("status", "--porcelain", "-z"))
        result = self.reject("'README.md'", "README.md", other.name)
        self.assertNotIn(other.name, result.stderr)
        self.assertFalse(self.staged.exists())
        self.assertFalse(self.reached.exists())

    def test_unchanged_spelling_allows_literal_path_to_reach_hook(self):
        self.file.rename(self.root / "-[x]")
        (self.root / "-x").write_text("ignored\n")
        (self.root / ".git/info/exclude").write_text("-x\n")
        result = self.invoke("--message", "edit", "--", "README.md", "-[x]")
        self.assertEqual(result.returncode, 1, result)
        self.assertIn("veto", result.stderr)
        self.assertTrue(self.reached.exists())
        self.assertFalse(self.refs())
        self.assertEqual(self.git("ls-files", "-z"), "-[x]\0README.md\0")
        self.assertEqual(self.git("show", ":-[x]"), "complete\n")

    def test_unlisted_file_still_blocks_staging(self):
        (self.root / "extra").write_text("outside\n")
        self.reject("extra", "README.md")
        self.assertFalse(self.staged.exists())
        self.assertFalse(self.reached.exists())


class PrecomposedMoveTests(WatchedCheckout):
    """A Git-visible deletion would mask the missed identity check on other volumes."""

    def setUp(self):
        super().setUp()
        self.git("config", "core.precomposeunicode", "true")
        self.disk = "Cafe\u0301"
        self.index = "Café"
        self.moved = "cafe\u0301"

    def stage_accent(self, suffix):
        path = self.root / (self.disk + suffix)
        path.parent.mkdir(exist_ok=True)
        path.write_text("guide\n")
        if not (self.root / ("café" + suffix)).exists():
            self.skipTest("requires case and Unicode aliases on the checkout volume")
        self.git("add", "--", self.disk + suffix)
        self.assertEqual(self.git("ls-files", "-z"), self.index + suffix + "\0")
        entries = [str(p.relative_to(self.root)) for p in self.root.rglob("*.md")]
        self.assertIn(self.disk + suffix, entries)

    def check_rename(self, extension, suffix, *, during_add=False):
        self.stage_accent(extension + suffix)
        old = self.disk + extension
        new = self.moved + extension
        if during_add:
            self.watch_staging(f"mv '{old}' intermediate && mv intermediate '{new}'")
        else:
            (self.root / old).rename(self.root / new)
        indexed = self.index + extension + suffix
        moved = new + suffix
        if not during_add:
            self.assertEqual(self.git("status", "--porcelain", "-z"), f"A  {indexed}\0?? item\0")
        self.reject(
            f"refused paths '{indexed}', '{moved}'",
            indexed,
            moved,
            before_stage=not during_add,
        )
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.staged.exists(), during_add)
        self.assertIn(new, [p.name for p in self.root.iterdir()])
        self.assertTrue((self.root / indexed).samefile(self.root / moved))
        self.assertEqual(self.git("show", ":" + indexed), "guide\n")
        if during_add:
            self.assertEqual(self.git("show", ":item"), "complete\n")

    def test_accented_case_move_blocks_unrelated_add(self):
        self.check_rename(".md", "")

    def test_accented_parent_case_move_reports_full_paths(self):
        self.check_rename("", "/guide.md")

    def test_accented_case_move_during_add_blocks_commit_hook(self):
        self.check_rename(".md", "", during_add=True)

    def test_missing_accented_file_still_blocks_staging(self):
        name = "Café.md"
        path = self.root / name
        path.write_text("guide\n")
        self.git("add", "--", name)
        path.unlink()
        self.assertEqual(self.git("status", "--porcelain", "-z"), f"AD {name}\0?? item\0")
        self.reject(name, name)
        self.assertFalse(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertFalse(path.exists())

    def test_unchanged_decomposed_name_reaches_hook(self):
        self.stage_accent(".md")
        self.reject("veto", "Café.md", before_stage=False)
        self.assertTrue(self.reached.exists())
        self.assertTrue(self.staged.exists())
        self.assertEqual(self.git("ls-files", "-z"), "Café.md\0item\0")
        self.assertEqual(self.git("show", ":item"), "complete\n")

    def test_decomposed_spelling_is_not_equivalent_with_precomposition_off(self):
        self.stage_accent(".md")
        self.git("config", "core.precomposeunicode", "false")
        self.reject("Café.md", "Café.md", self.disk + ".md")
        self.assertFalse(self.staged.exists())
        self.assertFalse(self.reached.exists())
