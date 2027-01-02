"""U-chiron-2741-1 regression at the public review-scan boundary.

docs/REVIEW-SCAN.md, "Reading a packet" and "Rechecking the evidence" govern
scope, move inventory and digests. The import counts come from the layout.
Only ../b/note.ts reaches the forbidden target before the move. Afterwards
./note.ts reaches it too. The standalone scan witnesses the unfiltered report.
"""

import hashlib
import json
import os
import random
import stat
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest

MODES = ("pr", "portfolio")
ANCHOR = ".rule-review/rules/boundary.json"
RULE = {"id": "rail", "kind": "forbidden-dependency", "from": ["a/", "b/"], "to": ["b/note.ts"]}
POLICY = json.dumps({"schema": "factory-arch-policy/1", "revision": "r1", "rules": [RULE]}).encode()
PIN = hashlib.sha256(POLICY).hexdigest()
LOCAL = 'import "./note.ts";'
DIRECT = 'import "../b/note.ts";'
CARD = f"{LOCAL}\n{DIRECT}"


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Comparison:
    root: Path
    base: str
    head: str
    anchor_blob: str
    names: tuple[str, ...]

    def common_args(self):
        return [
            "--repo", str(self.root / "store"),
            "--base", self.base, "--head", self.head,
            "--policy", str(self.root / "policy.json"), "--policy-sha256", PIN,
        ]

    def review_args(self, mode, paths):
        return [
            "review-scan", *self.common_args(), "--mode", mode, "--repo-id", "layout",
            "--expect-merge-base", self.base, "--anchor-path", ANCHOR,
            "--anchor-blob", self.anchor_blob, "--anchor-sha256", PIN,
            *(arg for path in paths for arg in ("--path", path)),
        ]


def move_sources(root, sources):
    """Import both snapshots at once so each seed can afford its own isolated store."""
    repo = root / "store"
    repo.mkdir()
    (root / "policy.json").write_bytes(POLICY)

    def git(*args, data=None):
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, timeout=10, input=data,
            env={"PATH": os.environ["PATH"], "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1"},
        )

    header = (
        "commit refs/heads/main\n"
        "committer fixture <fixture@example.invalid> 946684800 +0000\ndata 6\nlayout\n"
    )
    files = {ANCHOR: POLICY.decode(), "a/note.ts": "// # Loop", "b/note.ts": "// # Loop"}
    files.update({f"a/{name}": text for name, text in sources.items()})
    base_files = "".join(
        f"M 100644 inline {path}\ndata {len(text.encode())}\n{text}\n"
        for path, text in files.items()
    )
    moves = "".join(f"R a/{name} b/{name}\n" for name in sources)
    git("init", "-q", "--template=", "-b", "main")
    git(
        "-c", "fastimport.unpackLimit=1", "fast-import", "--quiet",
        data=f"{header}{base_files}\n{header}{moves}\ndone\n",
    )
    git("read-tree", "-m", "-u", "HEAD")
    base, head, blob = git("rev-parse", "HEAD^", "HEAD", f"HEAD^:{ANCHOR}").splitlines()
    return Comparison(root, base, head, blob, tuple(sources))


def snapshot(root):
    # Names and sizes alone miss in-place edits and permission changes.
    entries = {}
    for path in (root, *root.rglob("*")):
        mode = path.lstat().st_mode
        entries[path.relative_to(root)] = (mode, path.read_bytes() if stat.S_ISREG(mode) else None)
    return entries


def invoke(root, args):
    before = snapshot(root)
    result = subprocess.run(
        [sys.executable, "-B", "-P", "-m", "factory_runtime.cli", *args],
        cwd=root, text=True, capture_output=True, timeout=15,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
    )
    assert snapshot(root) == before
    return result


def read_json(result):
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)  # Reject empty, multiple or contaminated packets.


def native_report(case):
    report = read_json(invoke(case.root, ["arch-scan", *case.common_args()]))
    assert report["schema"] == "factory-arch-scan/1"
    return report


