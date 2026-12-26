"""Synthetic retained run and actual prepared author HEAD: no native provider or socket."""
import json
import subprocess
from pathlib import Path

import pytest

from harness import native_trust_handoff, role_inputs, run_record


@pytest.fixture
def prepared(tmp_path):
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
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = native_trust_handoff.handoff(runs, "task", "tester", "cursor-agent", "denied")
    assert result["status"] == "blocked"
    assert result["blockers"] == ["adapter-auto-trust-incompatible", "role-transport-denied"]
    assert result["preparedHead"] == receipt["initial_commit"]
    assert result["repository"] == str(author)
    assert result["transport"] == {"reported": "denied", "verified": False}
    assert result["nativeControl"] is None
    assert not result["launchAuthorized"] and not result["nativeDecisionAuthorized"]
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_native_adapter_still_needs_original_owner_control(prepared):
    runs, _, _, _ = prepared
    expected = native_trust_handoff.handoff(runs, "task", "tester", "codex", "available")
    assert expected["status"] == "owner-mediated-launch-required"
    assert expected["blockers"] == []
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
    with pytest.raises(OSError):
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
