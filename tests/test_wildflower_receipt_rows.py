"""U-chiron-2041-1 regression. LF loss must preserve history and BASE-RECEIPT path evidence."""

import hashlib
import json
import os
import random
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SEEDS = (2, 3, 8, 10, 11, 12, 14, 16, 21, 22)


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("ending", [b"", b"\n", b"\r"], ids=["interrupted", "control", "cr"])
def test_receipt_rows(tmp_path: Path, seed: int, ending: bytes) -> None:
    repo = tmp_path / "work"
    storage = tmp_path / "evidence"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file",
        "HARNESS_DIR": str(storage),
    }

    def run(*args: str) -> str:
        return subprocess.check_output(args, cwd=repo, env=env, text=True, timeout=5).strip()

    # Reuse an existing local snapshot without creating commits or touching the source index.
    repo.mkdir()
    run("git", "clone", "-q", "--shared", "--no-checkout", str(ROOT), ".")
    run("git", "sparse-checkout", "set", "--no-cone", "/README.md", "/moved *.md")
    run("git", "checkout", "-q", "HEAD")
    env["HARNESS_BASE_SHA"] = run("git", "rev-parse", "HEAD")
    rng = random.Random(seed)
    target = f"moved {rng.getrandbits(32)}.md"
    run("git", "mv", "README.md", target)
    for stage in range(rng.randint(2, 4)):
        with (repo / target).open("a") as stream:
            stream.write(f"stage {stage}\n")
        run("git", "add", "--", target)

    command = ("bash", str(ROOT / "harness" / "receipt.sh"), "true")
    chain = storage / "receipts" / "chain.jsonl"
    assert run(*command).endswith(" exit=0")
    original = chain.read_bytes()
    assert original.count(b"\n") == 1 and original.endswith(b"\n")
    first = json.loads(original)
    assert first["prev_hash"] == "0" * 64
    if ending != b"\n":
        chain.write_bytes(original[:-1] + ending)

    assert run(*command).endswith(" exit=0")
    before, after, tail = chain.read_bytes().split(b"\n")
    assert before == original[:-1] + ending.removesuffix(b"\n")
    assert tail == b""
    second = json.loads(after)
    assert second["prev_hash"] == first["hash"]
    assert second["id"] != first["id"]
    for row in (first, second):
        assert row["changed_paths"] == ["README.md", target]
        digest = row.pop("hash")
        payload = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
        assert hashlib.sha256(payload).hexdigest() == digest


@pytest.mark.parametrize("remove_lf", [True, False])
def test_minimal_append(tmp_path: Path, remove_lf: bool) -> None:
    """Replay the ticket without a base comparison or any staged files."""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True, timeout=5)
    command = ["bash", str(ROOT / "harness" / "receipt.sh"), "true"]
    chain = tmp_path / ".factory" / "receipts" / "chain.jsonl"
    subprocess.run(command, cwd=tmp_path, env=env, check=True, timeout=5)
    original = chain.read_bytes()
    assert original.endswith(b"\n")
    if remove_lf:
        chain.write_bytes(original[:-1])
    subprocess.run(command, cwd=tmp_path, env=env, check=True, timeout=5)
    first, second, tail = chain.read_bytes().split(b"\n")
    assert first + b"\n" == original
    assert tail == b""
    assert json.loads(second)["prev_hash"] == json.loads(first)["hash"]
