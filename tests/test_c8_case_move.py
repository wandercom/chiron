"""A-chiron-275, docs/COMMIT-ALLOWED-PATHS.md — exact paths across staging.

Staged moves need real history. For worktree-only moves a staged addition
also supplies an index spelling. A veto distinguishes a missed refusal
from a legitimate hook failure (both 1).
"""

import os
import shlex

from .test_commit_allowed_paths import Checkout


class WatchedCheckout(Checkout):
    README_REFUSAL = "refused paths 'README.md', 'Readme.md'"

    def watch_checkout(self):
        self.git("config", "core.ignorecase", "true")
        self.watch_refusal()


class TrackedCaseMoveTests(WatchedCheckout):
    """C8 regressions. A refusal that points to the wrong files is a failure."""

    def prepare(self, source):
        self.seed_tracked(source)
        self.watch_checkout()

    def stage_readme_move(self):
        self.git("mv", "README.md", "intermediate")
        self.git("mv", "intermediate", "Readme.md")

    def test_staged_case_move_reports_both_names_with_renames_disabled(self):
        self.prepare("README.md")
        self.git("config", "status.renames", "false")
        self.stage_readme_move()
        # Only the destination survives in the index. Git's rename record
        # supplies the source even when both names are on the allowlist.
        self.assertEqual(self.git("ls-files", "-z"), "Readme.md\0item\0")
        status = ("status", "--porcelain", "-z")
        separate = self.git(*status)
        self.assertIn("D  README.md\0", separate)
        self.assertIn("A  Readme.md\0", separate)
        self.assertIn("R  Readme.md\0README.md\0", self.git(*status, "--renames"))
        result = self.assert_initial_refusal("README.md", "Readme.md")
        self.assertIn(self.README_REFUSAL, result.stderr)
        self.assertEqual((self.root / "Readme.md").read_text(), "original")

    def test_case_move_after_cached_removal_keeps_the_head_spelling(self):
        self.prepare("README.md")
        self.git("rm", "--cached", "--", "README.md")
        moved = self.other.rename(self.root / "Readme.md")
        self.assertEqual(self.git("ls-files", "-z"), "item\0")
        status = self.git("status", "--porcelain", "-z", "--renames")
        self.assertIn("D  README.md\0", status)
        self.assertIn("?? Readme.md\0", status)

        self.assert_initial_refusal("README.md", "Readme.md")
        self.assertEqual(moved.read_text(), "original")
        self.assertIn("Readme.md", os.listdir(self.root))

    def test_unstaged_move_of_staged_rename_reports_all_three_names(self):
        self.prepare("README.md")
        self.git("mv", "README.md", "Handbook.md")
        moved = (self.root / "Handbook.md").rename(self.root / "Readme.md")
        status = self.git("status", "--porcelain", "-z", "--renames")
        self.assertIn("RD Handbook.md\0README.md\0", status)
        self.assertIn("?? Readme.md\0", status)

        self.assert_initial_refusal("README.md", "Handbook.md", "Readme.md")
        self.assertEqual(self.git("show", ":Handbook.md"), "original")
        self.assertFalse((self.root / "Handbook.md").exists())
        self.assertEqual(moved.read_text(), "original")

    def test_edited_case_move_below_rename_threshold_reports_the_addition(self):
        # Only one of three equal-length lines survives. The default rename
        # threshold leaves separate records and there is no exact blob match.
        self.seed_tracked("README.md", "one\ntwo\nsix\n")
        self.watch_checkout()
        self.stage_readme_move()
        moved = self.root / "Readme.md"
        moved.write_text("one\nnew\n")
        self.git("add", "--", moved.name)
        self.assertEqual(
            self.git("diff", "--cached", "-M1%", "--name-status", "-z"),
            "R033\0README.md\0Readme.md\0",
        )
        status = self.git("status", "--porcelain", "-z", "--renames")
        self.assertIn("D  README.md\0", status)
        self.assertIn("A  Readme.md\0", status)

        self.assert_initial_refusal("README.md", "Readme.md")
        self.assertEqual(moved.read_text(), "one\nnew\n")

    def test_second_case_move_keeps_the_original_staged_source(self):
        self.prepare("README.md")
        self.stage_readme_move()
        moved = (self.root / "Readme.md").rename(self.root / "readme.MD")
        # The three spellings belong to HEAD, the index and the directory.
        status = self.git("status", "--porcelain", "-z", "--renames")
        self.assertIn("Readme.md\0README.md\0", status)
        self.assertIn("readme.MD", os.listdir(self.root))
        self.assert_initial_refusal("README.md", "Readme.md", "readme.MD")
        self.assertEqual(self.git("show", ":Readme.md"), "original")
        self.assertEqual(moved.read_text(), "original")

    def test_rename_staged_during_add_blocks_commit_and_keeps_the_index(self):
        self.prepare("README.md")
        self.watch_staging("git mv README.md intermediate && git mv intermediate Readme.md")
        result = self.reject_paths("README.md", "Readme.md", before_stage=False)
        self.assertIn(self.README_REFUSAL, result.stderr)
        self.assertTrue(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.git("ls-files", "-z"), "Readme.md\0item\0")
        self.assertEqual(self.git("show", ":Readme.md"), "original")
        self.assertEqual(self.git("show", ":item"), "complete\n")

    def test_ignored_dotless_i_hard_link_is_not_a_third_spelling(self):
        self.prepare("File.md")
        link = self.root / "fıle.md"
        os.link(self.other, link)
        (self.root / ".git/info/exclude").write_text("/fıle.md\n")
        moved = self.other.rename(self.root / "file.md")
        self.assertTrue(link.samefile(moved))
        self.assertEqual(
            self.git("check-ignore", "--no-index", "-z", "--stdin", data="fıle.md\0file.md\0"),
            "fıle.md\0",
        )
        result = self.assert_initial_refusal("File.md", "file.md")
        self.assertNotIn(link.name, result.stderr)
        self.assertTrue(link.samefile(moved))
        self.assertIn("file.md", os.listdir(self.root))
        self.assertEqual(moved.read_text(), "original")

    def test_unlisted_dotless_i_hard_link_is_an_extra_path_alongside_the_move(self):
        self.prepare("File.md")
        link = self.root / "fıle.md"
        os.link(self.other, link)
        moved = self.other.rename(self.root / "file.md")
        self.assertTrue(link.samefile(moved))
        self.assertIn("file.md", os.listdir(self.root))
        self.assertIn("?? fıle.md\0", self.git("status", "--porcelain", "-z", "-uall"))
        pair = ("File.md", "file.md")
        self.assert_initial_refusal(*pair, link.name, allowed=pair)
        # Listing the independent link clears only that refusal, despite its shared inode.
        self.assert_initial_refusal(*pair, allowed=(*pair, link.name))
        self.assertTrue(link.samefile(moved))
        self.assertEqual(moved.read_text(), "original")

    def prepare_greek_move(self):
        # Folding U+0390 decomposes its accents. The ticket requires NFC again
        # after the fold, while keeping the original strings for the diagnostic.
        source, target = "Ϊ\u0301.md", "ΐ.md"
        self.git("config", "core.precomposeunicode", "true")
        self.prepare(source)
        self.assertIn(source, self.git("ls-files", "-z").split("\0"))
        return source, target

    def test_ignored_greek_move_reports_both_spellings_when_the_old_name_resolves(self):
        source, target = self.prepare_greek_move()
        rules = self.root / ".git/info/exclude"
        rules.write_text("*.md\n")
        moved = self.other.rename(self.root / target)
        self.assertIn(target, os.listdir(self.root))
        if self.other.exists():
            self.assertTrue(self.other.samefile(moved))
            self.assertEqual(self.git("status", "--porcelain", "-z"), " M item\0")
        else:
            # A deleted name on a distinct-name volume cannot implicate an
            # ignored replacement. Unignore it to exercise the same fold there.
            self.assert_initial_refusal(source, allowed=(source, target))
            rules.write_text("")
        self.assert_initial_refusal(source, target)
        self.assertEqual(moved.read_text(), "original")

    def test_combining_dot_belongs_to_alpha_not_the_ignored_iota_hard_link(self):
        # The capital alpha includes an iota subscript. Folding it before
        # decomposing transfers the dot to iota and identifies the wrong link.
        source, target = "ᾼ\u0307.md", "α\u0307ι.md"
        self.git("config", "core.precomposeunicode", "true")
        self.prepare(source)
        link = self.root / "αι\u0307.md"
        os.link(self.other, link)
        moved = self.other.rename(self.root / target)
        rules = self.root / ".git/info/exclude"
        if self.other.exists():
            self.assertTrue(self.other.samefile(moved))
            rules.write_text("*.md\n")
            self.assertEqual(self.git("status", "--porcelain", "-z"), " M item\0")
        else:
            # A missing source can only implicate a non-ignored replacement.
            # Change the bytes so an exact content match cannot mask a bad fold.
            rules.write_text(f"/{link.name}\n")
            moved.write_text("edited\n")
        self.assertTrue(link.samefile(moved))
        self.assertIn(target, os.listdir(self.root))
        self.assertEqual(
            self.git("check-ignore", "--no-index", "-z", "--stdin", data=link.name + "\0"),
            link.name + "\0",
        )

        self.assert_initial_refusal(source, target)
        self.assertTrue(link.samefile(moved))

    def test_greek_move_during_staging_blocks_the_commit_hook(self):
        source, target = self.prepare_greek_move()
        if (self.root / target).exists():
            (self.root / ".git/info/exclude").write_text("*.md\n")
        self.watch_staging(
            f"mv {shlex.quote(source)} intermediate && mv intermediate {shlex.quote(target)}"
        )
        self.reject_paths(source, target, before_stage=False)
        self.assertTrue(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertEqual(self.git("show", ":" + source), "original")
        self.assertCountEqual(self.git("ls-files", "-z").split("\0")[:-1], ["item", source])
        self.assertIn(target, os.listdir(self.root))
        self.assertEqual((self.root / target).read_text(), "original")

    def test_composed_untracked_record_reports_the_decomposed_destination_once(self):
        # Git can precompose the untracked record even though the directory
        # still contains the combining accent. There are only two endpoints.
        self.git("config", "core.precomposeunicode", "true")
        self.prepare("CAFÉ.md")
        target = "cafe\u0301.md"
        moved = self.other.rename(self.root / target)
        self.assertIn(target, os.listdir(self.root))
        status = self.git("status", "--porcelain", "-z", "-uall")
        spelling = "café.md" if (self.root / "café.md").exists() else target
        self.assertIn(f"?? {spelling}\0", status)
        self.assert_initial_refusal("CAFÉ.md", target)
        self.assertEqual(moved.read_text(), "original")

    def test_precomposition_and_case_folding_do_not_expand_the_allowlist(self):
        self.git("config", "core.precomposeunicode", "true")
        self.prepare("Café.md")
        self.other.write_text("revised")
        for alias in ("Cafe\u0301.md", "café.md"):
            with self.subTest(alias=alias):
                self.assert_initial_refusal("Café.md", allowed=(alias,))
                self.assertEqual(self.other.read_text(), "revised")
        self.reject("veto", "Café.md", before_stage=False)
        self.assertTrue(self.reached.exists())
        self.assertEqual(self.git("show", ":Café.md"), "revised")

    def prepare_hidden_entry(self, flag):
        self.prepare("hidden")
        self.git("update-index", flag, "hidden")
        (self.root / "README.md").write_text("guide\n")
        self.git("add", "--", "README.md")

    def test_initial_refusal_combines_status_case_move_and_hidden_edit(self):
        self.prepare_hidden_entry("--assume-unchanged")
        self.other.write_text("changed")
        (self.root / "README.md").rename(self.root / "Readme.md")
        (self.root / "extra").write_text("outside")
        status = self.git("status", "--porcelain", "-z", "-uall")
        self.assertNotIn("hidden", status)
        self.assertIn("?? extra\0", status)
        self.assert_initial_refusal(
            "hidden",
            "README.md",
            "Readme.md",
            "extra",
            allowed=("hidden", "README.md", "Readme.md"),
        )
        self.assertEqual(self.other.read_text(), "changed")
        self.assertEqual((self.root / "extra").read_text(), "outside")
        self.assertEqual((self.root / "Readme.md").read_text(), "guide\n")

    def test_second_check_reports_new_hidden_edit_and_extra_alongside_move(self):
        self.prepare_hidden_entry("--skip-worktree")
        self.watch_staging(
            "mv README.md intermediate && mv intermediate Readme.md\n"
            "echo changed > hidden\n"
            "echo outside > extra"
        )
        self.reject_paths(
            "hidden",
            "README.md",
            "Readme.md",
            "extra",
            allowed=("README.md", "Readme.md"),
            before_stage=False,
        )
        self.assertTrue(self.staged.exists())
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertEqual(self.git("ls-files", "-z"), "README.md\0hidden\0item\0")
        self.assertEqual(self.git("show", ":README.md"), "guide\n")
        self.assertEqual(self.git("show", ":hidden"), "original")
        self.assertEqual(self.git("ls-files", "-v", "hidden"), "S hidden\n")
        self.assertEqual(self.other.read_text(), "changed\n")
        self.assertEqual((self.root / "extra").read_text(), "outside\n")
        self.assertIn("Readme.md", os.listdir(self.root))

    def test_full_case_fold_recognizes_sharp_s_and_double_s(self):
        # Lowercasing alone would lose the destination. When both names
        # resolve, identity must outweigh even a matching ignore rule.
        self.prepare("Straße.md")
        moved = self.other.rename(self.root / "STRASSE.md")
        if self.other.exists():
            self.assertTrue(self.other.samefile(moved))
            (self.root / ".git/info/exclude").write_text("*.md\n")
            self.assertEqual(self.git("status", "--porcelain", "-z"), " M item\0")
        self.assert_initial_refusal("Straße.md", "STRASSE.md")
        self.assertIn("STRASSE.md", os.listdir(self.root))
        self.assertEqual(moved.read_text(), "original")

    def test_deleted_file_does_not_name_dotless_i_ignored_by_uppercase_pattern(self):
        self.prepare("File.md")
        self.other.unlink()
        candidate = self.root / "fıle.md"
        candidate.write_text("ignored\n")
        (self.root / ".git/info/exclude").write_text("*.MD\n")
        self.assertFalse(self.other.exists())
        self.assertIn(" D File.md\0", self.git("status", "--porcelain", "-z"))
        self.assertEqual(
            self.git("check-ignore", "--no-index", "-z", "--stdin", data="fıle.md\0"),
            "fıle.md\0",
        )
        result = self.assert_initial_refusal("File.md")
        self.assertNotIn(candidate.name, result.stderr)
        self.assertFalse(self.other.exists())
        self.assertEqual(candidate.read_text(), "ignored\n")


class CaseMoveTests(WatchedCheckout):
    MOVE_README = "mv README.md intermediate && mv intermediate Readme.md"

    def setUp(self):
        super().setUp()
        self.watch_checkout()
        self.original = self.root / "README.md"
        self.replacement = self.root / "Readme.md"
        self.original.write_text("guide\n")
        self.git("add", "--", "README.md")
        # Probe the volume before the move. core.ignorecase is true on both kinds.
        self.aliases = self.replacement.exists()

    def assert_move_refused(self, *, before_stage, tracked=(), ignored=False):
        # An ignored destination is evidence only when the old name still resolves.
        pair = not ignored or self.aliases
        expected = ("README.md", "Readme.md") if pair else ("README.md",)
        result = self.reject_paths(
            *expected,
            allowed=("README.md", "Readme.md", *tracked),
            before_stage=before_stage,
        )
        if pair:
            self.assertIn(self.README_REFUSAL, result.stderr)
        else:
            self.assertNotIn("Readme.md", result.stderr)
        for name in ("backup", "item", *tracked):
            self.assertNotIn(name, result.stderr)
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.staged.exists(), not before_stage)
        names = {p.name for p in self.root.iterdir()}
        self.assertIn("Readme.md", names)
        self.assertNotIn("README.md", names)
        self.assertEqual(self.replacement.read_text(), "guide\n")
        if self.aliases:
            self.assertTrue(self.original.samefile(self.replacement))
        else:
            self.assertFalse(self.original.exists())
        self.assertEqual(self.git("show", ":README.md"), "guide\n")
        if not before_stage:
            self.assertEqual(self.git("show", ":item"), "complete\n")

    def move_hidden_from_status(self):
        self.original.rename(self.replacement)
        status = self.git("status", "--porcelain", "-z")
        if self.aliases:
            self.assertTrue(self.original.samefile(self.replacement))
            self.assertEqual(status, "A  README.md\0?? item\0")
        else:
            self.assertIn("AD README.md\0", status)
            self.assertNotIn("Readme.md", status)

    def test_listed_case_move_blocks_unrelated_add(self):
        self.move_hidden_from_status()
        self.assert_move_refused(before_stage=True)

    def test_move_during_add_blocks_commit_hook(self):
        self.watch_staging(self.MOVE_README)
        self.assert_move_refused(before_stage=False)

    def test_move_of_newly_indexed_file_requires_fresh_index(self):
        # Rechecking only the names present at the first scan misses this move.
        self.git("rm", "--cached", "--", "README.md")
        self.assertEqual(self.git("ls-files", "-z"), "")
        self.watch_staging(self.MOVE_README, entry="README.md")
        self.assert_move_refused(before_stage=False)

    def test_ignored_destination_depends_on_filesystem_identity(self):
        """Regression. Filtering by Git's additions alone loses a tracked alias."""
        (self.root / ".git/info/exclude").write_text("*.md\n")
        self.move_hidden_from_status()
        self.assertEqual(self.git("check-ignore", "--no-index", "Readme.md"), "Readme.md\n")
        # Isolate the effect of the ignore rule from Git's case folding.
        others = ("-c", "core.ignorecase=false", "ls-files", "--others", "-z")
        self.assertIn("Readme.md", self.git(*others).split("\0"))
        self.assertEqual(self.git(*others, "--exclude-standard"), "item\0")
        self.assert_move_refused(before_stage=True, ignored=True)

    def add_both_links_and_ignore_destination(self):
        os.link(self.original, self.root / "archive")
        self.git("add", "--", "archive")
        os.link(self.original, self.root / "backup")
        (self.root / ".git/info/exclude").write_text("*.md\n/backup\n")
        self.assertEqual(
            self.git("check-ignore", "--no-index", "Readme.md", "backup"),
            "Readme.md\nbackup\n",
        )

    def assert_links_preserved(self, path):
        self.assertTrue((self.root / "backup").samefile(path))
        self.assertTrue((self.root / "archive").samefile(path))
        self.assertEqual(self.git("show", ":archive"), "guide\n")
        self.assertNotIn("backup", self.git("ls-files", "-z").split("\0"))

    def test_ignored_destination_with_both_hard_links_before_staging(self):
        self.add_both_links_and_ignore_destination()
        self.original.rename(self.replacement)
        self.assert_move_refused(before_stage=True, tracked=("archive",), ignored=True)
        self.assert_links_preserved(self.replacement)

    def test_ignored_destination_with_both_hard_links_during_staging(self):
        self.add_both_links_and_ignore_destination()
        self.watch_staging(self.MOVE_README)
        self.assert_move_refused(before_stage=False, tracked=("archive",), ignored=True)
        self.assert_links_preserved(self.replacement)

    def test_unchanged_name_with_both_hard_links_reaches_hook(self):
        self.add_both_links_and_ignore_destination()
        if not self.aliases:
            # Matching bytes and spelling apart from case do not establish identity.
            self.replacement.write_text("guide\n")
            self.assertFalse(self.original.samefile(self.replacement))
        result = self.reject("veto", "README.md", "archive", before_stage=False)
        self.assertNotIn("refused path", result.stderr)
        self.assertTrue(self.staged.exists())
        self.assertTrue(self.reached.exists())
        self.assertEqual(self.git("ls-files", "-z"), "README.md\0archive\0item\0")
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assert_links_preserved(self.original)

    def add_ignored_link(self):
        (self.root / ".git/info/exclude").write_text("/backup\n")
        os.link(self.original, self.root / "backup")
        self.assertEqual(self.git("check-ignore", "backup"), "backup\n")

    def test_ignored_hard_link_omitted_before_staging(self):
        self.add_ignored_link()
        self.original.rename(self.replacement)
        self.assert_move_refused(before_stage=True)
        self.assertTrue((self.root / "backup").samefile(self.replacement))

    def test_ignored_hard_link_omitted_after_staging(self):
        self.add_ignored_link()
        self.watch_staging(self.MOVE_README)
        self.assert_move_refused(before_stage=False)
        self.assertTrue((self.root / "backup").samefile(self.replacement))

    def test_independently_indexed_hard_link_omitted(self):
        os.link(self.original, self.root / "archive")
        self.git("add", "--", "archive")
        self.original.rename(self.replacement)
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
        self.original.rename(self.replacement)
        self.assertEqual(self.git("show", ":readme.md"), "guide\n")
        self.assert_move_refused(before_stage=True, tracked=(sibling.name,))

    def test_ignored_case_variant_is_not_a_hidden_git_addition(self):
        if self.aliases:
            self.skipTest("requires distinct case spellings")
        self.original.unlink()
        self.replacement.write_text("ignored\n")
        status = self.git("status", "--porcelain", "-z")
        self.assertIn("AD README.md\0", status)
        self.assertNotIn("Readme.md", status)
        # A case-sensitive query catches the literal but misses the wildcard.
        rules = self.root / ".git/info/exclude"
        for rule in ("/Readme.md", "*.MD"):
            rules.write_text(rule + "\n")
            self.assertEqual(self.git("check-ignore", "--no-index", "Readme.md"), "Readme.md\n")
            self.assertEqual(self.git("status", "--porcelain", "-z"), status)
            result = self.reject_paths("README.md", allowed=("README.md", "Readme.md"))
            self.assertNotIn("Readme.md", result.stderr)

        # Negating the rule changes Git's answer, even though the index
        # and status still hide the replacement under core.ignorecase.
        rules.write_text("*.MD\n!readme.md\n")
        self.assertEqual(
            self.git("check-ignore", "--no-index", "-z", "--stdin", data="Readme.md\0other.md\0"),
            "other.md\0",
        )
        self.assertEqual(self.git("status", "--porcelain", "-z"), status)
        self.reject_paths("README.md", "Readme.md")
        self.assertEqual(self.replacement.read_text(), "ignored\n")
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
        self.reject_paths("extra", allowed=("README.md",))
        self.assertFalse(self.staged.exists())
        self.assertFalse(self.reached.exists())