def review(case, mode, paths):
    packet = read_json(invoke(case.root, case.review_args(mode, paths)))
    assert packet["schema"] == "factory-review-scan/1"
    assert packet["mode"] == mode
    payload = {k: v for k, v in packet.items() if k != "packet_digest"}
    assert packet["packet_digest"] == digest(payload)
    subject = packet["subject"]
    assert subject["base"] == subject["merge_base"] == case.base
    assert subject["head"] == case.head
    assert sorted(subject["paths"]) == sorted(paths)
    policy = packet["policy"]
    assert (policy["schema"], policy["revision"]) == ("factory-arch-policy/1", "r1")
    assert policy["sha256"] == policy["anchor"]["sha256"] == "sha256:" + PIN
    assert policy["anchor"]["blob"] == case.anchor_blob
    assert policy["anchor"]["commit"] == case.base
    assert policy["anchor"]["path"] == ANCHOR
    arch = packet["lenses"]["architecture"]
    assert arch["native"]["schema"] == "factory-arch-scan/1"
    assert type(arch["omitted_findings"]) is int
    for group in ("findings", "history", "uncertain"):
        assert isinstance(arch[group], list)
    check_move_inventory(packet, paths, case.names)
    return packet


def check_move_inventory(packet, paths, names):
    """Inventory partitions addresses, whereas omitted_findings counts detector rows."""
    changed = packet["inventory"]["changed"]
    items = changed["paths"]["items"]
    rows = {row["path"]: row for row in items}
    assert changed["total"] == changed["tree_entry_total"] == 2 * len(names)
    assert changed["paths"]["count"] == len(rows) == len(items) == changed["total"]
    assert changed["paths"]["digest"] == digest(items)
    for name in names:
        old, new = f"a/{name}", f"b/{name}"
        deleted, added = rows[old], rows[new]
        assert deleted["change"] == "deleted" and added["change"] == "added"
        assert deleted["base"] == added["head"]
        assert deleted["base"]["mode"] == "100644"
        assert deleted["head"] is None and added["base"] is None
        assert deleted["status"] == ("proven-absent" if "a" in paths or old in paths else "omitted")
        assert added["status"] == ("observed" if "b" in paths or new in paths else "omitted")
    counts = Counter(row["status"] for row in items)
    assert Counter(changed["counts"]) == counts
    assert changed["in_scope"] == len(items) - counts["omitted"]
    coverage = packet["lenses"]["architecture"]["coverage"]
    assert coverage["changed_paths"] == len(items)
    assert coverage["changed"]["omitted"] == changed["counts"]["omitted"] == counts["omitted"]


def import_line(occurrence, source, data):
    """Verify the published byte range against the unchanged source in both trees."""
    assert occurrence["path"] == source["path"]
    assert occurrence["blob"] == source["blob"]
    span = occurrence["span"]
    start, end = span["start_byte"], span["end_byte"]
    assert 0 <= start < end <= len(data)
    assert occurrence["span_sha256"] == "sha256:" + hashlib.sha256(data[start:end]).hexdigest()
    line = data[:start].count(b"\n")
    assert span["line"] == line + 1
    return data.splitlines()[line].decode()


def check_move_row(row, case, status, selected, head_count):
    data = (case.root / "store/b/card.ts").read_bytes()
    assert row["status"] == status
    assert row["head_selected"] is selected
    assert row["edge_kind"] == "import"
    assert row["rule_id"] == "rail" and row["rule_digest"] == digest(RULE)
    assert row["base"]["source"]["blob"] == row["head"]["source"]["blob"]
    for side, commit, path, count in (
        ("base", case.base, "a/card.ts", 1),
        ("head", case.head, "b/card.ts", head_count),
    ):
        evidence = row[side]
        assert evidence["commit"] == commit
        assert evidence["source"]["path"] == path
        assert evidence["target"]["path"] == "b/note.ts"
        assert evidence["count"] == len(evidence["occurrences"]) == count
        lines = [import_line(hit, evidence["source"], data) for hit in evidence["occurrences"]]
        assert sorted(lines) == sorted([DIRECT] if count == 1 else [DIRECT, LOCAL])


