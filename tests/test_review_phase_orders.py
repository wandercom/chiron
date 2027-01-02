"""U-chiron-2778-1 regression, from docs/REVIEW-SCAN.md 17–40, 75–206 and 405–455.

The edit history tells us which callers traded arguments. The fixture bytes,
independently of that history, determine the inventory and occurrence witnesses.
Spacing outside strings, optional commas and quote styles can change those
bytes without changing values. Whitespace inside a string is part of its value.
The ticket's review cases also cover compliant moves and independent findings.
"""

import json
import os
import random
import subprocess
import sys
from collections import Counter
from contextlib import chdir
from dataclasses import dataclass
from hashlib import sha1, sha256

import pytest

from factory_runtime.cli import main
from tests.arch_scan_support import (
    REPO_ROOT,
    default_policy_obj,
    git_text,
    init_repo,
    run_git,
    write_policy,
)

ARCH = ".rule-review/rules/arch.json"
CALLS = ".rule-review/rules/calls.json"
EAST = "pages/east/phase.ts"
WEST = "pages/west/phase.ts"
SPARE = "pages/spare/phase.ts"
SECTIONS = ("findings", "history", "uncertain", "non_violations")
IMPORT = b'import { mark } from "moon"'
RULE = {
    "id": "phase",
    "kind": "direct-foreign-mutation",
    "from": ["pages/"],
    "module": "moon",
    "export": "mark",
    "arity": 1,
    "owner": "press",
}
POLICY = {
    "schema": "factory-mutation-policy/1",
    "revision": "r1",
    "owners": [{"prefix": "pages/", "owner": "dial"}],
    "rules": [RULE],
}
ATOMIC_RULE = {
    **RULE,
    "kind": "required-atomic-argument",
    "argument": 0,
    "property": "onlyMissing",
    "value": True,
}
ATOMIC_POLICY = {**POLICY, "rules": [ATOMIC_RULE]}


@dataclass(frozen=True)
class Edition:
    commit: str
    tree: str
    files: dict[str, bytes]
    anchor: bytes


def page(*arguments, gap=b"", lf=True):
    """Keep each call on its own lines with the fixture's exact punctuation."""
    calls = b"\n".join(f"mark({argument});".encode() for argument in arguments)
    return IMPORT + b";\n" + gap + calls + b"\n" * lf


def pages(east, west, west_lf=False, *, folder="pages", gap=b""):
    return {
        f"{folder}/east/phase.ts": page(east, gap=gap),
        f"{folder}/west/phase.ts": page(west, gap=gap, lf=west_lf),
    }


def blob(data):
    return sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def digest(data):
    return "sha256:" + sha256(data).hexdigest()


