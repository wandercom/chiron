"""Regression for U-chiron-3688-1 and docs/REVIEW-SCAN.md, lines 400–409.

Repeated headings keep their own baseline states in both views of the report.
The edits below identify the changed lines independently of the syntax fingerprint.
"""

from hashlib import sha256
from random import Random

import pytest

from factory_core.advisory import Source, compare
from factory_core.advisory_python import inspect_python

STEM = 'def test_huerto(): assert "stem / tallo" == "stem / tallo"'
SOIL = "def test_huerto(): assert 'soil / suelo' == 'soil / suelo'"
ROOT = 'def test_huerto(): assert "root / raíz" == "root / raíz"'
COPY = "def test_huerto(): assert 'root / raíz' == 'root / raíz'"


def _bodies(lines, tag, path="booklet.py"):
    data = ("\n".join(lines) + "\n").encode("utf-8")
    return inspect_python(Source(path, tag * 40, data), None, 0)[0]


def _compare(base, head, limit, include_matched):
    return compare(
        _bodies(base, "b"), _bodies(head, "e"), set(), limit, include_matched=include_matched
    )


def _occurrences(rows, head):
    """Check each witness against the original UTF-8 lines, including the quote style."""
    labels = []
    for row in rows:
        line = row["span"]["line"]
        raw = head[line - 1].encode("utf-8")
        start = sum(len(part.encode("utf-8")) + 1 for part in head[: line - 1])
        assert row["path"] == "booklet.py"
        assert row["blob"] == "e" * 40
        assert row["name"] == "test_huerto"
        assert row["span"] == {
            "line": line,
            "end_line": line,
            "start_byte": start,
            "end_byte": start + len(raw),
        }
        assert row["span_sha256"] == "sha256:" + sha256(raw).hexdigest()
        labels.append((line, row["baseline"]))
    return labels


@pytest.mark.parametrize("limit", [1, 3])
@pytest.mark.parametrize("include_matched", [False, True])
@pytest.mark.parametrize(
    ("before", "after", "changed", "kept"),
    [
        ((SOIL, ROOT), (COPY, ROOT), 4, 5),
        ((ROOT, SOIL), (ROOT, COPY), 5, 4),
    ],
    ids=["earlier-copy", "later-copy"],
)
def test_evidence_and_group_flag_only_the_copied_heading(
    before, after, changed, kept, limit, include_matched
):
    """Taking the first or last match by position blames the untouched heading."""
    # All headings occupy 58 UTF-8 bytes. The last two stay at [61,119) and [120,178).
    base = (STEM, "", "", *before)
    head = ("", "", STEM, *after)
    report = _compare(base, head, limit, include_matched)

    new = (changed, "not-observed")
    old = (kept, "matched")
    expected = [(3, "matched"), new, old] if include_matched else [new]
    (group,) = report["duplicate_test_leads"]
    evidence = sorted(_occurrences(report["test_evidence"], head))
    matches = _occurrences(group["matches"], head)
    assert (evidence, matches) == (sorted(expected), [new, old][:limit])
    assert group["omitted_matches"] == (1 if limit == 1 else 0)


@pytest.mark.parametrize("limit", [1, 3])
@pytest.mark.parametrize("include_matched", [False, True])
@pytest.mark.parametrize(
    ("base", "middle"),
    [
        ((STEM, "", "", SOIL, ROOT), SOIL),
        ((STEM, COPY, "", "", ROOT), COPY),
        ((STEM, ROOT, "", "", ROOT), COPY),
    ],
    ids=["blanks-only", "shifted-duplicate", "shifted-and-requoted"],
)
def test_shifted_headings_keep_their_matches(base, middle, limit, include_matched):
    """Requiring fixed positions or identical bytes for every match creates a false change."""
    head = ("", "", STEM, middle, ROOT)
    report = _compare(base, head, limit, include_matched)

    matched = [(3, "matched"), (4, "matched"), (5, "matched")]
    expected = matched if include_matched else []
    assert sorted(_occurrences(report["test_evidence"], head)) == expected
    if not include_matched:
        assert report["clone_leads"] == []
    if include_matched and middle == COPY:
        (group,) = report["duplicate_test_leads"]
        shown = _occurrences(group["matches"], head)
        assert len(shown) == len(set(shown)) == min(limit, 2)
        assert set(shown) <= set(matched[1:])
        assert group["omitted_matches"] == 2 - len(shown)
    else:
        assert report["duplicate_test_leads"] == []


