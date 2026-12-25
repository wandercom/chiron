"""Independent actual inert-child and validation observations; no providers."""

import hashlib
import json
import re
import stat
import subprocess
import sys

import pytest

from harness import lane_agent, run_record, validate_candidate


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(path.read_text())


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def owned_run(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "fixture.txt").write_text("actual fixture\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "Fixture",
        ],
        check=True,
    )
    root = run_record.create(tmp_path / "runs", "fixture", repo, b"Inert actual child")
    _, doc = run_record.load(root.parent, root.name)
    return root, repo, doc


def lane(root, command, **kwargs):
    return lane_agent.run_lane(
        command,
        slot="coder",
        log=root / "coder-lane.log",
        exits=root / "coder-exits.jsonl",
        run_root=root,
        **kwargs,
    )


def invocations(root):
    return sorted((root / "machine-invocations").iterdir())


def assert_common(record, root, doc, folder, phase):
    assert record["schema"] == "factory-machine-invocation/1"
    assert record["phase"] == phase
    assert record["invocation_id"] == folder.name
    assert re.fullmatch("[a-f0-9]{32}", folder.name)
    assert record["run_id"] == root.name
    assert record["run_instance"] == doc.get("dash_reporting_instance")
    assert record["metadata_sha256"] == sha((root / "harness.json").read_bytes())
    assert record["task_digest"] == doc["task_digest"]
    assert record["slot"] == "coder"
    assert record["generation"] is None
    assert record["artifact_commit"] is None
    assert record["artifact_tree"] is None
    assert record["authority"] == "none"


@pytest.mark.parametrize("code", [0, 23])
def test_real_inert_child_preserves_existing_receipt_and_terminal_identity(owned_run, code):
    root, _, doc = owned_run
    command = [
        sys.executable,
        "-c",
        f"import time; time.sleep(.3); print('RAW-SENTINEL'); raise SystemExit({code})",
    ]
    assert lane(root, command) == code
    old = read(root / "coder-process.json")
    assert old["schema"] == "factory-worker-process/1"
    assert old["slot"] == "coder"
    assert old["worker"]["pid"] > 1 and old["worker"]["started"]
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == code
    (folder,) = invocations(root)
    begin, running, terminal = [
        read(folder / (phase + ".json")) for phase in ("begin", "running", "terminal")
    ]
    for phase, record in zip(
        ("begin", "running", "terminal"), (begin, running, terminal), strict=True
    ):
        assert_common(record, root, doc, folder, phase)
        assert stat.S_IMODE((folder / (phase + ".json")).stat().st_mode) == 0o600
        blob = (folder / (phase + ".json")).read_bytes()
        assert b"RAW-SENTINEL" not in blob and b"worker" not in blob.replace(
            b"worker_receipt_sha256", b""
        )
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    canonical = json.dumps(
        old, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()
    assert running["worker_receipt_sha256"] == sha(canonical)
    assert terminal["running_receipt_sha256"] == sha((folder / "running.json").read_bytes())
    assert terminal["state"] == "child-exited"
    assert terminal["child_returncode"] == code and terminal["wrapper_returncode"] == code
    assert terminal["launch_to_return_ns"] > 0
    assert terminal["stopped_by_signal"] is False
    for key in ("input_tokens", "output_tokens", "cost_microusd", "cpu_seconds", "person_hours"):
        assert terminal[key] is None


def test_restart_retains_prior_invocation_immutable(owned_run):
    root, _, _ = owned_run
    command = [sys.executable, "-c", "import time; time.sleep(.2)"]
    assert lane(root, command) == 0
    (old,) = invocations(root)
    original = {p.name: p.read_bytes() for p in old.iterdir()}
    assert lane(root, command) == 0
    assert len(invocations(root)) == 2
    assert {p.name: p.read_bytes() for p in old.iterdir()} == original
    assert len(rows(root / "coder-exits.jsonl")) == 2


def test_launch_failure_and_preflight_refusal_are_distinct(owned_run):
    root, _, doc = owned_run
    creds = root / "unsafe-env"
    creds.write_text("FIXTURE_SENTINEL=secret\n")
    creds.chmod(0o644)
    with pytest.raises(ValueError):
        lane(root, [sys.executable, "-c", "raise AssertionError('never')"], env_file=creds)
    assert not (root / "machine-invocations").exists()
    assert lane(root, [str(root / "missing-inert-command")]) == 127
    (folder,) = invocations(root)
    assert_common(read(folder / "begin.json"), root, doc, folder, "begin")
    terminal = read(folder / "terminal.json")
    assert_common(terminal, root, doc, folder, "terminal")
    assert terminal["state"] == "launch-failed"
    assert terminal["child_returncode"] is None
    assert terminal["wrapper_returncode"] == 127
    assert terminal["launch_to_return_ns"] is None
    assert terminal["running_receipt_sha256"] is None
    assert not (folder / "running.json").exists()


def test_unsafe_sidecar_path_does_not_change_existing_outcome(owned_run, tmp_path):
    root, _, _ = owned_run
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (root / "machine-invocations").symlink_to(foreign, target_is_directory=True)
    assert (
        lane(root, [sys.executable, "-c", "import time; time.sleep(.2); raise SystemExit(19)"])
        == 19
    )
    assert not list(foreign.iterdir())
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 19
    assert "machine-invocation-unavailable" in (root / "coder-lane.log").read_text()


def test_changed_retained_metadata_does_not_qualify_terminal(owned_run):
    root, _, _ = owned_run
    data = root / "harness.json"
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; import time; time.sleep(.15); "
        f"p=Path({str(data)!r}); p.write_bytes(p.read_bytes()+b'\\n'); time.sleep(.15)",
    ]
    assert lane(root, command) == 0
    (folder,) = invocations(root)
    assert (folder / "begin.json").exists()
    assert not (folder / "terminal.json").exists()
    assert rows(root / "coder-exits.jsonl")[-1]["rc"] == 0
    assert "machine-invocation-unavailable" in (root / "coder-lane.log").read_text()


