"""Author checks for the revisioned handoff and non-starting run admission."""

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def fixture(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        "PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull, "PYTHONPATH": str(ROOT),
        "LANG": "C", "FACTORY_REQUIRE_DASH": "0",
    }

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], env=env, text=True,
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    (repo / "value.txt").write_text("a\n")
    git("add", "value.txt")
    git("commit", "-qm", "fixture")
    seed = tmp_path / "request.json"
    runs = tmp_path / "runs"
    document = {
        "schema": "factory-prepared-request/2",
        "request": {
            "id": "ticket-01", "revision": 2, "source_ref": "fixture-source",
            "source_state": "verified", "evidence_sha256": "a" * 64,
        },
        "target": {
            "repository_id": "fixture-repo", "commit": git("rev-parse", "HEAD"),
            "tree": git("rev-parse", "HEAD^{tree}"),
        },
        "plan": {"capability": "Report a fixture.", "architecture": "Exact base.",
                 "testing": "Check only fixture bytes."},
    }

    def command(module, *args):
        return subprocess.run(
            [sys.executable, "-m", module, *args], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=20, check=False,
        )

    def prepare(value, *, repo_id="fixture-repo"):
        seed.write_text(json.dumps(value))
        return command(
            "factory_runtime.cli", "prepare-queue-handoff", "--fixture", str(seed),
            "--repo", str(repo), "--repository-id", repo_id,
        )

    def create(value, run, *, repo_id="fixture-repo"):
        seed.write_text(json.dumps(value))
        return command(
            "harness.run_record", "create", "--runs", str(runs), "--run", run,
            "--repo", str(repo), "--repository-id", repo_id,
            "--prepared-request", str(seed),
        )

    return document, prepare, create, git, repo, runs


def test_revisioned_receipt_roundtrip_without_start(fixture):
    document, prepare, create, _, _, runs = fixture
    result = prepare(document)
    assert result.returncode == 0, result.stderr
    assert result.stdout == prepare(document).stdout
    handoff = json.loads(result.stdout)
    receipt = handoff["queue_receipt"]
    assert receipt["task_id"] == document["request"]["id"]
    assert receipt["revision"] == document["request"]["revision"]
    assert receipt["dispatch"] is False and receipt["authority"] == "none"
    assert receipt["acceptance"] == "not-evaluated"
    assert not runs.exists()
    assert "Request revision: 2\n" in handoff["task_markdown"]
    outcome = create(document, receipt["run_id"])
    assert outcome.returncode == 0, outcome.stderr
    root = runs / receipt["run_id"]
    data = (root / "harness.json").read_bytes()
    record = json.loads(data)
    assert record["prepared_work"] == receipt
    assert record["resolved_commit"] == document["target"]["commit"]
    assert record["resolved_tree"] == document["target"]["tree"]
    task = (root / "TASK.md").read_bytes()
    assert task == handoff["task_markdown"].encode()
    assert hashlib.sha256(task).hexdigest() == receipt["task_sha256"]
    assert create(document, receipt["run_id"]).returncode != 0
    assert (root / "harness.json").read_bytes() == data
    assert not (root / "validation").exists()

    revised = copy.deepcopy(document)
    revised["request"]["revision"] = 3
    next_receipt = json.loads(prepare(revised).stdout)["queue_receipt"]
    assert next_receipt["task_id"] == receipt["task_id"]
    assert next_receipt["revision"] == 3
    assert next_receipt["run_id"] != receipt["run_id"]
    assert next_receipt["task_sha256"] != receipt["task_sha256"]


def test_unknown_source_does_not_emit_queue_receipt_or_create_run(fixture):
    document, prepare, create, _, _, runs = fixture
    document["request"]["source_state"] = "unknown"
    result = prepare(document)
    assert result.returncode == 0
    handoff = json.loads(result.stdout)
    assert handoff["disposition"] == "held" and handoff["queue_receipt"] is None
    assert handoff["run_id"] is None
    assert create(document, "fixture-run").returncode != 0
    assert not runs.exists()


@pytest.mark.parametrize("revision", [True, 0, -1, 2.5, "1", 2**53])
def test_invalid_revisions_refused(fixture, revision):
    document, prepare, create, _, _, runs = fixture
    document["request"]["revision"] = revision
    assert prepare(document).returncode == 2
    assert create(document, "fixture-run").returncode != 0
    assert not runs.exists()


@pytest.mark.parametrize("field", ["commit", "tree", "repository_id"])
def test_bad_target_refused_before_run_state(fixture, field):
    document, prepare, create, _, _, runs = fixture
    document["target"][field] = "f" * 40 if field != "repository_id" else "other-repo"
    prep = prepare(document)
    assert prep.returncode == 2 and not prep.stdout
    outcome = create(document, "fixture-run")
    assert outcome.returncode != 0 and not outcome.stdout
    assert not runs.exists()


