"""A narrow runner selection cannot certify partial coverage of a frozen strategy."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CLI = REPO / "harness" / "discovery_check.py"
A, B = "tests/a.py", "tests/b.py"
BROAD = ("tests/*.py",)
SPLIT = (A, B)


def run(*args: str, cwd: Path = REPO) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, env={"PATH": os.environ["PATH"]}, text=True, capture_output=True,
        timeout=20,
    )


@pytest.fixture(scope="module")
def candidate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    # Reuse an existing revision in a clean local checkout without making any commits.
    tree = tmp_path_factory.mktemp("candidate")
    run("git", "clone", "--local", "--shared", "--quiet", str(REPO), str(tree)).check_returncode()
    revision = run("git", "rev-parse", "HEAD", cwd=tree)
    revision.check_returncode()
    return tree, revision.stdout.strip()


class Discovery:
    def __init__(self, root: Path, tree: Path, sha: str, globs: tuple[str, ...]):
        self.files = root / "files"
        (self.files / "tests").mkdir(parents=True)
        (self.files / A).write_text("def test_R1(): pass\n")
        (self.files / B).write_text("def test_extra(): pass\n")
        self.launch = root / "tmux-lanes/tester-launch.jsonl"
        self.launch.parent.mkdir()
        self.record_export({"files_directory": str(self.files)})
        strategy = root / "artifacts/testing-strategy.md"
        strategy.parent.mkdir()
        strategy.write_text(
            "planned-case: R1 Critical\n" + "".join(f"test-modules: {g}\n" for g in globs)
        )
        self.common = ("--root", str(root), "--candidate-sha", sha, "--strategy", str(strategy))
        self.tree = tree
        self.receipt = root / "discovery" / f"tester-{sha}.json"

    def record_export(self, export: dict[str, object]) -> None:
        freeze = {"schema_version": "factory-tmux-lane-freeze/1", "export": export}
        self.launch.write_text(json.dumps(freeze) + "\n")

    def check(
        self, *modules: str, pattern: str = A, skipped: tuple[str, ...] = (),
    ) -> subprocess.CompletedProcess[str]:
        # Supply controlled runner output through the CLI's inventory command seam.
        inventory = {
            "schema_version": "factory-test-inventory/1",
            "tests": [{"module": m, "name": "R1" if m == A else "extra"} for m in modules],
            "skipped": [{"module": m, "name": "extra"} for m in skipped],
        }
        return run(
            sys.executable, "-B", str(CLI), *self.common, "--tree", str(self.tree),
            "--pattern", pattern, "--", sys.executable, "-c", "import sys; print(sys.argv[1])",
            json.dumps(inventory),
        )

    def require(self) -> subprocess.CompletedProcess[str]:
        return run(sys.executable, "-B", str(CLI), "require", *self.common)


@pytest.fixture(params=[BROAD, SPLIT], ids=["wildcard", "separate"])
def discovery(
    tmp_path: Path, candidate: tuple[Path, str], request: pytest.FixtureRequest,
) -> Discovery:
    return Discovery(tmp_path, *candidate, request.param)


@pytest.mark.parametrize("pattern", [A, "tests/*.py"])
def test_complete_receipt_covers_both_modules(discovery: Discovery, pattern: str) -> None:
    result = discovery.check(A, B, pattern=pattern)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt == json.loads(discovery.receipt.read_text())
    assert sorted(receipt["modules"]) == [A, B]
    required = discovery.require()
    assert required.returncode == 0, required.stderr
    assert json.loads(required.stdout)["slots"] == ["tester"]


@pytest.mark.parametrize("skipped", [(), (B,)], ids=["missing", "skipped-only"])
def test_partial_retry_revokes_success(discovery: Discovery, skipped: tuple[str, ...]) -> None:
    previous = discovery.check(A, B, pattern="tests/*.py")
    assert previous.returncode == 0, previous.stderr
    assert discovery.receipt.is_file()
    result = discovery.check(A, skipped=skipped)
    assert result.returncode == 70, result.stdout
    assert B in result.stderr
    assert not discovery.receipt.exists()
    rejected = discovery.require()
    assert rejected.returncode == 70, rejected.stdout
    assert rejected.stderr.strip()


def test_require_rejects_partial_receipt(discovery: Discovery) -> None:
    result = discovery.check(A, B)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(discovery.receipt.read_text())
    receipt["modules"] = [A]
    discovery.receipt.write_text(json.dumps(receipt))
    rejected = discovery.require()
    assert rejected.returncode == 70, rejected.stdout
    assert rejected.stderr.strip()


def test_require_needs_readable_export(discovery: Discovery) -> None:
    result = discovery.check(A, B, pattern="tests/*.py")
    assert result.returncode == 0, result.stderr
    discovery.files.rename(discovery.files.with_name("removed"))
    rejected = discovery.require()
    assert rejected.returncode == 70, rejected.stdout
    assert rejected.stderr.strip()


def test_unmatched_pattern_fails_even_with_full_inventory(discovery: Discovery) -> None:
    result = discovery.check(A, B, pattern="tests/no_match.py")
    assert result.returncode == 70, result.stdout
    assert result.stderr.strip()
    assert not discovery.receipt.exists()


def test_pattern_adds_to_strategy(tmp_path: Path, candidate: tuple[Path, str]) -> None:
    discovery = Discovery(tmp_path, *candidate, (A,))
    result = discovery.check(A, pattern=B)
    assert result.returncode == 70, result.stdout
    assert B in result.stderr
    assert not discovery.receipt.exists()


@pytest.mark.parametrize("globs", [BROAD, (B, A)], ids=["wildcard", "first-glob"])
def test_partial_inventory_cannot_create_receipt(
    tmp_path: Path, candidate: tuple[Path, str], globs: tuple[str, ...],
) -> None:
    discovery = Discovery(tmp_path, *candidate, globs)
    result = discovery.check(A)
    assert result.returncode == 70, result.stdout
    assert B in result.stderr
    assert not discovery.receipt.exists()
    rejected = discovery.require()
    assert rejected.returncode == 70, rejected.stdout
    assert rejected.stderr.strip()


@pytest.fixture
def recorded(tmp_path: Path, candidate: tuple[Path, str]) -> Discovery:
    """Establish a valid receipt against a real two-file export before damaging it."""
    discovery = Discovery(tmp_path, *candidate, BROAD)
    run("git", "init", "--quiet", str(discovery.files)).check_returncode()
    frozen = run(
        sys.executable, "-B", str(CLI.with_name("lane_repository.py")), "freeze",
        "--source", str(discovery.files), "--store", str(tmp_path / "snapshots"),
        "--durable-through", str(tmp_path),
    )
    assert frozen.returncode == 0, frozen.stderr
    export = json.loads(frozen.stdout)
    assert export["source_file_count"] == 2
    discovery.files = Path(export["files_directory"])
    discovery.record_export(export)
    result = discovery.check(A, B, pattern="tests/*.py")
    assert result.returncode == 0, result.stderr
    receipt = json.loads(discovery.receipt.read_text())
    assert receipt == json.loads(result.stdout)
    assert sorted(receipt["modules"]) == [A, B]
    required = discovery.require()
    assert required.returncode == 0, required.stderr
    assert json.loads(required.stdout)["slots"] == ["tester"]
    return discovery


def remove_b(discovery: Discovery) -> None:
    module = discovery.files / B
    mode = module.parent.stat().st_mode
    module.parent.chmod(0o755)
    try:
        module.unlink()
    finally:
        module.parent.chmod(mode)


def test_discovery_revokes_receipt_after_partial_export(recorded: Discovery) -> None:
    remove_b(recorded)
    result = recorded.check(A)
    assert result.returncode == 70, result.stdout
    assert result.stderr.strip()
    assert not recorded.receipt.exists()


def test_require_rejects_partial_receipt_matching_surviving_files(recorded: Discovery) -> None:
    # The receipt and the remaining wildcard matches agree, but the freeze bound both files.
    remove_b(recorded)
    receipt = json.loads(recorded.receipt.read_text())
    receipt["modules"] = [A]
    recorded.receipt.write_text(json.dumps(receipt))
    rejected = recorded.require()
    assert rejected.returncode == 70, rejected.stdout
    assert rejected.stderr.strip()


@pytest.mark.parametrize("field", ["tree_digest", "source_file_count", "files_directory"])
@pytest.mark.parametrize("operation", ["require", "discover"])
def test_snapshot_binding_mismatch(
    recorded: Discovery, tmp_path: Path, field: str, operation: str,
) -> None:
    # The original source still has identical modules, but is outside the snapshot.
    replacements = {
        "tree_digest": "sha256:" + "0" * 64,
        "source_file_count": 1,
        "files_directory": str(tmp_path / "files"),
    }
    export = json.loads(recorded.launch.read_text())["export"]
    export[field] = replacements[field]
    recorded.record_export(export)
    result = recorded.require() if operation == "require" else recorded.check(A, B)
    assert result.returncode == 70, result.stdout
    assert result.stderr.strip()
    if operation == "discover":
        assert not recorded.receipt.exists()


@pytest.mark.parametrize("operation", ["discover", "require"])
def test_changed_bytes_with_same_module_count(recorded: Discovery, operation: str) -> None:
    module = recorded.files / B
    mode = module.stat().st_mode
    module.chmod(0o644)
    try:
        module.write_text("def test_extra(): fail\n")
    finally:
        module.chmod(mode)
    result = recorded.require() if operation == "require" else recorded.check(A, B)
    assert result.returncode == 70, result.stdout
    assert result.stderr.strip()
    if operation == "discover":
        assert not recorded.receipt.exists()
