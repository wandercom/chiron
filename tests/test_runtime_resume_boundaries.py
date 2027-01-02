"""S-chiron-237-1 regression cases using real ledgers and the offline Tessera fixture."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from factory_core.manifest import digest_obj
from factory_runtime.resources import ResourceLedger
from factory_runtime.resume import (
    ResumeReconciliationError,
    ResumeVerificationError,
    derive_resume_checkpoint,
)
from factory_runtime.state import RunState
from tests.conftest import ratification_receipts
from tests.fixture_environment import fixture_environment
from tests.test_runtime_resources import _append
from tests.test_runtime_resume import _authorized_run, _checkpoint, _verify
from tests.test_runtime_workflow import ROOT_KEY


def duplicate_predecessor(tmp_path: Path) -> None:
    run = _authorized_run(tmp_path)
    prior = digest_obj({"checkpoint": "prior"})
    other = digest_obj({"checkpoint": "other"})
    checkpoint = _checkpoint(tmp_path, *run, previous_checkpoint_digest=prior)
    _verify(*run, *checkpoint, accepted_previous_checkpoint_digests=(prior,))
    _verify(*run, *checkpoint, accepted_previous_checkpoint_digests=(other, prior))
    with pytest.raises(ResumeVerificationError):
        _verify(*run, *checkpoint, accepted_previous_checkpoint_digests=(prior, prior))


def genesis_with_predecessor(tmp_path: Path) -> None:
    run = _authorized_run(tmp_path)
    checkpoint = _checkpoint(tmp_path, *run)
    _verify(*run, *checkpoint)
    prior = digest_obj({"checkpoint": "prior"})
    with pytest.raises(ResumeVerificationError):
        _verify(*run, *checkpoint, accepted_previous_checkpoint_digests=(prior,))


def retention_boundary(tmp_path: Path) -> None:
    workflow, tessera, genesis, config = _authorized_run(tmp_path)
    issued_at = 151

    def derive(deadline: int):
        return derive_resume_checkpoint(
            workflow.root,
            "run-1",
            checkpoint_id="checkpoint-1",
            previous_checkpoint_digest="",
            genesis_path=genesis,
            trusted_root_public_key=ROOT_KEY,
            tessera=tessera,  # type: ignore[arg-type]
            configuration_sources={"runner": config},
            retention={
                "policy_id": "factory-retention-1",
                "mode": "retain-until",
                "retain_until": deadline,
                "metadata_classes": [
                    "authority-envelopes",
                    "lifecycle-ledger",
                    "resource-ledger",
                ],
                "erasure_authority": "human:founder",
            },
            clock=lambda: issued_at,
        )

    document = derive(issued_at + 1)
    assert document["issued_at"] == issued_at
    assert document["retention"]["mode"] == "retain-until"
    assert document["retention"]["retain_until"] == issued_at + 1
    with pytest.raises(ResumeVerificationError):
        derive(issued_at)
    with pytest.raises(ResumeVerificationError):
        derive(issued_at - 1)


def unsealed_resource_extension(tmp_path: Path) -> None:
    run = _authorized_run(tmp_path)
    run_dir = run[0].root / "run-1"
    ledger = ResourceLedger(run_dir, "run-1", clock=lambda: 152)
    checkpoint = _checkpoint(tmp_path, *run)
    path = run_dir / "resources.jsonl"
    original_length = len(path.read_bytes().splitlines())
    _append(ledger, "extra-source", status="planned", identifier=str(run_dir / "extra"))
    entries = path.read_bytes().splitlines()
    assert len(entries) == original_length + 1

    result = _verify(*run, *checkpoint)
    assert result.current_resource_ledger_head == json.loads(entries[-1])["entry_hash"]
    assert result.current_resource_ledger_length == len(entries)


def run_extension_preserves_anchor(tmp_path: Path) -> None:
    run = _authorized_run(tmp_path)
    workflow = run[0]
    ledger = workflow.root / "run-1" / "ledger.jsonl"
    checkpoint = _checkpoint(tmp_path, *run)
    anchor = json.loads(ledger.read_bytes().splitlines()[-1])["entry_hash"]
    workflow.store.transition(
        "run-1",
        RunState.PRODUCT_SPECIFICATION_RATIFIED,
        actor="validator",
        artifact_digests={
            "product-specification": "sha256:" + "e" * 64,
            **ratification_receipts("product-specification"),
        },
    )
    latest = json.loads(ledger.read_bytes().splitlines()[-1])["entry_hash"]
    assert latest != anchor

    result = _verify(*run, *checkpoint)
    assert result.current_run_ledger_head == latest
    assert result.anchored_run_ledger_head == anchor


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def exact_checkpoint_bytes(tmp_path: Path) -> None:
    run = _authorized_run(tmp_path)
    path, pinned = _checkpoint(tmp_path, *run)
    # Whitespace changes the source hash while preserving the pinned JSON value.
    source = path.read_bytes() + b" \r\n"
    path.write_bytes(source)
    result = _verify(*run, path, pinned)
    assert result.checkpoint_source_digest == _digest(source)


def retained_configuration_drift(tmp_path: Path) -> None:
    run = _authorized_run(tmp_path)
    workflow, _, _, config = run
    original = b'{"runner":"first"}\n'
    replacement = b'{"runner":"second"}\n'
    config.write_bytes(original)
    checkpoint = _checkpoint(tmp_path, *run)
    config.write_bytes(replacement)

    with pytest.raises(ResumeReconciliationError) as caught:
        _verify(*run, *checkpoint)

    expected = {"checkpoint": _digest(original), "observed": _digest(replacement)}
    assert caught.value.deltas["runner"] == expected
    directory = workflow.root / "run-1" / "evidence" / "resume-reconciliation"
    retained = caught.value.retained_path
    assert retained.resolve().is_relative_to(directory.resolve())
    evidence = json.loads(retained.read_bytes())
    assert evidence["deltas"]["runner"] == expected


CASES = {
    case.__name__: case
    for case in (
        duplicate_predecessor,
        genesis_with_predecessor,
        retention_boundary,
        unsealed_resource_extension,
        run_extension_preserves_anchor,
        exact_checkpoint_bytes,
        retained_configuration_drift,
    )
}


@pytest.mark.parametrize("case", CASES)
def test_resume_boundary(case: str, tmp_path: Path) -> None:
    # The shared authorization fixture invokes Git with inherited settings.
    # Isolate it before setup so every descendant gets a disposable home.
    root = Path(__file__).resolve().parents[1]
    fixture = fixture_environment(tmp_path, include_runner=False)
    completed = subprocess.run(
        [sys.executable, "-B", "-m", "tests.test_runtime_resume_boundaries", case, str(tmp_path)],
        cwd=root,
        env={
            "PATH": fixture["PATH"],
            "HOME": fixture["HOME"],
            "GIT_CONFIG_GLOBAL": fixture["GIT_CONFIG_GLOBAL"],
            "GIT_CONFIG_NOSYSTEM": fixture["GIT_CONFIG_NOSYSTEM"],
            "PYTHONPATH": str(root),
            "PYTHONSAFEPATH": "1",
        },
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert completed.stdout.splitlines()[-1] == case


if __name__ == "__main__":
    name, directory = sys.argv[1:]
    CASES[name](Path(directory))
    print(name)
