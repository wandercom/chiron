"""Regression for the source and spec binding in docs/PREPARED-REQUEST.md (version 3).

A copied receipt cannot change the pinned document's identity. The wording of
the rendered task, and hence its digest, may change independently.
"""

import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from factory_runtime.prepared_request import prepare_queue_handoff, receipt_document

REPOSITORY_ID = "fixture-repository"
IDENTITY_FIELDS = ("spec_identity_sha256", "source_ref", "source_evidence_sha256")
REWORDED_TASK_SHA256 = sha256(b"Arrange all labels in ascending order.\n").hexdigest()


def _git(repository: Path, *args: str) -> str:
    # Detached Git maintenance can remove its lock between the two file snapshots.
    return subprocess.check_output(
        [
            "git",
            "-c",
            "maintenance.auto=false",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *args,
        ],
        cwd=repository,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(repository.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
        },
        text=True,
    ).strip()


def _file_state(root: Path) -> dict[Path, tuple[int, bytes]]:
    return {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def documented_request(tmp_path: Path):
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init", "-q", "--template=")
    _git(repository, "commit", "--allow-empty", "-qm", "Task target")
    commit, tree = _git(repository, "rev-parse", "HEAD", "HEAD^{tree}").splitlines()

    fields = {
        "request": {
            "id": "fixture-request",
            "revision": 1,
            "source_ref": "fixture-source-1",
            "source_state": "verified",
            "evidence_sha256": sha256(b"source evidence").hexdigest(),
        },
        "target": {"repository_id": REPOSITORY_ID, "commit": commit, "tree": tree},
        "plan": {
            "capability": "Sort labels.",
            "architecture": "Sort a copy of the input.",
            "testing": "Check order and repeated labels.",
        },
        "spec_identity": {
            "goal": "Order the labels.",
            "contract": "Return every label in ascending order.",
            "risk": "Repeated labels could be lost.",
        },
    }
    document = {"schema": "factory-prepared-task-document/1", **fields}
    blob = (json.dumps(document, indent=3) + "\n\n").encode()
    path = repository / "task.json"
    path.write_bytes(blob)
    _git(repository, "add", path.name)
    _git(repository, "commit", "-qm", "Track the task document")

    request = {
        "schema": "factory-prepared-request/3",
        **fields,
        "task_document_ref": {
            "repository_id": REPOSITORY_ID,
            "commit": _git(repository, "rev-parse", "HEAD"),
            "path": path.name,
            "sha256": sha256(blob).hexdigest(),
        },
    }
    return repository, request, blob


@pytest.fixture
def documented_receipt(tmp_path: Path, documented_request):
    repository, request, blob = documented_request
    handoff = prepare_queue_handoff(request, repository=repository, repository_id=REPOSITORY_ID)
    receipt = handoff["queue_receipt"]
    assert receipt["schema"] == "factory-prepared-queue-receipt/2"

    # HEAD and the worktree describe the same task, but only the pinned commit has these bytes.
    path = repository / request["task_document_ref"]["path"]
    path.write_bytes(json.dumps(json.loads(blob)).encode())
    _git(repository, "commit", "-qam", "Reformat the task document")
    before = _file_state(tmp_path)
    yield repository, receipt, blob
    assert _file_state(tmp_path) == before


def _canonical_sha256(value: dict) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest()


def _assert_document_identity(receipt: dict, blob: bytes) -> None:
    document = json.loads(blob)
    assert receipt["source_ref"] == document["request"]["source_ref"]
    assert receipt["source_evidence_sha256"] == document["request"]["evidence_sha256"]
    assert receipt["spec_identity_sha256"] == _canonical_sha256(document["spec_identity"])


def test_receipt_document_returns_exact_pinned_blob(documented_receipt):
    repository, receipt, blob = documented_receipt
    _assert_document_identity(receipt, blob)
    result = receipt_document(repository=repository, receipt=receipt)
    assert isinstance(result, bytes)
    assert result == blob


@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_receipt_document_rejects_changed_identity(documented_receipt, field):
    repository, receipt, _ = documented_receipt
    # Keep the length and syntax valid so only disagreement with the blob can cause refusal.
    original = receipt[field]
    replacement = original[:-1] + ("1" if original.endswith("0") else "0")
    changed = {**receipt, field: replacement}
    with pytest.raises(ValueError):
        receipt_document(repository=repository, receipt=changed)


@pytest.mark.parametrize("field", IDENTITY_FIELDS)
def test_receipt_document_requires_each_identity_field(documented_receipt, field):
    """A partial copy must not silently inherit an omitted identity from the document."""
    repository, receipt, _ = documented_receipt
    partial = receipt.copy()
    del partial[field]
    with pytest.raises(ValueError):
        receipt_document(repository=repository, receipt=partial)


def test_receipt_document_rejects_null_evidence(documented_receipt):
    """Null is possible at intake, but cannot replace evidence present in the pinned blob."""
    repository, receipt, _ = documented_receipt
    changed = {**receipt, "source_evidence_sha256": None}
    with pytest.raises(ValueError):
        receipt_document(repository=repository, receipt=changed)


def test_receipt_document_rejects_transposed_digests(documented_receipt):
    """Both original hashes are present, but each must describe its own field."""
    repository, receipt, _ = documented_receipt
    evidence = receipt["source_evidence_sha256"]
    spec = receipt["spec_identity_sha256"]
    assert evidence != spec
    swapped = {**receipt, "source_evidence_sha256": spec, "spec_identity_sha256": evidence}
    with pytest.raises(ValueError):
        receipt_document(repository=repository, receipt=swapped)


def test_receipt_document_allows_changed_task_digest(documented_receipt):
    repository, receipt, blob = documented_receipt
    assert REWORDED_TASK_SHA256 != receipt["task_sha256"]
    changed = {**receipt, "task_sha256": REWORDED_TASK_SHA256}
    result = receipt_document(repository=repository, receipt=changed)
    assert isinstance(result, bytes)
    assert result == blob


def test_receipt_document_rejects_changed_source_despite_rewording(documented_receipt):
    repository, receipt, _ = documented_receipt
    # A reworded task still needs the exact opaque source reference (PREPARED-REQUEST.md:39).
    changed = {
        **receipt,
        "task_sha256": REWORDED_TASK_SHA256,
        "source_ref": receipt["source_ref"].swapcase(),
    }
    with pytest.raises(ValueError):
        receipt_document(repository=repository, receipt=changed)


def _prepare_cli(repository: Path, request: dict) -> subprocess.CompletedProcess[str]:
    (repository / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-P",
            "-m",
            "factory_runtime.cli",
            "prepare-queue-handoff",
            "--fixture",
            "request.json",
            "--repo",
            ".",
            "--repository-id",
            REPOSITORY_ID,
        ],
        cwd=repository,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(repository.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        },
        capture_output=True,
        text=True,
        check=False,
    )


