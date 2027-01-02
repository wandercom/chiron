"""U-chiron-1428-1: fixture names determine the inventory, including final spaces."""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from harness.repo_rules import SCHEMA, RepoRulesError, main, rule_paths, snapshot

BUD = ".rule-review/rules/bud.md"
FERN = ".claude/rules/fern.md"
SCRIPT = Path(__file__).resolve().parents[1] / "harness" / "repo_rules.py"


def arrange(root: Path, files: dict[str, bytes]) -> list[str]:
    work = root / "work"
    for name, data in files.items():
        source = work / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)
    return ["snapshot", "--workdir", str(work), "--artifacts", str(root / "artifacts")]


def check_inventory(root: Path, files: dict[str, bytes], *, rule_id: str = "08") -> None:
    paths = sorted(files)
    assert rule_paths(root / "work") == paths
    output = root / "artifacts" / "repo-rules"
    manifest = json.loads((output / "manifest.json").read_bytes())
    assert manifest["schema"] == SCHEMA
    assert [entry["path"] for entry in manifest["files"]] == paths
    for entry in manifest["files"]:
        path = entry["path"]
        if path == FERN:
            assert (entry["id"], entry["title"]) == (rule_id, "Fern")
        else:
            assert "id" not in entry and "title" not in entry
        assert entry["sha256"] == hashlib.sha256(files[path]).hexdigest()
        assert (output / path).read_bytes() == files[path]


def run_snapshot(
    args: list[str], encoding: str | None = None
) -> subprocess.CompletedProcess[bytes]:
    env = {"PATH": os.defpath}
    if encoding:
        env["PYTHONIOENCODING"] = encoding
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env=env,
        capture_output=True,
        check=False,
        timeout=5,
    )


@pytest.mark.parametrize(
    ("names", "encoding"),
    [
        pytest.param((BUD + " ",), None, id="space"),
        pytest.param((BUD,), None, id="ordinary"),
        pytest.param((BUD + " ", BUD), None, id="both"),
        pytest.param((BUD + "\u2003",), "ascii", id="em-space-ascii"),
        pytest.param((BUD + "\u2603",), "ascii", id="unicode-ascii"),
    ],
)
def test_unlabelled_paths_keep_spaces_without_a_separator(
    tmp_path: Path, names: tuple[str, ...], encoding: str | None
) -> None:
    """Catch trimming, stray tabs and encoding failures even when trimming hides the EM SPACE."""
    files = dict.fromkeys(names, b"# Bud")
    args = arrange(tmp_path, files)
    result = run_snapshot(args, encoding)
    assert result.returncode == 0, result.stderr
    check_inventory(tmp_path, files)
    assert result.stdout == "".join(name + "\n" for name in sorted(names)).encode("utf-8")


@pytest.mark.parametrize(
    ("second", "expected_encoding"),
    [(BUD, "latin1"), (BUD + "£", "latin1"), (BUD + "☃", "utf-8")],
)
def test_encoding_applies_to_the_whole_inventory(
    tmp_path: Path, second: str, expected_encoding: str
) -> None:
    """Catch forced UTF-8 for café or a late encoding switch after printing the first row."""
    files = {
        FERN: "---\nid: café\ntitle: Fern\n---\n# Fern\n".encode("utf-8"),
        second: b"# Bud",
    }
    result = run_snapshot(arrange(tmp_path, files), "latin1")
    assert result.returncode == 0, result.stderr
    check_inventory(tmp_path, files, rule_id="café")
    assert result.stdout == f"{FERN}\tcafé\n{second}\n".encode(expected_encoding)


@pytest.mark.parametrize("seed", range(10))
def test_inventory_survives_creation_order_and_rereads(
    tmp_path: Path, seed: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """Catch lost suffixes, swapped copies, stale entries and labels attached to the wrong path."""
    rng = random.Random(seed)
    pool = [BUD, BUD + " ", BUD + "  ", BUD + "\t", ".rule-review/rules/hill/top.md", FERN]
    mismatches = []
    for step in range(50):
        root = tmp_path / str(step)
        names = rng.sample(pool, rng.randint(1, len(pool)))
        files = {name: f"# Leaf {step}-{i}\n".encode() for i, name in enumerate(names)}
        if FERN in files:
            files[FERN] = b"---\nid: '08'\ntitle: Fern\n---\n# Fern\n"
        args = arrange(root, files)
        expected = "".join(
            name + ("\t08" if name == FERN else "") + "\n" for name in sorted(files)
        )
        for read in range(2):
            status = main(args)
            captured = capsys.readouterr()
            assert status == 0, (step, read, captured.err)
            check_inventory(root, files)
            if captured.out != expected:
                mismatches.append((step, read, expected, captured.out))
    # Exercise the full sequence even when the first fixture exposes the formatting defect.
    assert not mismatches, mismatches[0]


def test_frozen_snapshot_rejects_removing_a_final_space(tmp_path: Path) -> None:
    """A rename with identical bytes must not silently replace the frozen inventory."""
    files = {BUD + " ": b"# Bud"}
    args = arrange(tmp_path, files)
    work = tmp_path / "work"
    artifacts = tmp_path / "artifacts"
    assert main(args) == 0
    check_inventory(tmp_path, files)
    output = artifacts / "repo-rules"
    original = (output / "manifest.json").read_bytes()
    (work / (BUD + " ")).rename(work / BUD)
    with pytest.raises(RepoRulesError, match="frozen"):
        snapshot(work, artifacts)
    result = run_snapshot(args)
    assert result.returncode == 1, result.stderr
    assert b"frozen" in result.stderr.lower()
    assert b"Traceback" not in result.stderr
    assert (output / "manifest.json").read_bytes() == original
    assert (output / (BUD + " ")).read_bytes() == b"# Bud"
    assert not (output / BUD).exists()
