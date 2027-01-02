"""U-chiron-3906-1 regression at the public advisory and review-scan boundaries.

README.md describes the detectors. REVIEW-SCAN.md, "Reading a packet" and
"Rechecking the evidence", govern retention, redaction, ranking and digests.
An empty test is visible twice, as a singleton and as a duplicate group member.
Edit the live Python result, since JSON serialization would hide a shared span.
"""

import json
import random
from contextlib import chdir
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import pytest

from factory_core.refactor_policy import projection
from factory_runtime.cli import main
from factory_runtime.review_lenses import advisory
from factory_runtime.review_objects import read_pair
from factory_runtime.review_policy import Authority
from factory_runtime.review_scope import ReviewScope
from tests.arch_scan_support import default_policy_obj, init_repo, run_git, write_policy

# Request paths out of order and put test_n before test_m. Only a.py exists at base.
SOURCES = {
    "z.py": b"# test file\ndef test_z():               pass\n",
    "m.py": b"def test_n(): pass\ndef test_m(): pass\n",
    "c.py": (
        b"def first():\n    x = 1\n    y = 2\n    return x + y\n\n"
        b"def other():\n    x = 1\n    y = 2\n    return x + y\n"
    ),
    "a.py": b"def test_a(): pass\n",
}


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + sha256(data).hexdigest()


@dataclass
class Review:
    repo: Path
    base: str
    scope: ReviewScope
    authority: Authority
    native: dict
    args: list[str]

    def scan(self, matched):
        return advisory(self.repo, self.base, self.scope, self.authority, include_matched=matched)


def run_json(args, capsys):
    code = main(args)
    out, err = capsys.readouterr()
    assert code == 0, err
    assert err == ""
    return json.loads(out)


@pytest.fixture
def review(tmp_path, capsys):
    repo = tmp_path / "store"
    init_repo(repo, bare=True, home=tmp_path)

    def git(*args, data=None):
        # The shared Git fixture supplies an explicit environment and disposable HOME.
        result = run_git(repo, args, home=tmp_path, input_bytes=data)
        return result.stdout.decode().strip()

    def snapshot(files, *parents):
        entries = []
        for path, data in files.items():
            blob = git("hash-object", "-w", "--stdin", data=data)
            entries.append(f"100644 blob {blob}\t{path}\n")
        tree = git("mktree", data="".join(entries).encode())
        return git("commit-tree", tree, *parents, "-m", "snapshot")

    arch = default_policy_obj(rules=[{
        "id": "split", "kind": "forbidden-dependency", "from": ["a/"], "to": ["b/"],
    }])
    anchor = json.dumps(arch).encode()
    base = snapshot({"rule.json": anchor, "a.py": SOURCES["a.py"]})
    head = snapshot({"rule.json": anchor, **SOURCES}, "-p", base)
    _, before, after = read_pair(repo, base, base, head)
    policy = {
        "schema": "factory-owner-refactor/1",
        "repo": "shapes",
        "revision": "r1",
        "effective_merge_base": base,
        "owners": [{"prefix": p, "owner": "L2" if p == "a.py" else "L5"} for p in SOURCES],
        "refactors": [],
        "architecture": arch,
    }
    external, pin = write_policy(tmp_path / "policy.json", policy)
    common = [
        "--repo", str(repo), "--base", base, "--head", head,
        *(arg for path in SOURCES for arg in ("--path", path)),
    ]
    native = run_json(["advisory-scan", *common], capsys)
    args = [
        "review-scan", *common, "--repo-id", "shapes", "--expect-merge-base", base,
        "--anchor-path", "rule.json", "--anchor-blob", before.objects["rule.json"],
        "--anchor-sha256", sha256(anchor).hexdigest(), "--policy", str(external),
        "--policy-sha256", pin,
    ]
    scope = ReviewScope.read(tuple(SOURCES), before, after)
    return Review(repo, base, scope, Authority(policy, projection(policy), {}), native, args)