def test_prepare_queue_handoff_cli_emits_document_identity(documented_request):
    repository, request, blob = documented_request
    result = _prepare_cli(repository, request)
    assert result.returncode == 0, result.stderr
    handoff = json.loads(result.stdout)
    assert handoff["disposition"] == "prepared"
    receipt = handoff["queue_receipt"]
    assert receipt["schema"] == "factory-prepared-queue-receipt/2"
    assert receipt["task_document_ref"] == request["task_document_ref"]
    _assert_document_identity(receipt, blob)
    assert receipt["handoff_sha256"] == handoff["handoff_sha256"] == _canonical_sha256(request)
    rendered_digest = sha256(handoff["task_markdown"].encode()).hexdigest()
    assert receipt["task_sha256"] == handoff["task_sha256"] == rendered_digest
    assert receipt_document(repository=repository, receipt=receipt) == blob


def test_prepare_queue_handoff_cli_holds_unknown_spec(documented_request):
    repository, request, _ = documented_request
    result = _prepare_cli(repository, {**request, "spec_identity": None})
    assert result.returncode == 0, result.stderr
    handoff = json.loads(result.stdout)
    assert handoff["disposition"] == "held"
    assert handoff["queue_receipt"] is None
    assert handoff["run_id"] is None


def test_prepare_queue_handoff_cli_refuses_conflicting_spec(documented_request):
    repository, request, _ = documented_request
    conflict = {**request["spec_identity"], "goal": "Reverse the labels."}
    result = _prepare_cli(repository, {**request, "spec_identity": conflict})
    assert result.returncode == 2, result.stderr or result.stdout
    # A diagnostic must not double as a successful handoff.
    if result.stdout.strip():
        diagnostic = json.loads(result.stdout)
        assert diagnostic.get("disposition") not in ("prepared", "held")
        assert diagnostic.get("queue_receipt") is None