class PartialAccentTests(WatchedCheckout):
    """A partially staged edit must never become two proposed files."""

    def setUp(self):
        super().setUp()
        # The index must really contain the decomposed spelling before the
        # option changes. A newly added or already composed file misses C8.
        name = "Cafe\u0301.md"
        self.git("config", "core.precomposeunicode", "false")
        self.seed_tracked(name)
        self.other.write_text("partial edit\n")
        self.git("add", "--", name)
        self.other.write_text("complete revision\n")
        self.assertIn(f"MM {name}\0", self.git("status", "--porcelain", "-z"))
        self.assertEqual(self.git("show", ":" + name), "partial edit\n")
        self.assertIn(name, os.listdir(self.root))
        self.watch_checkout()

    def assert_complete_accent_staged(self):
        name = self.other.name
        self.reject("veto", name, before_stage=False)
        self.assertTrue(self.staged.exists())
        self.assertTrue(self.reached.exists())
        self.assertEqual(self.git("ls-files", "-z"), f"{name}\0item\0")
        self.assertEqual(self.git("show", ":" + name), "complete revision\n")
        self.assertEqual(self.git("show", ":item"), "complete\n")
        self.assertEqual(self.other.read_text(), "complete revision\n")

    def test_stable_partial_decomposed_edit_stages_complete_file_under_one_name(self):
        self.assert_complete_accent_staged()

    def test_precomposition_change_cannot_stage_a_second_spelling_beside_stale_bytes(self):
        name = self.other.name
        self.git("config", "core.precomposeunicode", "true")
        # Ask the caller's Git which entry a literal argument selects. On
        # systems where the option is inert, the same edit must still work.
        selected = self.git("--literal-pathspecs", "ls-files", "-z", "--", name)
        if selected == name + "\0":
            self.assert_complete_accent_staged()
            return

        # The composed untracked record and the index name refer to one
        # physical path. Report the disk spelling once, even if both are listed.
        self.assert_initial_refusal(name, allowed=(name, "Café.md"))
        self.assertEqual(self.other.read_text(), "complete revision\n")
        self.assertEqual(self.git("ls-files", "-z"), f"{name}\0item\0")