def object_digest(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def editions(repo, anchors, before, after):
    # Import both trees at once to keep 500 actions cheap. Git's data length
    # excludes the command separator, preserving a missing final LF exactly.
    init_repo(repo, home=repo.parent, bare=True)
    before = {**before, SPARE: b"export {};"}
    after = {**after, SPARE: b"export {};"}
    stream = bytearray()
    for files in (anchors | before, after):
        stream += (
            b"commit refs/heads/main\n"
            b"committer fixture <pages@paper.invalid> 1000000000 +0000\n"
            b"data 5\nphase\n"
        )
        for path, data in files.items():
            stream += f"M 100644 inline {path}\ndata {len(data)}\n".encode() + data + b"\n"
        stream += b"\n"
    run_git(repo, ["fast-import", "--quiet"], home=repo.parent, input_bytes=bytes(stream))
    log = git_text(repo, ["log", "--reverse", "--format=%H %T", "main"], home=repo.parent)
    old, new = log.splitlines()
    return (
        Edition(*old.split(), before, anchors[CALLS]),
        Edition(*new.split(), after, anchors[CALLS]),
    )


def pinned_pair(root, before, after, *, policy=POLICY):
    repo = root / "store"
    arch, arch_pin = write_policy(root / "arch.json", default_policy_obj())
    calls, call_pin = write_policy(root / "calls.json", policy)
    anchors = {ARCH: arch.read_bytes(), CALLS: calls.read_bytes()}
    base, head = editions(repo, anchors, before, after)
    args = [
        "review-scan",
        "--repo",
        str(repo),
        "--repo-id",
        "paper",
        "--path",
        "pages",
        "--base",
        base.commit,
        "--expect-merge-base",
        base.commit,
        "--policy",
        str(arch),
        "--policy-sha256",
        arch_pin,
        "--anchor-path",
        ARCH,
        "--anchor-blob",
        blob(anchors[ARCH]),
        "--anchor-sha256",
        arch_pin,
        "--mutation-policy",
        str(calls),
        "--mutation-policy-sha256",
        call_pin,
        "--mutation-anchor-path",
        CALLS,
        "--mutation-anchor-blob",
        blob(anchors[CALLS]),
        "--mutation-anchor-sha256",
        call_pin,
    ]
    return args, base, head


def snapshot(root):
    # An in-place write to a pin or Git object leaves the directory listing intact.
    return {
        path: (path.stat().st_mtime_ns, digest(path.read_bytes()) if path.is_file() else None)
        for path in root.rglob("*")
    }


def invoke(root, args, head, mode, capfd=None):
    argv = [*args, "--head", head.commit, "--mode", mode]
    before = snapshot(root)
    if capfd is None:
        result = subprocess.run(
            [sys.executable, "-BPs", "-m", "factory_runtime.cli", *argv],
            env={"PATH": os.environ["PATH"], "HOME": str(root), "PYTHONPATH": str(REPO_ROOT)},
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        code, out, err = result.returncode, result.stdout, result.stderr
    else:
        # Reuse the public entry point for sequences so stale process state is observable.
        with chdir(root):
            code = main(argv)
        out, err = capfd.readouterr()
    assert snapshot(root) == before
    return code, out, err


def check_refusal(code, out, err):
    assert code == 2
    assert out == ""
    assert "review-scan refused" in err


def scan(root, args, base, head, mode, capfd=None):
    policy_bytes = (root / "calls.json").read_bytes()
    code, out, err = invoke(root, args, head, mode, capfd)
    assert code == 0, err
    assert err == ""
    packet = json.loads(out)
    pin = packet.pop("packet_digest")
    assert pin == object_digest(packet)
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["mode"] == mode
    assert packet["disposition"] == "report-only"
    subject = packet["subject"]
    assert subject["repo_id"] == "paper" and subject["paths"] == ["pages"]
    assert subject["base"] == subject["merge_base"] == base.commit
    assert subject["head"] == head.commit
    assert subject["base_tree"] == subject["merge_base_tree"] == base.tree
    assert subject["head_tree"] == head.tree
    lens = packet["lenses"]["runtime_write_authority"]
    assert lens["schema"] == "factory-mutation-scan/1" and lens["runtime_behavior"] == "not-run"
    policy = lens["policy"]
    assert policy["sha256"] == digest(policy_bytes)
    assert policy["anchor"]["sha256"] == digest(base.anchor)
    assert policy["anchor"]["commit"] == base.commit and policy["anchor"]["tree"] == base.tree
    check_witness(policy["anchor"], CALLS, base.anchor, 0, base.anchor)
    assert policy["head"] == {"path": CALLS, **source(head.anchor)}
    assert policy["scope_digest"] == object_digest({"repo_id": "paper", "paths": ["pages"]})
    # Rule spans cite the merge-base blob even if the external file is formatted differently.
    for pin, rule in zip(policy["rules"], json.loads(base.anchor)["rules"], strict=True):
        span = pin["span"]
        token = base.anchor[span["start_byte"] : span["end_byte"]]
        assert token == token.strip() and json.loads(token) == rule
        check_witness(pin, CALLS, base.anchor, base.anchor.index(token), token)
    return packet


def source(data):
    return {
        "status": "present",
        "mode": "100644",
        "blob": blob(data),
        "bytes": len(data),
        "sha256": digest(data),
    }


def check_inventory(packet, base, head):
    sources = packet["inventory"]["sources"]
    assert sources["count"] == len(base.files)
    assert sources["items"] == [
        {"path": path, "base": source(base.files[path]), "head": source(head.files[path])}
        for path in sorted(base.files)
    ]
    modified = sorted(p for p in base.files if base.files[p] != head.files[p])
    changed = packet["inventory"]["changed"]
    assert changed["total"] == changed["tree_entry_total"] == changed["in_scope"] == len(modified)
    assert changed["counts"]["observed"] == sum(changed["counts"].values()) == len(modified)
    assert changed["paths"]["count"] == len(modified)
    assert changed["paths"]["items"] == [
        {
            "path": path,
            "change": "modified",
            "status": "observed",
            "base": {"mode": "100644", "blob": blob(base.files[path])},
            "head": {"mode": "100644", "blob": blob(head.files[path])},
        }
        for path in modified
    ]
    # All fixture lists fit in the 256-row window, so they bind every ordered item.
    for detail in (sources, changed["paths"]):
        assert not detail["overflow"]
        assert detail["digest"] == object_digest(detail["items"])
    coverage = packet["lenses"]["runtime_write_authority"]["coverage"]
    assert coverage["selected_paths"] == coverage["supported_paths"] == len(base.files)
    assert coverage["changed_paths"] == coverage["supported_changed_paths"] == len(modified)
    for side, paths in (("base", base.files), ("head", head.files), ("changed", modified)):
        counts = coverage[side]
        assert counts["observed"] == sum(counts.values()) == len(paths)
    assert coverage["gaps"]["count"] == 0


def check_witness(witness, path, data, start, token):
    line = data[:start].count(b"\n") + 1
    assert witness["path"] == path and witness["blob"] == blob(data)
    assert witness["span"] == {
        "start_byte": start,
        "end_byte": start + len(token),
        "line": line,
        "end_line": line + token[:-1].count(b"\n"),
    }
    span = witness["span"]
    assert data[span["start_byte"] : span["end_byte"]] == token
    assert witness["span_sha256"] == digest(token)


def call_spans(data, binding):
    # Each fixture call starts on a fresh line. Keep its actual spacing and
    # offset, even when a call repeats verbatim or spans more than one line.
    offset = 0
    while (newline := data.find(b"\n" + binding, offset)) != -1:
        start = newline + 1
        offset = data.index(b");", start) + 1
        yield start, data[start:offset]


def atomic_flag(call):
    # Fixtures put the flag last, with no other Boolean or quoted flag name.
    # Keep both source tokens so equivalent spellings still need distinct spans.
    if b"onlyMissing" not in call:
        return None, None
    keys = (b'"onlyMissing"', b"'onlyMissing'", b"onlyMissing")
    key = next(token for token in keys if token in call)
    literal = next(token for token in (b"true", b"false") if token in call)
    return key, literal


def check_atomic_argument(occurrence, path, data, start, call):
    argument = call[call.index(b"{") : call.index(b"}") + 1]
    check_witness(occurrence["argument"], path, data, start + call.index(b"{"), argument)
    key, literal = atomic_flag(call)
    if key is None:
        assert occurrence["violation"] is True and occurrence["reason"] == "missing-property"
        assert occurrence.get("property") is None and occurrence.get("literal") is None
        check_witness(occurrence["missing_at"], path, data, start + call.index(b"}"), b"}")
        return
    assert occurrence["violation"] is (literal == b"false")
    assert occurrence["reason"] == f"literal-{literal.decode()}"
    assert occurrence.get("missing_at") is None
    for field, token in (("property", key), ("literal", literal)):
        check_witness(occurrence[field], path, data, start + call.index(token), token)


def check_side(side, edition, path, rule, caller_owner):
    data = edition.files[path]
    assert side["commit"] == edition.commit and side["tree"] == edition.tree
    assert side["source"] == {"path": path, **source(data)}
    binding = rule["export"].encode()
    declaration = f'import {{ {rule["export"]} }} from "{rule["module"]}"'.encode()
    imported = data.index(declaration)
    bound = imported + declaration.index(binding)
    calls = list(call_spans(data, binding))
    atomic = rule["kind"] == "required-atomic-argument"
    foreign = caller_owner != rule["owner"]
    if atomic:
        violations = sum(atomic_flag(call)[1] != b"true" for _, call in calls)
    else:
        violations = len(calls) if foreign else 0
    assert type(side["count"]) is int and side["count"] == violations
    assert isinstance(side["occurrences"], list)
    occurrences = sorted(side["occurrences"], key=lambda o: o["call"]["span"]["start_byte"])
    for occurrence, (start, call) in zip(occurrences, calls, strict=True):
        if atomic:
            check_atomic_argument(occurrence, path, data, start, call)
        else:
            assert occurrence["violation"] is foreign
            assert occurrence["reason"] == ("foreign-owner" if foreign else "in-owner")
        check_witness(occurrence["declaration"], path, data, imported, declaration)
        check_witness(occurrence["binding"], path, data, bound, binding)
        check_witness(occurrence["call"], path, data, start, call)


def check_evidence(packet, base, head, *, expected_policy=POLICY):
    check_inventory(packet, base, head)
    rules = {rule["id"]: rule for rule in expected_policy["rules"]}
    (assignment,) = expected_policy["owners"]
    caller_owner = assignment["owner"]
    lens = packet["lenses"]["runtime_write_authority"]
    policy = lens["policy"]
    assert policy["schema"] == "factory-mutation-policy/1"
    assert "call_grammar" not in policy
    assert policy["revision"] == expected_policy["revision"]
    assert policy["projection_digest"] == object_digest(expected_policy)
    assert policy["owners_digest"] == object_digest(expected_policy["owners"])
    assert [(pin["rule_id"], pin["rule_digest"]) for pin in policy["rules"]] == [
        (key, object_digest(rule)) for key, rule in rules.items()
    ]
    callers = base.files.keys() - {SPARE}
    assert all(isinstance(lens[section], list) for section in SECTIONS)
    rows = [row for section in SECTIONS for row in lens[section]]
    assert sorted((row["rule_id"], row["base"]["source"]["path"]) for row in rows) == sorted(
        (key, path) for key in rules for path in callers
    )
    assert len({row["id"] for row in rows}) == len(rows)
    authority = object_digest(policy)
    for row in rows:
        path = row["base"]["source"]["path"]
        rule = rules[row["rule_id"]]
        assert row["kind"] == rule["kind"]
        assert row["source_owner"] == caller_owner and row["owner"] == rule["owner"]
        assert row["rule_digest"] == object_digest(rule)
        assert row["policy_digest"] == policy["projection_digest"]
        assert row["authority_digest"] == authority
        check_side(row["base"], base, path, rule, caller_owner)
        check_side(row["head"], head, path, rule, caller_owner)


def check_classifications(packet, base, exchanged, *, new=(), compliant=()):
    callers = base.files.keys() - {SPARE}
    expected = dict.fromkeys(callers, "inherited")
    expected.update(dict.fromkeys(exchanged, "unknown"))
    expected.update(dict.fromkeys(new, "new"))
    expected.update(dict.fromkeys(compliant, "non-violation"))
    check_results(packet, {("phase", path): status for path, status in expected.items()})


def check_results(packet, expected):
    lens = packet["lenses"]["runtime_write_authority"]
    portfolio = packet["mode"] == "portfolio"
    outcomes = {
        "inherited": ("history", "inherited", "bounded", int(portfolio)),
        "unknown": ("uncertain", "unknown", "unknown", 0),
        "new": ("findings", "new", "bounded", 0),
        "worsened": ("findings", "worsened", "bounded", 0),
        "non-violation": ("non_violations", "non-violation", "bounded", 0),
    }
    candidates = packet["candidates"] if portfolio else packet.get("candidates", [])
    assert isinstance(candidates, list)
    references = Counter(c["evidence_id"] for c in candidates)
    # Compare by verified caller path. A correct queue length can still conceal
    # a candidate for the wrong sibling or two references to a single caller.
    actual = {}
    for section in SECTIONS:
        for row in lens[section]:
            path = row["base"]["source"]["path"]
            count = references.pop(row["id"], 0)
            actual[row["rule_id"], path] = (section, row["status"], row["coverage"], count)
    assert actual == {key: outcomes[status] for key, status in expected.items()}
    assert not references, "candidate without a caller"
    assert lens["status"] == ("partial" if "unknown" in expected.values() else "bounded")
    inherited = {row["id"]: row for row in lens["history"] if row["status"] == "inherited"}
    for candidate in candidates:
        row = inherited[candidate["evidence_id"]]
        assert candidate["rule_id"] == row["rule_id"] and candidate["owner"] == row["owner"]
        assert candidate["coverage"] == "bounded" and candidate["status"] == "candidate"
        assert candidate["recurrence"] == row["head"]["count"]


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
@pytest.mark.parametrize(
    ("base_lf", "head_lf"),
    [
        pytest.param(False, False, id="no-west-lf"),
        pytest.param(False, True, id="append-west-lf"),
        pytest.param(True, True, id="west-lf"),
    ],
)
def test_exchange_with_equal_counts(tmp_path, mode, base_lf, head_lf):
    """Whole-file matching misses the exchange when only east ends in LF."""
    before = pages('"new"', '"full"', base_lf)
    after = pages('"full"', '"new"', head_lf)
    args, base, head = pinned_pair(tmp_path, before, after)
    packet = scan(tmp_path, args, base, head, mode)
    check_evidence(packet, base, head)
    check_classifications(packet, base, set(before))


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_exchange_is_scoped_to_rule_and_path(tmp_path, capfd, mode):
    """Withholding a whole path would hide a separate finding and a valid candidate."""
    stamp = {**RULE, "id": "seal", "module": "ink", "export": "stamp", "owner": "pad"}
    policy = {**POLICY, "rules": [stamp, RULE]}
    imports = IMPORT + b';\nimport { stamp } from "ink";\n'
    before = {
        EAST: imports + b'mark("new");\nstamp("full");\n',
        WEST: imports + b'mark("full");',
    }
    after = {
        EAST: imports + b'mark("full");\nstamp("full");\n',
        WEST: imports + b'mark("new");\nstamp("new");',
    }
    args, base, head = pinned_pair(tmp_path, before, after, policy=policy)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head, expected_policy=policy)
    check_results(
        packet,
        {
            ("phase", EAST): "unknown",
            ("phase", WEST): "unknown",
            ("seal", EAST): "inherited",
            ("seal", WEST): "new",
        },
    )


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
@pytest.mark.parametrize("exchange", [True, False], ids=["exchange", "spelling-only"])
@pytest.mark.parametrize(
    ("original", "restyled"),
    [
        pytest.param(('"n éw"', '"néw"'), ('\n\t"n éw"\n', ' "néw"\t'), id="whitespace"),
        pytest.param(('"new"', '"full"'), ('"new",', '"full",'), id="argument-list"),
        pytest.param(
            ('{tag: "new"}', '{tag: "full"}'),
            ('{tag: "new",}', '{tag: "full",}'),
            id="object-literal",
        ),
        pytest.param(('"new"', '"full"'), ("'new'", "'full'"), id="string-quotes"),
        pytest.param(
            ("{tag: 1}", '{"tag": 2}'),
            ("{'tag': 1}", "{tag: 2}"),
            id="identifier-key-quotes",
        ),
    ],
)
def test_equivalent_flat_spellings(tmp_path, capfd, mode, exchange, original, restyled):
    """Treating a change in punctuation as a new value can hide a swap or invent one."""
    if exchange:
        # Neither transferred value has an exact call-byte match in the other tree.
        before, after = pages(*original), pages(*reversed(restyled))
    else:
        # Swap just the spelling. The same value stays in both callers.
        before = pages(original[0], restyled[0])
        after = pages(restyled[0], original[0])
    args, base, head = pinned_pair(tmp_path, before, after)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head)
    check_classifications(packet, base, set(before) if exchange else set())


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_rotation_of_ordered_arguments(tmp_path, capfd, mode):
    """Looking for reciprocal pairs or ignoring argument order misses a three-way move."""
    north, still = "pages/north/phase.ts", "pages/still/phase.ts"
    policy = {**POLICY, "rules": [{**RULE, "arity": 2}]}
    before = {
        EAST: page('1, "new"'),
        WEST: page('"new", 1', lf=False),
        north: page('1, "full"'),
        still: page('1, "new"'),
    }
    # Each incoming call is spelled differently. A second copy stays put.
    after = {
        EAST: page("'new', 1,").replace(b"mark(", b"mark \t("),
        WEST: page("1,\n 'full',", lf=False),
        north: page("1, 'new',"),
        still: before[still],
    }
    args, base, head = pinned_pair(tmp_path, before, after, policy=policy)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head, expected_policy=policy)
    check_classifications(packet, base, {EAST, WEST, north})


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_one_way_move_and_independent_copy(tmp_path, capfd, mode):
    """A move needs no return trip, but a retained copy supplies no loss to match."""
    still, more = "pages/still/phase.ts", "pages/more/phase.ts"
    before = {**pages('"new"', '"full"'), still: page('"hold"'), more: page('"own"')}
    # Only "new" leaves one caller and appears at another (REVIEW-SCAN 154–159).
    # "hold" stays at its original path, so the extra copy worsens that other caller.
    after = {**pages('"wax"', "'new',"), still: before[still], more: page('"own"', "'hold'")}
    args, base, head = pinned_pair(tmp_path, before, after)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head)
    check_results(
        packet,
        {
            ("phase", EAST): "unknown",
            ("phase", WEST): "unknown",
            ("phase", still): "inherited",
            ("phase", more): "worsened",
        },
    )


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_repeated_calls_exchange_one_copy(tmp_path, capfd, mode):
    """One copy moves each way while both callers keep the same set of values."""
    still, reordered = "pages/still/phase.ts", "pages/reordered/phase.ts"
    # The exchanged copies lose a trailing comma. The comma inside the string is data.
    a, b = '"new"', '"new,"'
    before = {EAST: page(a, a + ",", b), WEST: page(a, b + ",", b, b, lf=False), still: page(a)}
    after = {EAST: page(a, b, b), WEST: page(a, a, b, b, lf=False), still: page(a)}
    # Both values occur at new offsets here, but neither left this caller.
    before[reordered], after[reordered] = page(a, b), page(b, a)
    args, base, head = pinned_pair(tmp_path, before, after)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head)
    check_classifications(packet, base, {EAST, WEST})


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_offsetting_violation_counts_still_prevent_classification(tmp_path, capfd, mode):
    """Exact call matching alone would miss opposing counts (REVIEW-SCAN 158–159)."""
    before = {EAST: page('"dawn"', '"old"'), WEST: page('"dusk"', lf=False)}
    after = {EAST: page('"dawn"'), WEST: page('"dusk"', '"fresh"', lf=False)}
    args, base, head = pinned_pair(tmp_path, before, after)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head)
    check_classifications(packet, base, {EAST, WEST})


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
@pytest.mark.parametrize(
    ("east", "west", "exchange"),
    [
        pytest.param(('"1"', "1"), ("1", '"1"'), True, id="number-and-string-trade-places"),
        pytest.param(('"1"', '"2"'), ("2", "1"), False, id="only-digits-trade-places"),
        pytest.param(("true", "1"), ("1", "true"), True, id="boolean-and-number"),
        pytest.param(("false", "true"), ("1", "0"), False, id="no-boolean-coercion"),
        pytest.param(("null", '"null"'), ('"null"', "null"), True, id="null-and-string"),
    ],
)
def test_typed_values_and_independent_finding(tmp_path, capfd, mode, east, west, exchange):
    """Erasing scalar types misidentifies moves. A fresh call elsewhere is still new."""
    fresh, still = "pages/north/phase.ts", "pages/south/phase.ts"
    before = {**pages(east[0], west[0]), fresh: page(), still: page('"still"')}
    after = {**pages(east[1], west[1]), fresh: page('"rise"'), still: page('"still"')}
    args, base, head = pinned_pair(tmp_path, before, after)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head)
    check_classifications(packet, base, {EAST, WEST} if exchange else set(), new={fresh})


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_in_owner_exchange(tmp_path, capfd, mode):
    """A direct call by its owner has zero violations but still supplies move evidence."""
    policy = {**POLICY, "owners": [{"prefix": "pages/", "owner": "press"}]}
    still = "pages/still/phase.ts"
    before = {**pages('"new"', '"full"'), still: page('"full"')}
    after = {**pages('"full"', '"new"'), still: before[still]}
    args, base, head = pinned_pair(tmp_path, before, after, policy=policy)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head, expected_policy=policy)
    check_classifications(packet, base, {EAST, WEST}, compliant={still})


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_compliant_atomic_exchange(tmp_path, capfd, mode):
    """Zero violations must not hide a possible move of supported occurrences (146–159)."""
    new, full = '{tag: "new", onlyMissing: true}', '{tag: "full", onlyMissing: true}'
    before, after = pages(new, full), pages(full, new)
    args, base, head = pinned_pair(tmp_path, before, after, policy=ATOMIC_POLICY)

    original = scan(tmp_path, args, base, base, mode, capfd)
    check_evidence(original, base, base, expected_policy=ATOMIC_POLICY)
    check_classifications(original, base, set(), compliant=set(before))

    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head, expected_policy=ATOMIC_POLICY)

    # Reuse the same head and paths. The newer merge base already has both
    # transfers, so a comparison cached by head alone would invent a move.
    repinned = args.copy()
    for option in ("--base", "--expect-merge-base"):
        repinned[repinned.index(option) + 1] = head.commit
    current = scan(tmp_path, repinned, head, head, mode, capfd)
    check_evidence(current, head, head, expected_policy=ATOMIC_POLICY)
    check_classifications(current, head, set(), compliant=set(after))
    check_classifications(packet, base, set(before))


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_compliant_exchange_with_retained_violations(tmp_path, capfd, mode):
    """Comparing only violations would offer both callers as inherited candidates."""
    new, full = '{tag: "new", onlyMissing: true}', '{tag: "full", onlyMissing: true}'
    # Each missing-property call stays put. Only the compliant calls move.
    before = {EAST: page(new, '{tag: "east"}'), WEST: page('{tag: "west"}', full, lf=False)}
    after = {EAST: page(full, '{tag: "east"}'), WEST: page('{tag: "west"}', new, lf=False)}
    args, base, head = pinned_pair(tmp_path, before, after, policy=ATOMIC_POLICY)

    original = scan(tmp_path, args, base, base, mode, capfd)
    check_evidence(original, base, base, expected_policy=ATOMIC_POLICY)
    check_classifications(original, base, set())
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head, expected_policy=ATOMIC_POLICY)
    check_classifications(packet, base, {EAST, WEST})


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_atomic_moves_preserve_property_evidence(tmp_path, capfd, mode):
    """Equal counts hide both a missing/false exchange and a separate compliant exchange."""
    rise, fall = "pages/rise/phase.ts", "pages/fall/phase.ts"
    before = {
        EAST: page('{tag: "wax"}'),
        WEST: page('{tag: "wax", onlyMissing: false}', lf=False),
        rise: page('{tag: "new", onlyMissing: true}'),
        fall: page('{tag: "full", onlyMissing: true}', lf=False),
    }
    after = {
        EAST: page("""{"tag": 'wax', 'onlyMissing':false,},"""),
        WEST: page("{'tag': 'wax',},", lf=False),
        rise: page("""{tag:'full', "onlyMissing" : true,},"""),
        fall: page("{tag:'new', 'onlyMissing':\ntrue,},", lf=False),
    }
    args, base, head = pinned_pair(tmp_path, before, after, policy=ATOMIC_POLICY)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head, expected_policy=ATOMIC_POLICY)
    check_classifications(packet, base, set(before))


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_compliant_exchange_preserves_independent_findings(tmp_path, capfd, mode):
    """A rule-wide abstention would swallow both findings and the inherited violation."""
    fresh, changed, still = "pages/north/phase.ts", "pages/rise/phase.ts", "pages/south/phase.ts"
    new, full = '{tag: "new", onlyMissing: true}', '{tag: "full", onlyMissing: true}'
    before = {
        EAST: page(new, new),
        WEST: page(full, lf=False),
        fresh: page(),
        changed: page("{tag: 7, onlyMissing: true}"),
        still: page("{tag: 8}"),
    }
    # East loses one occurrence overall, but loses no violation. Neither a
    # new call nor a local flag change can offset it (REVIEW-SCAN 146–159).
    restyled = "{tag: 'new', onlyMissing: true,}"
    after = {
        EAST: page("{tag: 'full', onlyMissing: true,}"),
        WEST: page(restyled, restyled, lf=False),
        fresh: page("{tag: 9}"),
        changed: page("{tag: 7, onlyMissing: false}"),
        still: before[still],
    }
    args, base, head = pinned_pair(tmp_path, before, after, policy=ATOMIC_POLICY)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head, expected_policy=ATOMIC_POLICY)
    check_classifications(packet, base, {EAST, WEST}, new={fresh, changed})


