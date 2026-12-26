"""Synthetic retained run and actual prepared author HEAD: no native provider or socket."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from harness import native_trust_handoff, role_inputs, run_record


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.delenv("FACTORY_AGENT_BIN", raising=False)
    repo = tmp_path / "source"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "spec.txt").write_text("public behavior")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "-qm", "source"], check=True)
    runs = tmp_path / "runs"
    root = run_record.create(runs, "task", repo, b"Independent report-only observation")
    author = tmp_path / "tester"
    receipt = role_inputs.prepare(runs, "task", "tester", author, ["spec.txt"], [])
    return runs, root, author, receipt


def test_denied_socket_and_auto_trust_report_separately_without_action(prepared):
    runs, root, author, receipt = prepared
    marker = author / role_inputs.NO_INDEX_MARKER
    marker.unlink()
    before = {p: p.read_bytes() for tree in (root, author) for p in tree.rglob("*") if p.is_file()}
    result = native_trust_handoff.handoff(runs, "task", "tester", "cursor-agent", "denied")
    assert result["status"] == "blocked"
    assert result["blockers"] == ["adapter-auto-trust-incompatible", "role-transport-denied"]
    assert result["preparedHead"] == receipt["initial_commit"]
    assert result["repository"] == str(author)
    assert result["transport"] == {"reported": "denied", "verified": False}
    assert result["nativeControl"] is None
    assert not result["launchAuthorized"] and not result["nativeDecisionAuthorized"]
    after = {p: p.read_bytes() for tree in (root, author) for p in tree.rglob("*") if p.is_file()}
    assert after == before and not marker.exists()


def test_native_adapters_do_not_auto_trust(prepared):
    runs, _, _, _ = prepared
    expected = native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")
    assert expected["status"] == "blocked"
    assert expected["blockers"] == ["adapter-auto-trust-incompatible"]
    interactive = native_trust_handoff.handoff(
        runs, "task", "tester", "codex-interactive", "available"
    )
    assert interactive["blockers"] == expected["blockers"]
    assert not expected["launchAuthorized"] and not expected["nativeDecisionAuthorized"]
    assert expected["receiptDigest"] == native_trust_handoff.handoff(
        runs, "task", "tester", "codex", "available"
    )["receiptDigest"]
    unknown = native_trust_handoff.handoff(runs, "task", "tester", "agy", "unknown")
    assert unknown["status"] == "blocked"
    assert unknown["blockers"] == ["adapter-report-only-support-unknown",
                                   "role-transport-unverified"]


def test_changed_head_and_unprepared_role_fail_closed(prepared):
    runs, _, author, _ = prepared
    with pytest.raises((OSError, ValueError)):
        native_trust_handoff.handoff(runs, "task", "coder", "codex", "unknown")
    subprocess.run(["git", "-C", str(author), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm",
                    "changed"], check=True)
    with pytest.raises(ValueError, match="role-input-head-changed"):
        native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")


def test_real_public_cli_report_only_exit(prepared):
    runs, _, _, _ = prepared
    # Execute the public CLI as a genuine child process so the retained handoff is usable.
    import sys
    app = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-m", "factory_runtime.cli", "native-trust-handoff",
                             "task", "--runs", str(runs), "--role", "tester", "--agent",
                             "cursor-agent", "--transport-observation", "denied"],
                            cwd=app, capture_output=True, text=True, check=False)
    assert result.returncode == 77
    output = json.loads(result.stdout)
    assert output["status"] == "blocked" and output["launchAuthorized"] is False

def test_invalid_retained_source_and_checkout_refused(prepared):
    runs, root, author, receipt = prepared
    record_path = root / "harness.json"
    role_path = root / "inputs/tester.json"
    original = record_path.read_text()
    record = json.loads(original)
    record["resolved_commit"] = None
    record_path.write_text(json.dumps(record))
    role_path.write_text(json.dumps({**receipt, "source_commit": None}))
    with pytest.raises(ValueError, match="invalid-role-input"):
        native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")
    record_path.write_text(original)
    subdir = author / "subdir"
    subdir.mkdir()
    role_path.write_text(json.dumps({**receipt, "repository": str(subdir)}))
    with pytest.raises(ValueError, match="invalid-role-input"):
        native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")


def test_missing_commit_object_refused(prepared):
    runs, root, author, receipt = prepared
    dangling = "a" * 40
    (author / ".git/HEAD").write_text(dangling + "\n")
    (root / "inputs/tester.json").write_text(json.dumps({**receipt, "initial_commit": dangling}))
    with pytest.raises(native_trust_handoff.HostGitError):
        native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")


def test_nonregular_task_and_duplicate_cli_selectors_refused(prepared):
    import sys
    runs, root, _, _ = prepared
    app = Path(__file__).resolve().parents[1]
    prefix = [sys.executable, "-m", "factory_runtime.cli", "native-trust-handoff"]
    selectors = ["--runs", str(runs), "--role", "tester", "--agent", "codex",
                 "--transport-observation", "denied"]
    for extra in (["--transport-observation", "available"], ["--agent", "agy"],
                  ["--role", "coder"], ["--runs", str(runs)]):
        result = subprocess.run(prefix + ["task"] + selectors + extra, cwd=app,
                                capture_output=True, check=False, timeout=5)
        assert result.returncode == 2 and not result.stdout
    result = subprocess.run(prefix + selectors + ["--", "--help"], cwd=app,
                            capture_output=True, check=False, timeout=5)
    assert result.returncode == 2 and not result.stdout
    (root / "TASK.md").unlink()
    os.mkfifo(root / "TASK.md")
    result = subprocess.run(prefix + ["task"] + selectors, cwd=app,
                            capture_output=True, check=False, timeout=5)
    assert result.returncode == 2 and not result.stdout


def test_raw_head_and_local_metadata_required(prepared):
    runs, _, author, receipt = prepared
    subprocess.run(["git", "-C", str(author), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "tag", "-am", "synthetic", "synthetic"],
                   check=True)
    tag = subprocess.check_output(["git", "-C", str(author), "rev-parse", "synthetic"])
    (author / ".git/HEAD").write_bytes(tag)
    with pytest.raises(ValueError, match="role-input-head-changed"):
        native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")
    (author / ".git/HEAD").write_text(receipt["initial_commit"] + "\n")
    outside = author.parent / "external-metadata"
    (author / ".git").rename(outside)
    (author / ".git").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="invalid-role-input"):
        native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")


def test_strict_retained_records_and_no_ambient_import_path(prepared, monkeypatch):
    import sys

    from factory_runtime import cli
    runs, root, _, _ = prepared
    args = ["native-trust-handoff", "task", "--runs", str(runs), "--role", "tester",
            "--agent", "codex", "--transport-observation", "denied"]
    app = Path(__file__).resolve().parents[1]
    def child():
        return subprocess.run([sys.executable, "-m", "factory_runtime.cli", *args],
                              cwd=app, capture_output=True, timeout=5, check=False)
    for path in (root / "harness.json", root / "inputs/tester.json"):
        original = path.read_text()
        path.write_text('{"duplicate": 1, "duplicate": 2, ' + original.lstrip()[1:])
        result = child()
        assert result.returncode == 2 and not result.stdout and b"Traceback" not in result.stderr
        path.write_text('{"deep":' + "[" * 2000 + "0" + "]" * 2000 + "}")
        result = child()
        assert result.returncode == 2 and not result.stdout and b"Traceback" not in result.stderr
        path.write_text(original)
    monkeypatch.setenv("PYTHONPATH", "/unrelated-synthetic-import-root")
    def observe(command, *, check, env):
        assert "/unrelated-synthetic-import-root" not in env["PYTHONPATH"]
        assert env["PYTHONPATH"].split(os.pathsep) == [
            str(app / "harness/trusted_startup"), str(app / "harness"), str(app)
        ]
        return subprocess.CompletedProcess(command, 77)
    monkeypatch.setattr(subprocess, "run", observe)
    assert cli.main(args) == 77