def expected_index(review, matched):
    """Hand-order the witnesses by kind, path and byte position, including both in m.py."""
    head = review.scope.snapshots["head"]

    def occurrence(path, start, end, line, last):
        return {
            "path": path, "blob": head.objects[path],
            "owner": "L2" if path == "a.py" else "L5",
            "baseline": "matched" if path == "a.py" else "not-observed",
            "span": {"start_byte": start, "end_byte": end, "line": line, "end_line": last},
            "span_sha256": "sha256:" + sha256(SOURCES[path][start:end]).hexdigest(),
        }

    def lead(kind, *members):
        # Only the opaque group fingerprint comes from the standalone detector.
        single = kind == "test_evidence"
        row = {
            "kind": kind, "commit": head.commit, "tree": head.tree,
            "coverage": "bounded", "syntax": "python-ast",
            "fingerprint": None if single else review.native[kind][0]["fingerprint"],
            "signal": "empty-test" if single else None,
            "occurrences": [occurrence(*member) for member in members],
        }
        return {**row, "id": digest(row)}

    # Each function ends just before its final LF. The comment takes the first 12 bytes.
    empty = [
        ("a.py", 0, 18, 1, 1), ("m.py", 0, 18, 1, 1),
        ("m.py", 19, 37, 2, 2), ("z.py", 12, 44, 2, 2),
    ]
    singles = empty if matched else empty[1:]
    return [
        lead("clone_leads", ("c.py", 0, 49, 1, 4), ("c.py", 51, 100, 6, 9)),
        lead("duplicate_test_leads", *empty),
        *(lead("test_evidence", member) for member in singles),
    ]


def check_report(report, expected, native_digest):
    # Exact rows also reject leaked names, source text, edits and unbound IDs.
    assert report["leads"] == expected
    assert report["native"]["digest"] == native_digest
    assert report["native"]["truncated"] == {
        "clone_leads": False, "duplicate_test_leads": False,
        "test_evidence": False, "patch_candidates": False,
    }
    assert report["status"] == "bounded"
    coverage = report["coverage"]
    assert coverage["selected_paths"] == coverage["head"]["observed"] == 4
    assert coverage["changed_paths"] == coverage["changed"]["observed"] == 3
    assert coverage["base"]["observed"] == 1
    assert coverage["base"]["proven-absent"] == 3
    assert coverage["gaps"]["count"] == 0


def test_singleton_editions_keep_the_original_span_and_id(review):
    """Nearby control. A lone z.py edit must leave the input and a prior edition intact."""
    sides = review.scope.snapshots
    scope = ReviewScope.read(("z.py",), sides["base"], sides["head"])
    before = deepcopy(scope)

    def index():
        report = advisory(review.repo, review.base, scope, review.authority, include_matched=False)
        return report["leads"]

    earlier = index()
    expected = [expected_index(review, False)[-1]]
    assert earlier == expected
    current = index()
    assert current == expected
    occurrence = current[0]["occurrences"][0]
    occurrence["span"]["start_byte"] = 13
    old = earlier[0]["occurrences"][0]
    assert [old["span"]["start_byte"], occurrence["span"]["start_byte"], scope == before] == [
        12, 13, True,
    ]
    assert earlier == index() == expected


@pytest.mark.parametrize("matched", [False, True], ids=["pr", "portfolio"])
def test_annotating_empty_test_does_not_rewrite_duplicate_group(review, matched):
    """A shared span changes the other public witness to 13 under its old ID."""
    expected = expected_index(review, matched)
    earlier = review.scan(matched)
    current = review.scan(matched)
    assert earlier["leads"] == current["leads"] == expected
    group = current["leads"][1]
    single = current["leads"][-1]["occurrences"][0]
    single["span"]["start_byte"] = 13
    assert earlier["leads"] == review.scan(matched)["leads"] == expected
    grouped = group["occurrences"][-1]
    assert [grouped["span"]["start_byte"], single["span"]["start_byte"], group == expected[1]] == [
        12, 13, True,
    ]