def check_nested_side(side, edition, name):
    data = edition.files[EAST]
    assert side["commit"] == edition.commit and side["tree"] == edition.tree
    assert side["source"] == {"path": EAST, **source(data)}
    assert type(side["count"]) is int and side["count"] == 1
    (occurrence,) = side["occurrences"]
    assert occurrence["violation"] is True and occurrence["reason"] == "foreign-owner"
    start = data.index(name + b"()")
    check_witness(occurrence["function_name"], EAST, data, start, name)
    call = data.index(b"mark(", start)
    check_witness(occurrence["call"], EAST, data, call, data[call : data.index(b";", call)])


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_nested_exchange_preserves_the_third_function(tmp_path, capfd, mode):
    """Grouping by file alone would merge the two unknowns with an inherited sibling."""
    policy = {**POLICY, "schema": "factory-mutation-policy/2", "call_grammar": "nested-explicit/1"}

    def module(rise, fall):
        functions = (
            f'function rise() {{ mark("{rise}"); }}\n'
            f'function fall() {{ mark("{fall}"); }}\n'
            'function hold() { mark("still"); }\n'
        )
        return IMPORT + b";\n" + functions.encode()

    before, after = {EAST: module("new", "full")}, {EAST: module("full", "new")}
    args, base, head = pinned_pair(tmp_path, before, after, policy=policy)
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_inventory(packet, base, head)
    lens = packet["lenses"]["runtime_write_authority"]
    assert lens["policy"]["projection_digest"] == object_digest(policy)
    assert lens["policy"]["call_grammar"] == "nested-explicit/1"
    assert lens["status"] == "partial" and lens["findings"] == lens["non_violations"] == []
    (held,) = lens["history"]
    assert held["function_digest"] == digest(b"hold") and held["status"] == "inherited"
    assert held["coverage"] == "bounded"
    assert sorted(row["function_digest"] for row in lens["uncertain"]) == sorted(
        [digest(b"rise"), digest(b"fall")]
    )
    for row in lens["uncertain"]:
        assert row["status"] == row["coverage"] == "unknown"
    names = {digest(name): name for name in (b"rise", b"fall", b"hold")}
    rows = [held, *lens["uncertain"]]
    assert len({row["id"] for row in rows}) == 3
    for row in rows:
        name = names[row["function_digest"]]
        check_nested_side(row["base"], base, name)
        check_nested_side(row["head"], head, name)
    references = [c["evidence_id"] for c in packet.get("candidates", [])]
    assert references == ([held["id"]] if mode == "portfolio" else [])


