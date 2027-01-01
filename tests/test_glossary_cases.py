"""F-chiron-205-1 — each definition needs its own binding (docs/GLOSSARY.md)."""

from __future__ import annotations

import hashlib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

CHECKER = Path("scripts/check_glossary.py")
LOW = "def floor_value():\n    return 2"
HIGH = "def ceiling_value():\n    return 9"
FIRST = (
    "- **lower bound** — Smallest allowed value. Referent: "
    f"`limits.py::floor_value` @ sha256:{hashlib.sha256(LOW.encode()).hexdigest()}"
)
DEFINITION = "- **upper bound** — Largest allowed value."
SECOND = (
    f"{DEFINITION} Referent: `limits.py::ceiling_value` "
    f"@ sha256:{hashlib.sha256(HIGH.encode()).hexdigest()}"
)
WITH_EXAMPLE = SECOND.replace(
    "Largest allowed value.", 'For example, "Referent: `sample.py::limit`" names a function.'
)


def snapshot(root: Path) -> dict[Path, tuple[int, int, bytes]]:
    # Include special files without opening a pipe in the test process.
    return {
        p.relative_to(root): (
            p.lstat().st_mode,
            p.lstat().st_mtime_ns,
            p.read_bytes() if p.is_file() else b"",
        )
        for p in root.rglob("*")
    }


