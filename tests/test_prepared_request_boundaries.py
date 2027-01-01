"""S-chiron-408-1 pins plan limits, strict fixtures, Git identity and task bytes."""

import hashlib
import json
import os
import subprocess

import pytest

from factory_runtime.prepared_request import prepare_queue_handoff, prepare_request, read_fixture


@pytest.fixture
def document():
    return {
        "schema": "factory-prepared-request/1",
        "request": {
            "id": "sample-01",
            "source_ref": "sample-input",
            "source_state": "verified",
            "evidence_sha256": "a" * 64,
        },
        "target": {"repository_id": "sample-repo", "commit": "1" * 40, "tree": "2" * 40},
        "plan": {
            "capability": "Count café entries.",
            "architecture": "Use a local counter.",
            "testing": "Check the total.",
        },
    }


@pytest.mark.parametrize("field", ["capability", "architecture", "testing"])
def test_plan_accepts_8192_characters_and_refuses_8193(document, field):
    text = "é" * 8192
    document["plan"][field] = text
    result = prepare_request(document)
    assert result["disposition"] == "prepared"
    assert text in result["task_markdown"]

    document["plan"][field] = text + "x"
    with pytest.raises(ValueError):
        prepare_request(document)


def test_plan_refuses_unit_separator(document):
    document["plan"]["testing"] = "Check\x1ftotals."
    with pytest.raises(ValueError):
        prepare_request(document)


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_fixture_refuses_nonfinite_numbers(tmp_path, document, token):
    path = tmp_path / "request.json"
    document["schema"] = "factory-prepared-request/2"
    document["request"]["revision"] = 1
    path.write_text(json.dumps(document), encoding="utf-8")
    assert read_fixture(path) == document

    document["request"]["revision"] = float(token)
    path.write_text(json.dumps(document, allow_nan=True), encoding="utf-8")
    with pytest.raises(ValueError):
        read_fixture(path)


def test_task_bytes_include_final_newline_and_match_digest(document):
    expected = (
        "# Prepared request sample-01\n\n"
        "Source reference: sample-input\n"
        f"Source evidence SHA-256: {'a' * 64}\n"
        "Target repository: sample-repo\n"
        f"Target commit: {'1' * 40}\n"
        f"Target tree: {'2' * 40}\n\n"
        "## Capability\n\nCount café entries.\n\n"
        "## Architecture guidance\n\nUse a local counter.\n\n"
        "## Testing and monitoring\n\nCheck the total.\n"
    ).encode()
    result = prepare_request(document)
    assert result["task_markdown"].encode("utf-8") == expected
    assert result["task_sha256"] == hashlib.sha256(expected).hexdigest()


@pytest.fixture
def repository(tmp_path, document):
    repo = tmp_path.resolve() / "repo"
    repo.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }

    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, env=env, text=True, timeout=10
        ).strip()

    git("init", "-q")
    git("config", "user.name", "fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("commit", "--allow-empty", "-qm", "base")
    document["schema"] = "factory-prepared-request/2"
    document["request"]["revision"] = 1
    document["target"].update(commit=git("rev-parse", "HEAD"), tree=git("rev-parse", "HEAD^{tree}"))
    return repo, git


def test_queue_refuses_selected_git_subdirectory(repository, document):
    repo, _ = repository
    child = repo / "nested"
    child.mkdir()
    result = prepare_queue_handoff(document, repository=repo, repository_id="sample-repo")
    assert result["queue_receipt"]["task_id"] == "sample-01"
    with pytest.raises(ValueError):
        prepare_queue_handoff(document, repository=child, repository_id="sample-repo")


def test_queue_refuses_other_document_repository(repository, document):
    repo, git = repository
    document["schema"] = "factory-prepared-request/3"
    document["spec_identity"] = {
        "goal": "Count entries.",
        "contract": "Return the total.",
        "risk": "Duplicate entries.",
    }
    source = {**document, "schema": "factory-prepared-task-document/1"}
    raw = json.dumps(source).encode("utf-8")
    (repo / "task.json").write_bytes(raw)
    git("add", "task.json")
    git("commit", "-qm", "task document")
    reference = {
        "repository_id": "sample-repo",
        "path": "task.json",
        "commit": git("rev-parse", "HEAD"),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    document["task_document_ref"] = reference
    result = prepare_queue_handoff(document, repository=repo, repository_id="sample-repo")
    assert result["queue_receipt"]["task_document_ref"] == reference

    reference["repository_id"] = "other-repo"
    with pytest.raises(ValueError):
        prepare_queue_handoff(document, repository=repo, repository_id="sample-repo")