def test_flat_call_limit_counts_repetitions(tmp_path, capfd):
    """Grouping identical calls must not turn the per-side limit into a distinct-value limit."""
    at_limit = ['"new",'] * 256
    before = {EAST: page(*at_limit)}
    after = {EAST: page(*at_limit, '"new",')}
    args, base, head = pinned_pair(tmp_path, before, after)

    packet = scan(tmp_path, args, base, base, "pr", capfd)
    check_evidence(packet, base, base)
    check_classifications(packet, base, set())
    check_refusal(*invoke(tmp_path, args, head, "pr", capfd))


@pytest.mark.parametrize("total", [256, 257])
def test_compliant_calls_count_toward_base_limit(tmp_path, capfd, total):
    """The limit spans callers and includes non-violations, even on the base side."""
    east, west = "{tag: 1, onlyMissing: true}", "{tag: 2, onlyMissing: true}"
    before = {EAST: page(*([east] * 128)), WEST: page(*([west] * (total - 128)), lf=False)}
    # Keep the packet below the independent size limit even if all calls are reported.
    args, base, head = pinned_pair(tmp_path, before, pages(east, west), policy=ATOMIC_POLICY)
    if total > 256:
        check_refusal(*invoke(tmp_path, args, head, "portfolio", capfd))
        return
    packet = scan(tmp_path, args, base, head, "portfolio", capfd)
    check_evidence(packet, base, head, expected_policy=ATOMIC_POLICY)
    check_classifications(packet, base, set(), compliant=set(before))


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_unchanged_calls_across_editions(tmp_path, capfd, mode):
    """Neither new file bytes nor revisiting an older pin may displace an unchanged call."""
    before = pages('"new"', '"full"')
    after = pages('"new"', '"full"', True, gap='const cue = "é";\n'.encode())
    args, base, head = pinned_pair(tmp_path, before, after)
    original = scan(tmp_path, args, base, base, mode, capfd)
    check_evidence(original, base, base)
    check_classifications(original, base, set())
    later = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(later, base, head)
    check_classifications(later, base, set())
    assert scan(tmp_path, args, base, base, mode, capfd) == original


