"""Count occurrences from the fixture recipe, independently of JS tokenization."""

import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pytest

from factory_core.advisory import Source, compare
from factory_core.advisory_js import inspect_javascript
from factory_runtime.cli import main
from tests.arch_scan_support import commit_all, init_repo, write_files

DRY = "dry/notes.js"
WET = "wet/notes.js"
LIMIT = 50
ONE = "expect(1).toBe(1);"
DECIMAL = "expect(1.5).toBe(1.5);"
EQUAL = "expect(20.075).toEqual(20.075);"
UNEQUAL = "expect(1.5).toBe(1.6);"
SPLIT = "expect(1 .5).toBe(1 .5);"
COMMENT = "expect(1./*gap*/5).toEqual(1./*gap*/5);"
EXTRA = DECIMAL + "check();"
NEGATIVES = (UNEQUAL, SPLIT, COMMENT, EXTRA)
BASE = {DRY: [ONE], WET: [ONE]}
Recipe = dict[str, list[str]]
Record = dict[str, Any]


def line(body: str) -> bytes:
    return f"test('pea', () => {{{body}}});\n".encode()


def files(recipe: Recipe) -> dict[str, bytes]:
    return {path: b"".join(map(line, bodies)) for path, bodies in recipe.items()}


def expected(base: Recipe, head: Recipe) -> tuple[list[Record], list[tuple[list[Record], int]]]:
    evidence = []
    groups = defaultdict(list)
    for path in sorted(head):
        remaining = Counter(base[path])
        offset = 0
        for number, body in enumerate(head[path], 1):
            raw = line(body)
            # The call ends before the statement terminator and newline.
            call = raw.removesuffix(b";\n")
            matched = remaining[body] > 0
            remaining[body] -= 1
            member = {
                "path": path,
                "name": "'pea'",
                "baseline": "matched" if matched else "not-observed",
                "span": {
                    "line": number, "end_line": number,
                    "start_byte": offset, "end_byte": offset + len(call),
                },
                "span_sha256": "sha256:" + hashlib.sha256(call).hexdigest(),
            }
            groups[body].append(member)
            if not matched and body not in NEGATIVES:
                evidence.append(dict(member, kind="only-identical-literals"))
            offset += len(raw)

    duplicates = []
    for members in groups.values():
        ordered = sorted(members, key=lambda row: row["baseline"] == "matched")
        if len(ordered) > 1 and ordered[0]["baseline"] == "not-observed":
            duplicates.append((ordered[:LIMIT], max(0, len(ordered) - LIMIT)))
    return evidence, duplicates


def occurrence(row: Record) -> Record:
    return {key: row[key] for key in ("path", "name", "baseline", "span", "span_sha256")}


def first_position(group: tuple[list[Record], int]) -> tuple[str, int]:
    first = group[0][0]
    return first["path"], first["span"]["start_byte"]


def check_report(report: Record, base: Recipe, head: Recipe, *, cli: bool) -> None:
    evidence, groups = expected(base, head)
    actual = [
        ([occurrence(row) for row in group["matches"]], group["omitted_matches"])
        for group in report["duplicate_test_leads"]
    ]
    # Group fingerprints are opaque. Preserve the order of members within each group.
    assert sorted(actual, key=first_position) == sorted(groups, key=first_position)
    if cli:
        assert report["truncated"]["test_evidence"] is (len(evidence) > LIMIT)
        assert report["truncated"]["duplicate_test_leads"] is any(
            omitted > 0 for _, omitted in groups
        )
        evidence = evidence[:LIMIT]
    assert [
        dict(occurrence(row), kind=row["kind"]) for row in report["test_evidence"]
    ] == evidence


def scan(
    home: Path, capsys: pytest.CaptureFixture[str], additions: list[str]
) -> None:
    repo = home / "fixture"
    init_repo(repo, home=home)
    write_files(repo, files(BASE))
    base = commit_all(repo, "before", home=home)
    head_recipe = {DRY: [ONE, *additions], WET: [ONE]}
    write_files(repo, files(head_recipe))
    head = commit_all(repo, "after", home=home)
    args = [
        "advisory-scan", "--repo", str(repo), "--base", base, "--head", head,
        "--path", "dry", "--path", "wet",
    ]
    before = set(repo.rglob("*"))
    status = main(args)
    output = capsys.readouterr()
    assert status == 0, output.err
    assert output.err == ""
    assert set(repo.rglob("*")) == before
    report = json.loads(output.out)
    assert report["requested"] == {"base": base, "head": head, "paths": ["dry", "wet"]}
    for side, count in (("base", 2), ("head", 2 + len(additions))):
        scope = report["snapshots"][side]["scope"]
        assert scope["unknowns"] == []
        assert scope["comparison_bodies"] == count
    check_report(report, BASE, head_recipe, cli=True)


@pytest.mark.parametrize("body", [DECIMAL, EQUAL, ONE, *NEGATIVES])
def test_one_append(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], body: str
) -> None:
    scan(tmp_path, capsys, [body])


@pytest.mark.parametrize("preceding", [49, 50])
@pytest.mark.parametrize("last", [DECIMAL, ONE, UNEQUAL])
def test_evidence_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], preceding: int, last: str
) -> None:
    scan(tmp_path, capsys, [ONE] * preceding + [last])


def test_decimal_displaces_last_integer_in_source_order(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    integers = [f"expect({n}).toBe({n});" for n in range(51, 1, -1)]
    scan(tmp_path, capsys, [*integers[:24], EQUAL, *integers[24:]])


def reopen(directory: Path) -> list[Source]:
    sources = []
    for path in (DRY, WET):
        data = (directory / path).read_bytes()
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        sources.append(Source(path, blob, data))
    return sources


def read(sources: list[Source], head: list[Source]) -> Record:
    before = [body for source in sources for body in inspect_javascript(source)]
    after = [body for source in head for body in inspect_javascript(source)]
    return compare(before, after, set(), LIMIT)


def edit(rng: random.Random, head: Recipe) -> None:
    rows = head[rng.choice((DRY, WET))]
    body = rng.choice((ONE, DECIMAL, EQUAL, UNEQUAL))
    index = rng.randrange(len(rows))
    action = rng.randrange(5)
    if action == 0 and len(rows) > 1:
        rows.pop(index)
    elif action == 1:
        rows[index] = body
    elif action == 2:
        rows.reverse()
    elif action == 3:
        rows.insert(index, body)
    else:
        rows.extend([body] * rng.choice((1, 2, 3)))


@pytest.mark.parametrize("seed", range(10))
def test_occurrences_after_each_edit(tmp_path: Path, seed: int) -> None:
    base = {DRY: [ONE, DECIMAL, ONE], WET: [ONE, EQUAL]}
    head = {DRY: [ONE] * 52 + [DECIMAL, DECIMAL], WET: [ONE, EQUAL, UNEQUAL]}
    old, new = tmp_path / "base", tmp_path / "head"
    write_files(old, files(base))
    before = reopen(old)
    rng = random.Random(seed)
    failures = []
    for step in range(50):
        edit(rng, head)
        write_files(new, files(head))
        after = reopen(new)
        report = read(before, after)
        assert read(before, after) == report, (seed, step)
        assert read(reopen(old), reopen(new)) == report, (seed, step)
        # Exercise the whole history even on the unfixed base.
        try:
            check_report(report, base, head, cli=False)
        except AssertionError as error:
            failures.append((step, str(error)[:500]))
    assert not failures, (seed, len(failures), failures[0])