def test_run_admission_requires_exact_prepared_run_and_checkout(fixture):
    document, prepare, create, git, repo, runs = fixture
    result = prepare(document)
    assert result.returncode == 0, result.stderr
    run = json.loads(result.stdout)["run_id"]
    assert create(document, "other-run").returncode != 0
    assert not runs.exists()
    (repo / "value.txt").write_text("b\n")
    git("add", "value.txt")
    git("commit", "-qm", "other revision")
    assert prepare(document).returncode == 0  # exact original object still exists
    outcome = create(document, run)
    assert outcome.returncode != 0
    assert "checked-out target" in outcome.stderr
    assert not runs.exists()


def documented_request(fixture):
    document, _, _, git, repo, _ = fixture
    original_commit = document["target"]["commit"]
    descriptive = {"goal": "A fabricated goal.", "contract": "Exact fixture bytes.",
                   "risk": "No real effects."}
    source = {**copy.deepcopy(document), "schema": "factory-prepared-task-document/1",
              "spec_identity": descriptive}
    raw = json.dumps(source, sort_keys=True).encode()
    (repo / "requests").mkdir()
    (repo / "requests" / "task.json").write_bytes(raw)
    (repo / "requests" / "link.json").symlink_to("task.json")
    git("add", "requests")
    git("commit", "-qm", "synthetic task document")
    reference = {"repository_id": "fixture-repo", "commit": git("rev-parse", "HEAD"),
                 "path": "requests/task.json", "sha256": hashlib.sha256(raw).hexdigest()}
    git("checkout", "--detach", original_commit)
    return {**document, "schema": "factory-prepared-request/3",
            "task_document_ref": reference, "spec_identity": descriptive}


def test_document_and_descriptive_identity_roundtrip(fixture):
    _, prepare, create, git, _, runs = fixture
    document = documented_request(fixture)
    output = prepare(document)
    assert output.returncode == 0, output.stderr
    assert output.stdout == prepare(document).stdout
    handoff = json.loads(output.stdout)
    receipt = handoff["queue_receipt"]
    assert receipt["schema"] == "factory-prepared-queue-receipt/2"
    assert receipt["task_document_ref"] == document["task_document_ref"]
    assert receipt["source_ref"] == document["request"]["source_ref"]
    assert receipt["source_evidence_sha256"] == document["request"]["evidence_sha256"]
    spec = json.dumps(document["spec_identity"], sort_keys=True, separators=(",", ":")).encode()
    assert receipt["spec_identity_sha256"] == hashlib.sha256(spec).hexdigest()
    ref = receipt["task_document_ref"]
    raw = subprocess.check_output(
        ["git", "-C", str(fixture[4]), "cat-file", "blob", ref["commit"] + ":" + ref["path"]],
    )
    assert hashlib.sha256(raw).hexdigest() == ref["sha256"]
    assert json.loads(raw)["spec_identity"] == document["spec_identity"]
    assert git("rev-parse", "HEAD") == document["target"]["commit"]
    assert receipt["dispatch"] is False and receipt["authority"] == "none"
    assert receipt["acceptance"] == "not-evaluated"
    assert "approved_spec" not in receipt and "approved_spec" not in handoff
    assert not runs.exists()
    run = receipt["run_id"]
    outcome = create(document, run)
    assert outcome.returncode == 0, outcome.stderr
    assert json.loads((runs / run / "harness.json").read_text())["prepared_work"] == receipt


@pytest.mark.parametrize("field,reason", [
    ("task_document_ref", "task-document-missing"),
    ("spec_identity", "spec-identity-missing"),
])
def test_missing_document_or_spec_holds_without_run(fixture, field, reason):
    _, prepare, create, _, _, runs = fixture
    document = documented_request(fixture)
    document[field] = None
    result = prepare(document)
    assert result.returncode == 0, result.stderr
    handoff = json.loads(result.stdout)
    assert handoff["reason"] == reason and handoff["queue_receipt"] is None
    assert handoff["run_id"] is None and handoff["task_markdown"] is None
    assert create(document, "fixture-run").returncode != 0
    assert not runs.exists()


@pytest.mark.parametrize("change", ["digest", "spec", "source", "path", "link", "approval"])
def test_mismatched_or_unrecognized_document_metadata_refuses(fixture, change):
    _, prepare, create, _, _, runs = fixture
    document = documented_request(fixture)
    if change == "digest":
        document["task_document_ref"]["sha256"] = "e" * 64
    elif change == "spec":
        document["spec_identity"]["risk"] = "A changed descriptive risk."
    elif change == "source":
        document["request"]["source_ref"] = "changed"
    elif change == "path":
        document["task_document_ref"]["path"] = "requests/../task.json"
    elif change == "link":
        document["task_document_ref"]["path"] = "requests/link.json"
    else:
        document["approved_spec"] = {"ref": "invented"}
    result = prepare(document)
    assert result.returncode == 2 and not result.stdout
    assert create(document, "fixture-run").returncode != 0
    assert not runs.exists()