def phase_editions(seed):
    rng = random.Random(seed)
    actions = ["exchange", "retain", "west-lf", "shift", "shift-exchange"] * 10
    rng.shuffle(actions)
    before, after, exchanged = {}, {}, set()
    east, west = ("new", "full") if seed % 2 == 0 else ("wax", "dim")
    west_lf = False
    gap = b""
    # Batch every transition in one pair of trees. Distinct literal prefixes keep
    # each edition identifiable, so a later reversal cannot erase an earlier swap.
    for step, action in enumerate(actions):
        folder = f"pages/edition-{step:02}"
        old = pages(f'"{step}-{east}"', f'"{step}-{west}"', west_lf, folder=folder, gap=gap)
        before.update(old)
        if action in ("exchange", "shift-exchange"):
            exchanged.update(old)
            east, west = west, east
        if action in ("shift", "shift-exchange"):
            gap = b"" if gap else "// é\n".encode()
        if action == "west-lf":
            west_lf = not west_lf
        after.update(pages(f'"{step}-{east}"', f'"{step}-{west}"', west_lf, folder=folder, gap=gap))
    return before, after, exchanged


@pytest.mark.parametrize("seed", range(10))
def test_phase_orders(tmp_path, capfd, seed):
    """An exchange must affect just its two callers, even among same-name siblings."""
    before, after, exchanged = phase_editions(seed)
    args, base, head = pinned_pair(tmp_path, before, after)
    mode, other = ("pr", "portfolio") if seed % 2 else ("portfolio", "pr")
    first = scan(tmp_path, args, base, head, mode, capfd)
    # Re-read the original edition between modes. None of the later exchanges
    # should follow the very same paths back into this comparison.
    earlier = scan(tmp_path, args, base, base, mode, capfd)
    check_evidence(earlier, base, base)
    check_classifications(earlier, base, set())
    second = scan(tmp_path, args, base, head, other, capfd)
    assert first["lenses"]["runtime_write_authority"] == second["lenses"]["runtime_write_authority"]
    for packet in (first, second):
        check_evidence(packet, base, head)
    for packet in (first, second):
        check_classifications(packet, base, exchanged)