@pytest.fixture(scope="module")
def full_move_digest(tmp_path_factory):
    """Fixed Git identities make this one independent receipt applicable to all six selections."""
    case = move_sources(tmp_path_factory.mktemp("native"), {"card.ts": CARD})
    native = native_report(case)
    delta, = native["differential"]
    assert delta["identity"]["source_path"] == "b/card.ts"
    assert delta["renamed_from"] == "a/card.ts"
    assert (delta["status"], delta["base_occurrences"], delta["head_occurrences"]) == (
        "worsened", 1, 2,
    )
    return digest(native)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("paths", [("a",), ("b",), ("a", "b")], ids=["old", "head", "both"])
def test_worsened_move_uses_head_scope(tmp_path, mode, paths, full_move_digest):
    """Regression. Selecting the deletion cannot publish the omitted destination."""
    case = move_sources(tmp_path, {"card.ts": CARD})
    packet = review(case, mode, paths)
    selected = "b" in paths
    arch = packet["lenses"]["architecture"]
    assert arch["native"]["digest"] == full_move_digest
    assert arch["status"] == "bounded"
    assert arch["history"] == arch["uncertain"] == []
    if mode == "portfolio":
        assert packet["candidates"] == []
    assert (len(arch["findings"]), arch["omitted_findings"]) == (int(selected), int(not selected))
    if selected:
        check_move_row(arch["findings"][0], case, "worsened", True, 2)


@pytest.mark.parametrize("mode", MODES)
def test_selecting_only_the_target_omits_each_source_once(tmp_path, mode):
    """Four changed paths and three head imports represent just two excluded rows."""
    case = move_sources(tmp_path, {"card.ts": CARD, "fresh.ts": LOCAL})
    packet = review(case, mode, ["b/note.ts"])
    arch = packet["lenses"]["architecture"]
    assert arch["findings"] == arch["history"] == arch["uncertain"] == []
    assert arch["omitted_findings"] == 2
    assert arch["native"]["digest"] == digest(native_report(case))


@pytest.mark.parametrize("mode", MODES)
def test_inherited_move_without_any_selected_head_source(tmp_path, mode):
    """Filtering all rows by head selection would erase the only history in this packet."""
    case = move_sources(tmp_path, {"card.ts": DIRECT})
    packet = review(case, mode, ["a/card.ts"])
    arch = packet["lenses"]["architecture"]
    assert arch["findings"] == arch["uncertain"] == []
    assert arch["omitted_findings"] == 0
    inherited, = arch["history"]
    check_move_row(inherited, case, "inherited", False, 1)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "paths",
    [("a/card.ts", "b/fresh.ts"), ("b/card.ts", "a/fresh.ts", "b/note.ts")],
    ids=["new-selected", "new-omitted"],
)
def test_new_match_and_inherited_move_have_different_scope(tmp_path, mode, paths):
    """Selecting the deletion retains history but cannot admit a new match at the target."""
    case = move_sources(tmp_path, {"card.ts": DIRECT, "fresh.ts": LOCAL})
    packet = review(case, mode, paths)
    arch = packet["lenses"]["architecture"]
    assert arch["uncertain"] == []
    inherited, = arch["history"]
    selected = "b/card.ts" in paths
    check_move_row(inherited, case, "inherited", selected, 1)
    if mode == "portfolio":
        expected = [inherited["id"]] if selected else []
        assert [c["evidence_id"] for c in packet["candidates"]] == expected
    if "b/fresh.ts" in paths:
        assert arch["omitted_findings"] == 0
        new, = arch["findings"]
        assert new["status"] == "new" and new["head_selected"] is True
        assert new["head"]["source"]["path"] == "b/fresh.ts"
        assert (new["base"]["count"], new["head"]["count"]) == (0, 1)
    else:
        assert arch["findings"] == []
        assert arch["omitted_findings"] == 1


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ('import "./missing.ts";', "unresolved-dependency"),
        ('const load = require; load("./note.ts");', "parse-uncertain"),
    ],
    ids=["unresolved", "loader-alias"],
)
def test_base_gap_survives_omitted_destination(tmp_path, mode, extra, reason):
    """An uncertain comparison must neither vanish nor count as an excluded finding."""
    case = move_sources(tmp_path, {"card.ts": f"{CARD}\n{extra}"})
    packet = review(case, mode, ["a/card.ts"])
    arch = packet["lenses"]["architecture"]
    assert arch["findings"] == arch["history"] == []
    assert arch["omitted_findings"] == 0
    row, = arch["uncertain"]
    check_move_row(row, case, "unknown", False, 2)
    assert arch["status"] == row["coverage"] == "unknown"
    assert row["reason"] == reason
    assert arch["coverage"]["gaps"]["items"] == [
        {"side": "base", "path": "a/card.ts", "status": reason}
    ]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("flag", ["--policy-sha256", "--anchor-sha256", "--anchor-blob"])