def test_wholly_matched_group_annotation_stays_out_of_singletons(review):
    """Even with an empty differential, a portfolio group must own its annotations."""
    head = review.scope.snapshots["head"]
    scope = ReviewScope.read(("z.py", "a.py"), head, head)
    policy = {**review.authority.policy, "effective_merge_base": head.commit}
    args = (review.repo, head.commit, scope, Authority(policy, projection(policy), {}))
    differential = advisory(*args, include_matched=False)
    complete = advisory(*args, include_matched=True)
    assert differential["leads"] == []
    assert complete["native"] == differential["native"]
    group, first, last = complete["leads"]
    assert group["kind"] == "duplicate_test_leads"
    assert first["signal"] == last["signal"] == "empty-test"
    assert [(o["path"], o["baseline"]) for o in group["occurrences"]] == [
        ("a.py", "matched"), ("z.py", "matched"),
    ]
    assert group["occurrences"] == first["occurrences"] + last["occurrences"]
    before = deepcopy([first, last])
    group["occurrences"][1]["span"]["note"] = "inspect"
    assert group["occurrences"][1]["span"]["note"] == "inspect"
    assert [first, last] == before


@pytest.mark.parametrize("seed", range(10))
def test_later_annotations_are_local_to_one_occurrence(review, seed):
    """Catch cross-mode, cross-edition and sibling leaks after every edit, including revisits."""
    rng = random.Random(seed)
    inputs = deepcopy((review.scope, review.authority))
    native_digest = digest(review.native)
    indexes = {mode: expected_index(review, mode) for mode in (False, True)}
    history, model = [], []
    first_divergence = None
    for step in range(50):
        matched = rng.choice((False, True))
        result = review.scan(matched)
        check_report(result, indexes[matched], native_digest)
        history.append(result["leads"])
        model.append(deepcopy(indexes[matched]))
        edition = rng.randrange(step) if step % 3 == 2 else step
        row = rng.randrange(len(model[edition]))
        member = rng.randrange(len(model[edition][row]["occurrences"]))
        key = rng.choice(("start_byte", "end_byte", "line", "end_line", "note"))
        value = f"mark-{step}" if key == "note" else 1000 + step
        for editions in (history, model):
            editions[edition][row]["occurrences"][member]["span"][key] = value
        assert (review.scope, review.authority) == inputs
        # Finish all 50 actions even on the unfixed base. Report the first bad edit.
        for i, (actual, expected) in enumerate(zip(history, model, strict=True)):
            if actual != expected and first_divergence is None:
                first_divergence = (
                    f"Seed {seed}, step {step} edited {key} in edition {edition}, "
                    f"row {row}, member {member}. Edition {i} diverged."
                )
    assert first_divergence is None, first_divergence


@pytest.mark.parametrize("mode", ["pr", "portfolio"])
def test_review_scan_preserves_evidence_and_refuses_a_bad_pin(review, tmp_path, capsys, mode):
    """A leaked label, stale digest, misranked reference or partial refusal must fail."""

    def files():
        return {p: p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}

    before = files()
    args = [*review.args, "--mode", mode]
    with chdir(tmp_path):
        packet = run_json(args, capsys)
    assert files() == before
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["mode"] == mode
    payload = {k: v for k, v in packet.items() if k != "packet_digest"}
    assert packet["packet_digest"] == digest(payload)
    encoded = json.dumps(packet)
    for label in ("test_a", "test_m", "test_n", "test_z"):
        assert label not in encoded
    expected = expected_index(review, mode == "portfolio")
    check_report(packet["lenses"]["advisory"], expected, digest(review.native))
    if mode == "portfolio":
        # Owned clone pair, then owned singletons by ID, then the mixed-owner group.
        ordered = [expected[0], *sorted(expected[2:], key=lambda row: row["id"]), expected[1]]
        for candidate, row in zip(packet["candidates"], ordered, strict=True):
            assert candidate["evidence_id"] == row["id"]
            assert candidate["kind"] == row["kind"]
            assert candidate["recurrence"] == len(row["occurrences"])
            assert candidate["coverage"] == "bounded"
        assert packet["candidates"][-1]["owner"] == "unknown"
    else:
        assert "candidates" not in packet

    args[args.index("--policy-sha256") + 1] = "0" * 64
    with chdir(tmp_path):
        code = main(args)
    out, err = capsys.readouterr()
    assert code == 2
    assert out == ""
    assert "policy" in err
    assert files() == before