@pytest.mark.parametrize("mode", ["portfolio", "pr"])
def test_independent_policy_pins(tmp_path, capfd, mode):
    """Byte equality would reject harmless formatting. A digest alone permits an owner change."""
    before, after = pages('"new"', '"full"'), pages('"full"', '"new"', True)
    args, base, head = pinned_pair(tmp_path, before, after)
    pin = args.index("--mutation-policy-sha256") + 1
    external = tmp_path / "calls.json"
    _, args[pin] = write_policy(external, json.dumps(POLICY).encode())
    packet = scan(tmp_path, args, base, head, mode, capfd)
    check_evidence(packet, base, head)
    check_classifications(packet, base, {EAST, WEST})

    # Both byte pins are valid, but the merge base never granted this caller ownership.
    changed = {**POLICY, "owners": [{"prefix": "pages/", "owner": "press"}]}
    _, args[pin] = write_policy(external, json.dumps(changed).encode())
    check_refusal(*invoke(tmp_path, args, head, mode, capfd))


@pytest.mark.parametrize(
    ("mode", "option", "other"),
    [
        ("portfolio", "--expect-merge-base", "--head"),
        ("portfolio", "--policy-sha256", "--mutation-policy-sha256"),
        ("portfolio", "--mutation-policy-sha256", "--policy-sha256"),
        ("portfolio", "--mutation-anchor-blob", "--anchor-blob"),
        ("pr", "--anchor-blob", "--mutation-anchor-blob"),
        ("pr", "--anchor-sha256", "--mutation-anchor-sha256"),
        ("pr", "--mutation-anchor-sha256", "--anchor-sha256"),
    ],
)
def test_invalid_pin_refuses_without_a_report(tmp_path, mode, option, other):
    """A valid pin for the wrong revision or policy must not yield even a partial report."""
    args, _, head = pinned_pair(tmp_path, pages('"new"', '"full"'), pages('"full"', '"new"'))
    args[args.index(option) + 1] = head.commit if other == "--head" else args[args.index(other) + 1]
    check_refusal(*invoke(tmp_path, args, head, mode))