class GlossaryCases(unittest.TestCase):
    def run_checker(
        self, *lines: str, extra_doc: str = "", prepare: Callable[[Path], None] | None = None
    ) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            (root / "docs").mkdir()
            shutil.copyfile(Path(__file__).resolve().parents[1] / CHECKER, root / CHECKER)
            (root / "limits.py").write_text(f"{LOW}\n\n\n{HIGH}\n", encoding="utf-8")
            glossary = root / "docs/GLOSSARY.md"
            if lines:
                glossary.write_text("\n".join(lines) + "\n", encoding="utf-8")
            elif prepare is not None:
                prepare(glossary)
            if extra_doc:
                (root / "docs/limits.md").write_text(extra_doc + "\n", encoding="utf-8")
            before = snapshot(root)
            result = subprocess.run(
                [sys.executable, "-B", str(CHECKER)],
                cwd=root,
                env={"PATH": os.defpath},
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(snapshot(root), before)
            return result

    def assert_accepted(self, *lines: str, count: int = 2) -> None:
        result = self.run_checker(*lines)
        self.assertEqual(result.returncode, 0, result)
        self.assertRegex(result.stdout, r"\bGREEN\b")
        self.assertRegex(
            result.stdout, rf"\b{count}\s+(?:(?:digest-bound|verified)\s+)*entr(?:y|ies)\b"
        )
        self.assertNotRegex(result.stdout + "\n" + result.stderr, r"\bRED\b")

    def assert_rejected(
        self,
        term: str,
        *lines: str,
        diagnostic: str = r"referent|digest|sha256",
        extra_doc: str = "",
    ) -> None:
        result = self.run_checker(*lines, extra_doc=extra_doc)
        self.assert_red(result)
        self.assertIn(term, result.stderr.lower())
        self.assertRegex(result.stderr.lower(), diagnostic)

    def assert_red(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 1, result)
        self.assertRegex(result.stderr, r"\bRED\b")
        self.assertNotIn("Traceback (most recent call last)", result.stderr)
        self.assertNotRegex(result.stdout + "\n" + result.stderr, r"\bGREEN\b")

    def test_missing_glossary_is_rejected(self) -> None:
        self.assert_red(self.run_checker())

    def test_directory_is_rejected_as_glossary(self) -> None:
        self.assert_red(self.run_checker(prepare=Path.mkdir))

    def test_fifo_is_rejected_without_waiting_for_a_writer(self) -> None:
        # C4/T13 regression. A blocking open would hit the subprocess timeout.
        self.assert_red(self.run_checker(prepare=os.mkfifo))

    def test_two_correct_source_digests_pass(self) -> None:
        self.assert_accepted(FIRST, SECOND)

    def test_count_tracks_the_number_of_definitions(self) -> None:
        self.assert_accepted(FIRST, count=1)

    def test_wrapped_headings_are_counted_and_checked(self) -> None:
        for heading in ("upper\n  bound** — ", "upper bound**\n  — ", "upper bound** —\n  "):
            line = SECOND.replace("upper bound** — ", heading)
            with self.subTest(heading=heading, binding="valid"):
                self.assert_accepted(FIRST, line)
            with self.subTest(heading=heading, binding="short"):
                self.assert_rejected("upper bound", FIRST, line[:-1])
            with self.subTest(heading=heading, binding="missing symbol"):
                missing = line.replace("ceiling_value", "absent_limit")
                self.assert_rejected(
                    "upper bound", FIRST, missing, diagnostic=r"referent|symbol|absent_limit"
                )

    def test_unreadable_heading_reports_its_opening_line(self) -> None:
        opening = "- **unfinished limit"
        result = self.run_checker(FIRST, opening, "  without closing markup.", SECOND)
        self.assert_red(result)
        self.assertIn(opening, result.stderr)

    def test_possessives_and_quotes_in_code_leave_final_binding_in_force(self) -> None:
        for prose in (
            "The intervals' shared endpoint.",
            "The intervals’ shared endpoint.",
            'The delimiter is `"`.',
            "The delimiter is `'`.",
        ):
            line = SECOND.replace("Largest allowed value.", prose)
            with self.subTest(prose=prose, binding="valid"):
                self.assert_accepted(FIRST, line)
            with self.subTest(prose=prose, binding="short"):
                self.assert_rejected("upper bound", FIRST, line[:-1])

    def test_uppercase_digest_is_malformed(self) -> None:
        prefix, digest = SECOND.rsplit(":", 1)
        self.assert_rejected("upper bound", FIRST, prefix + ":" + digest.upper())

    def test_explanatory_prose_is_not_a_definition(self) -> None:
        self.assert_accepted(
            "# Limits", "", FIRST, "", "Both **bounds** are inclusive.", "", SECOND
        )

    def test_short_second_digest_cannot_disappear(self) -> None:
        self.assert_rejected("upper bound", FIRST, SECOND[:-1])

    def test_label_mentions_are_prose(self) -> None:
        self.assert_accepted(
            "The Referent: label introduces a source location.",
            FIRST,
            SECOND.replace("Largest allowed value.", "The Referent: label marks the limit."),
        )

    def test_quoted_label_and_inline_name_leave_real_binding_in_force(self) -> None:
        for prose in (
            "The `Referent:` label marks the source.",
            "The label Referent: `limit` is an example name.",
            'Use "Referent:" to introduce the source.',
        ):
            with self.subTest(prose=prose):
                line = SECOND.replace("Largest allowed value.", prose)
                self.assert_accepted(FIRST, line)

    def test_quoted_module_example_preserves_the_real_binding(self) -> None:
        self.assert_accepted(FIRST, WITH_EXAMPLE)
        stale = WITH_EXAMPLE.replace("ceiling_value", "floor_value")
        self.assert_rejected("upper bound", FIRST, stale, diagnostic=r"\bstale\b")

    def test_quoted_module_example_cannot_hide_a_short_digest(self) -> None:
        self.assert_rejected("upper bound", FIRST, WITH_EXAMPLE[:-1])

    def test_code_spans_and_quoted_possessives_preserve_the_real_binding(self) -> None:
        # C1/W5 regression. Inner backticks and apostrophes belong to the example.
        for prose in (
            "Write ``Referent: `sample.py::limit` `` to illustrate the format.",
            "The phrase ‘a range’s Referent: `sample.py::limit`’ is an example.",
        ):
            line = SECOND.replace("Largest allowed value.", prose)
            with self.subTest(prose=prose, digest="correct"):
                self.assert_accepted(FIRST, line)
            with self.subTest(prose=prose, digest="short"):
                self.assert_rejected("upper bound", FIRST, line[:-1])
            with self.subTest(prose=prose, digest="stale"):
                stale = line.replace("ceiling_value", "floor_value")
                self.assert_rejected("upper bound", FIRST, stale, diagnostic=r"\bstale\b")

    def test_first_unquoted_field_after_module_example_must_be_valid(self) -> None:
        # C1/W5 regression. Skipping ahead to the last field would report GREEN.
        valid = SECOND[len(DEFINITION) :]
        for bad in (WITH_EXAMPLE[:-1], WITH_EXAMPLE.split(" @")[0]):
            with self.subTest(first=bad):
                self.assert_rejected("upper bound", FIRST, bad + valid)

    def test_fully_bound_quoted_example_is_only_prose(self) -> None:
        example = FIRST[FIRST.index("Referent:") :]
        for quoted in (f'"{example}"', f"``{example}``", f"‘a range’s {example}’"):
            line = f"{DEFINITION} Example: {quoted}."
            with self.subTest(example=quoted, binding="correct"):
                self.assert_accepted(FIRST, line + SECOND[len(DEFINITION) :])
            with self.subTest(example=quoted, binding="missing"):
                self.assert_rejected("upper bound", FIRST, line)

    def test_quoted_module_example_alone_cannot_bind_a_definition(self) -> None:
        line = DEFINITION + ' Example: "Referent: `limits.py::floor_value`".'
        self.assert_rejected("upper bound", FIRST, line)

    def test_missing_digest_after_valid_symbol_is_reported(self) -> None:
        self.assert_rejected("upper bound", FIRST, SECOND.split(" @")[0])

    def test_inline_example_cannot_replace_real_binding(self) -> None:
        line = SECOND.replace("Largest allowed value.", "Example Referent: `limit` in prose.")
        self.assert_rejected("upper bound", FIRST, line[:-1])

    def test_quoted_label_cannot_hide_malformed_first_binding(self) -> None:
        line = SECOND.replace("Largest allowed value.", "The `Referent:` label is required.")
        self.assert_rejected("upper bound", FIRST, line[:-1] + SECOND[len(DEFINITION) :])

    def test_tab_before_label_preserves_binding(self) -> None:
        line = SECOND.replace(" Referent:", "\tReferent:")
        self.assert_accepted(FIRST, line)
        self.assert_rejected("upper bound", FIRST, line[:-1])

    def test_later_valid_binding_cannot_hide_bad_first_field(self) -> None:
        valid = SECOND[len(DEFINITION) :]
        for bad in (
            valid[:-1],
            valid.split(" @")[0],
            valid.replace("::", ":"),
            valid.replace("sha256:", "sha25:"),
        ):
            with self.subTest(first=bad):
                self.assert_rejected("upper bound", FIRST, DEFINITION + bad + valid)

    def test_generated_digest_corruptions_are_reported(self) -> None:
        rng = random.Random(205)
        prefix, digest = SECOND.rsplit(":", 1)
        seeds = ("", "\0", "NaN", "Infinity", "-0", "e\u0301", "[" * 256 + "]" * 256, "a" * 4096)
        for index, seed in enumerate(seeds):
            position = rng.randrange(len(digest))
            malformed = digest[:position] + seed + digest[position + 1 :]
            term = f"limit {rng.randrange(10000)}"
            line = prefix.replace("upper bound", term) + ":" + malformed
            with self.subTest(seed=index, position=position, term=term):
                self.assert_rejected(term, FIRST, line)

    def test_missing_referent_cannot_disappear(self) -> None:
        self.assert_rejected("upper bound", FIRST, DEFINITION)

    def test_invalid_first_entry_cannot_borrow_next_binding(self) -> None:
        self.assert_rejected("lower bound", FIRST.split(" Referent:")[0], SECOND)

    def test_non_hex_digit_fails_even_at_correct_length(self) -> None:
        self.assert_rejected("upper bound", FIRST, SECOND[:-1] + "z")

    def test_extra_hex_digit_cannot_pass_as_valid_prefix(self) -> None:
        self.assert_rejected("upper bound", FIRST, SECOND + "0")

    def test_digest_of_different_function_is_stale(self) -> None:
        wrong = SECOND.split("sha256:")[0] + "sha256:" + hashlib.sha256(LOW.encode()).hexdigest()
        self.assert_rejected("upper bound", FIRST, wrong, diagnostic=r"\bstale\b")

    def test_duplicate_term_reports_both_definition_sites(self) -> None:
        duplicate = SECOND.replace("upper bound", "lower bound")
        self.assert_rejected("lower bound", FIRST, duplicate, diagnostic=r"defined at 2 sites")

    def test_second_definition_in_docs_reports_its_path(self) -> None:
        self.assert_rejected(
            "upper bound", FIRST, SECOND, extra_doc=DEFINITION, diagnostic=r"docs/limits\.md"
        )


if __name__ == "__main__":
    unittest.main()