class PrecomposedMoveTests(WatchedCheckout):
    """NFC affects comparison only. The diagnostic preserves both raw spellings."""

    def setUp(self):
        super().setUp()
        self.watch_checkout()
        self.git("config", "core.precomposeunicode", "true")
        self.disk = "Cafe\u0301"
        self.index = "Café"
        self.moved = "cafe\u0301"
        (self.home / self.disk).touch()
        self.aliases = (self.home / "café").exists()

    def stage_accent(self, suffix, *, for_move=False):
        if not self.aliases and not for_move:
            self.skipTest("requires case and Unicode aliases on the checkout volume")
        # On distinct-name volumes, introduce decomposition at rename time so
        # Git starts with the same NFC index as on a precomposing volume.
        spelling = self.disk if self.aliases else self.index
        path = self.root / (spelling + suffix)
        path.parent.mkdir(exist_ok=True)
        path.write_text("guide\n")
        self.git("add", "--", spelling + suffix)
        self.assertEqual(self.git("ls-files", "-z"), self.index + suffix + "\0")
        entries = [str(p.relative_to(self.root)) for p in self.root.rglob("*.md")]
        self.assertIn(spelling + suffix, entries)
        return spelling

    def check_rename(self, extension, suffix, *, during_add=False):
        spelling = self.stage_accent(extension + suffix, for_move=True)
        old = spelling + extension
        new = self.moved + extension
        if during_add:
            self.watch_staging(f"mv '{old}' intermediate && mv intermediate '{new}'")
        else:
            (self.root / old).rename(self.root / new)
        indexed = self.index + extension + suffix
        moved = new + suffix
        if not during_add:
            status = self.git("status", "--porcelain", "-z")
            if self.aliases:
                self.assertEqual(status, f"A  {indexed}\0?? item\0")
            else:
                self.assertIn(f"AD {indexed}\0", status)
        result = self.reject(
            f"refused paths '{indexed}', '{moved}'",
            indexed,
            moved,
            before_stage=not during_add,
        )
        self.assert_path_diagnostic(result.stderr, indexed, moved)
        self.assertFalse(self.reached.exists())
        self.assertEqual(self.staged.exists(), during_add)
        self.assertIn(new, [p.name for p in self.root.iterdir()])
        self.assertEqual((self.root / moved).read_text(), "guide\n")
        if self.aliases:
            self.assertTrue((self.root / indexed).samefile(self.root / moved))
        else:
            self.assertFalse((self.root / indexed).exists())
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
        self.reject_paths(name)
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
