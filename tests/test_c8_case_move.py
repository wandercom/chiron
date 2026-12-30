"""A-chiron-275, docs/COMMIT-ALLOWED-PATHS.md — exact paths across staging.

A staged addition supplies an index spelling without creating history. The
veto distinguishes a missed refusal from a legitimate hook failure (both 1).
"""

from .test_commit_allowed_paths import Checkout


class CaseMoveTests(Checkout):
    def setUp(self):
        super().setUp()
        self.git("config", "core.ignorecase", "true")
        self.original = self.root / "README.md"
        self.original.write_text("guide\n")
        self.git("add", "--", "README.md")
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

    def assert_move_refused(self, *, before_stage):
        self.reject(
            "refused paths 'README.md', 'Readme.md'",
            "README.md",
            "Readme.md",
            before_stage=before_stage,
        )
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