def test_mismatched_pin_refuses_without_a_packet(tmp_path, mode, flag):
    """A well-formed but incorrect authority pin must refuse before disclosing a report."""
    case = move_sources(tmp_path, {"card.ts": CARD})
    args = case.review_args(mode, ["a"])
    index = args.index(flag) + 1
    args[index] = "8" * len(args[index])
    result = invoke(case.root, args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.strip()


def generated_moves(rng):
    sources, expected = {}, {}
    # The 50 moves commute. Unique blobs let a single comparison check every action.
    for step in range(50):
        name = f"card-{step:02}.ts"
        direct, local = rng.randrange(3), rng.randint(1, 2)
        sources[name] = "\n".join([f"// {name}"] + [DIRECT] * direct + [LOCAL] * local)
        expected[f"b/{name}"] = ("worsened" if direct else "new", direct, direct + local)
    return sources, expected


def check_seed(root, seed):
    root.mkdir()
    rng = random.Random(seed)
    sources, expected = generated_moves(rng)
    case = move_sources(root, sources)
    old = rng.sample(list(sources), rng.choice((0, 6, 12)))
    selected = rng.sample(list(expected), rng.randint(3, 18))
    paths = ["b/note.ts", *(f"a/{name}" for name in old), *selected]
    native = native_report(case)
    full = [
        (d["identity"]["source_path"], d["status"], d["base_occurrences"], d["head_occurrences"])
        for d in native["differential"]
    ]
    assert sorted(full) == sorted((path, *counts) for path, counts in expected.items())
    mode, other_mode = rng.sample(MODES, 2)
    first = review(case, mode, paths)
    other = review(case, other_mode, paths)
    assert review(case, mode, paths) == first
    assert first["inventory"] == other["inventory"]
    arch = first["lenses"]["architecture"]
    assert arch == other["lenses"]["architecture"]
    assert arch["native"]["digest"] == digest(native)
    assert arch["history"] == arch["uncertain"] == []
    leaked = [
        row["head"]["source"]["path"]
        for row in arch["findings"]
        if row["head_selected"] is not True
    ]
    assert leaked == []
    actual = [
        (row["head"]["source"]["path"], row["status"], row["base"]["count"], row["head"]["count"])
        for row in arch["findings"]
    ]
    assert sorted(actual) == sorted((path, *expected[path]) for path in selected)
    assert arch["omitted_findings"] == len(expected) - len(selected)


def test_seeded_moves_survive_reopening(tmp_path):
    """Count each hidden row once even with many moves, repeated imports and mixed scopes."""
    # Parallelize independent stores only. Each trace reopens its own store in order.
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = [pool.submit(check_seed, tmp_path / f"seed-{seed}", seed) for seed in range(10)]
    errors = []
    for seed, run in enumerate(runs):
        if (error := run.exception()) is not None:
            error.add_note(f"Failed layout seed {seed}")
            errors.append(error)
    if errors:
        raise BaseExceptionGroup("Review scope failures by seed", errors)