def test_a_shifted_match_can_cover_only_one_extra_copy():
    """Reusing the remaining match hides a change. Spending both early blames line 4."""
    base = (ROOT, "", SOIL, ROOT)
    head = ("", COPY, COPY, ROOT)
    full = _compare(base, head, 3, True)

    # Line 4 is exact. Lines 2 and 3 compete for one shifted occurrence of the same syntax.
    evidence = sorted(_occurrences(full["test_evidence"], head))
    assert [line for line, _ in evidence] == [2, 3, 4]
    assert evidence[-1] == (4, "matched")
    assert sorted(state for _, state in evidence[:2]) == ["matched", "not-observed"]
    (group,) = full["duplicate_test_leads"]
    assert sorted(_occurrences(group["matches"], head)) == evidence
    assert group["omitted_matches"] == 0

    new = [item for item in evidence if item[1] == "not-observed"]
    capped = _compare(base, head, 1, False)
    assert _occurrences(capped["test_evidence"], head) == new
    (retained,) = capped["duplicate_test_leads"]
    assert _occurrences(retained["matches"], head) == new
    assert retained["omitted_matches"] == 2


def test_other_paths_and_names_cannot_supply_a_missing_match():
    """An exact range in another file or the same body under another name is no match."""
    head = (ROOT, COPY, ROOT, COPY)
    original = (ROOT, COPY, ROOT, COPY.replace("test_huerto", "test_brote"))
    base = [*_bodies(original, "b"), *_bodies(head, "c", "insert.py")]
    report = compare(base, _bodies(head, "e"), set(), 3)

    new = (4, "not-observed")
    assert _occurrences(report["test_evidence"], head) == [new]
    (group,) = report["duplicate_test_leads"]
    shown = _occurrences(group["matches"], head)
    assert shown[0] == new
    assert len(shown) == len(set(shown)) == 3
    assert set(shown[1:]) <= {(1, "matched"), (2, "matched"), (3, "matched")}
    assert group["omitted_matches"] == 1


@pytest.mark.parametrize("seed", range(10))
def test_repeated_edits_preserve_each_unchanged_copy(seed):
    """A reused match, or matching only by digest, mislabels equal-width replacements."""
    rng = Random(seed)
    checks = []
    for _ in range(50):
        size = rng.randint(2, 8)
        blanks = ("",) * rng.randint(1, 5)
        copies = [rng.choice((ROOT, COPY)) for _ in range(size)]
        edits = rng.sample(range(size), rng.randint(1, size - 1))
        # Every unedited copy keeps both its range and bytes, exhausting the old copies.
        original = [SOIL if i in edits else text for i, text in enumerate(copies)]
        base = (STEM, *blanks, *original)
        head = (*blanks, STEM, *copies)
        include_matched = rng.choice((False, True))
        report = _compare(base, head, size, include_matched)

        (group,) = report["duplicate_test_leads"]
        evidence = sorted(_occurrences(report["test_evidence"], head))
        matches = sorted(_occurrences(group["matches"], head))
        actual = (evidence, matches, group["omitted_matches"])

        stem_line = len(blanks) + 1
        members = [
            (stem_line + 1 + i, "not-observed" if i in edits else "matched") for i in range(size)
        ]
        changes = [item for item in members if item[1] == "not-observed"]
        signals = [(stem_line, "matched"), *members] if include_matched else changes
        checks.append((actual, (signals, members, 0)))

    # Exercise all 50 comparisons even on the faulty baseline, then identify the first mismatch.
    for action, (actual, wanted) in enumerate(checks):
        assert actual == wanted, f"{seed=}, {action=}"
