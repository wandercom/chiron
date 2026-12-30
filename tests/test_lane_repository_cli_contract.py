"""S-chiron-209-1 requires CLI receipts to describe the actual lane and frozen files."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from factory_runtime.snapshot import verify_frozen_tree

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def lane(tmp_path: Path) -> Path:
    source = tmp_path / "lane"
    subprocess.run(
        ["git", "init", "-q", str(source)],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"},
        check=True,
        timeout=15,
    )
    (source / "note.txt").write_bytes(b"blue\n")
    (source / "data.bin").write_bytes(b"\x00\xff\x01")
    (source / "draft.txt").write_bytes(b"omit this\n")
    return source


def run_cli(lane: Path, command: str, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "harness.lane_repository",
            command,
            "--source",
            str(lane),
            *options,
        ],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "HOME": str(lane.parent)},
        capture_output=True,
        text=True,
        timeout=15,
    )


def freeze(lane: Path, *options: str) -> subprocess.CompletedProcess[str]:
    return run_cli(
        lane,
        "freeze",
        "--store",
        str(lane.parent / "snapshots"),
        "--durable-through",
        str(lane.parent),
        *options,
    )


@pytest.mark.parametrize("option", ["--target-manifest-digest", "--control-root"])
def test_freeze_refuses_incomplete_run_binding(lane: Path, option: str) -> None:
    """A partial binding must neither produce a receipt nor fail for an unrelated reason."""
    value = str(lane.parent) if option == "--control-root" else "sha256:" + "a" * 64
    result = freeze(lane, option, value)

    assert result.returncode == 70, result.stderr
    assert result.stdout == ""
    assert "--control-root and --target-manifest-digest must be given together" in result.stderr


@pytest.mark.parametrize(
    ("excluded", "expected"),
    [
        (("draft.txt",), {"note.txt": b"blue\n", "data.bin": b"\x00\xff\x01"}),
        (("data.bin", "note.txt"), {"draft.txt": b"omit this\n"}),
    ],
)
def test_freeze_reports_only_the_projected_files(
    lane: Path, excluded: tuple[str, ...], expected: dict[str, bytes]
) -> None:
    """Catch excluded bytes leaking into the snapshot or counts and misleading handoff JSON."""
    config = lane.parent / "projection.conf"
    rules = "".join(f"freeze-exclude: {name}\n" for name in excluded)
    config.write_text(rules, encoding="utf-8")

    result = freeze(lane, "--projection-conf", str(config))

    assert result.returncode == 0, result.stderr
    export = json.loads(result.stdout)
    directory = Path(export["snapshot_directory"])
    assert directory.resolve().is_relative_to((lane.parent / "snapshots").resolve())
    # The manifest preserves source modes even when the published files are read-only.
    digest = export["tree_digest"]
    assert digest
    snapshot = verify_frozen_tree(directory, expected_digest=digest)
    assert snapshot.digest == digest
    files = Path(export["files_directory"])
    assert snapshot.files_directory == files
    assert {entry.name: entry.read_bytes() for entry in files.iterdir()} == expected
    assert isinstance(export["excluded_entries"], list)
    assert sorted(export["excluded_entries"]) == sorted([".git", *excluded])
    # JSON true compares equal to 1 in Python, including in the single-file case.
    assert type(export["source_file_count"]) is int
    assert export["source_file_count"] == len(expected)
    assert type(export["source_bytes"]) is int
    assert export["source_bytes"] == sum(map(len, expected.values()))
    assert export["git_invoked_after_handoff"] is False


def test_validate_declares_agent_ownership_after_launch(lane: Path) -> None:
    """Validation must not imply that the host can keep using Git after launch."""
    result = run_cli(lane / ".." / lane.name, "validate")

    assert result.returncode == 0, result.stderr
    validation = json.loads(result.stdout)
    assert validation["root"] == str(lane.resolve())
    assert validation["ownership_after_launch"] == "agent-owned-radioactive-no-host-git"