@pytest.mark.parametrize("code", [0, 23])
def test_candidate_validation_binds_exact_artifact_not_latest_lane_or_acceptance(owned_run, code):
    root, repo, doc = owned_run
    commit = doc["resolved_commit"]
    tree = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", commit + "^{tree}"], text=True
    ).strip()
    rc, folder = validate_candidate.validate(
        root.parent, root.name, repo, commit, [sys.executable, "-c", f"raise SystemExit({code})"]
    )
    assert rc == code
    result = read(folder / "result.json")
    assert result["acceptance"] == "not-evaluated"
    obs = result["machine_observation"]
    assert obs["schema"] == "factory-validation-invocation/1"
    assert obs["invocation_id"] == folder.name
    assert obs["run_id"] == root.name
    assert obs["run_instance"] == doc.get("dash_reporting_instance")
    assert obs["metadata_sha256"] == sha((root / "harness.json").read_bytes())
    assert obs["task_digest"] == doc["task_digest"]
    assert obs["artifact_commit"] == commit and obs["artifact_tree"] == tree
    assert obs["generation"] is None and obs["linked_machine_invocation_id"] is None
    assert obs["started_at"] == result["started_at"] and obs["finished_at"] == result["finished_at"]
    assert obs["command_status"] == result["status"]
    assert obs["exit_code"] == code and obs["elapsed_ns"] >= 0
    assert obs["acceptance"] == "not-evaluated" and obs["authority"] == "none"
    for key in ("input_tokens", "output_tokens", "cost_microusd", "cpu_seconds", "person_hours"):
        assert obs[key] is None


def test_crash_at_child_launch_leaves_open_begin_not_terminal(owned_run, monkeypatch):
    root, _, _ = owned_run
    wanted = [sys.executable, "-c", "raise AssertionError('must not run')"]
    real_popen = subprocess.Popen

    class SimulatedWrapperCrash(BaseException):
        pass

    def crash_only_fixture(argv, *args, **kwargs):
        if list(argv) == wanted:
            raise SimulatedWrapperCrash
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", crash_only_fixture)
    with pytest.raises(SimulatedWrapperCrash):
        lane(root, wanted)
    (folder,) = invocations(root)
    assert (folder / "begin.json").is_file()
    assert not (folder / "running.json").exists()
    assert not (folder / "terminal.json").exists()
