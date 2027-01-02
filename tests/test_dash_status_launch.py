"""Dash status on the real Factory launch paths.

Oracle: Dash status contract launch-path rules. Launch fixtures follow
``tests/test_coordinator_startup.py`` and ``tests/test_lane_controls.py``.
The tests compare launch inputs to ``instruction(run, seat)`` and do not
assert instruction wording.
Authority: normative.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness import dash_status, run_record
from tests.dash_status_support import SEATS, synthetic_home
from tests.test_harness_scripts import HARNESS, factory_ignition_env, run

_REAL_RUN = subprocess.run


def _git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "initial",
        ],
        check=True,
    )


@pytest.fixture
def started_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    repository = tmp_path / "source"
    _git_repo(repository)
    runs = tmp_path / "runs"
    root = run_record.create(runs, "dash-run", repository, b"Keep this exact task.\n")
    binary = tmp_path / "bin"
    binary.mkdir()
    stub = (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "print(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ), 'cwd': os.getcwd()}))\n"
    )
    for name in ("codex", "agy", "tmux"):
        path = binary / name
        path.write_text(stub)
        path.chmod(0o755)
    home = synthetic_home(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", str(binary) + ":/usr/bin:/bin")
    monkeypatch.delenv("FACTORY_CONFIG", raising=False)
    for role in ("VALIDATOR", "ORCHESTRATOR", "CODER", "TESTER"):
        monkeypatch.setenv(f"FACTORY_{role}_AGENT", "agy" if role == "ORCHESTRATOR" else "codex")
        monkeypatch.setenv(f"FACTORY_{role}_MODEL", "")
        monkeypatch.setenv(f"FACTORY_{role}_EFFORT", "")
    monkeypatch.setenv("FACTORY_SEAT_BILLING", "plan")

    def capture() -> list[list[str]]:
        calls: list[list[str]] = []

        def tmux_only(argv, **kwargs):
            if argv == ["ps", "-A", "-o", "pid=,ppid=,lstart=,stat=,time="]:
                return subprocess.CompletedProcess(argv, 0, "", "")
            assert argv[0] == str(binary / "tmux")
            calls.append(argv)
            if "has-session" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "can't find session: dash-run")
            return subprocess.CompletedProcess(argv, 0)

        with monkeypatch.context() as isolated:
            isolated.setattr(subprocess, "run", tmux_only)
            run_record.start(runs, "dash-run")
        return calls

    return root, repository, binary, capture, home


def _run_id(root: Path) -> str:
    return json.loads((root / "harness.json").read_text(encoding="utf-8"))["run_id"]


def _status_payload(stdout: str) -> dict:
    payload, _end = json.JSONDecoder().raw_decode(stdout.lstrip())
    assert isinstance(payload, dict)
    return payload


def _make_pre_change_run(root: Path) -> None:
    path = root / "harness.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record.pop("dash_instruction", None)
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")


def _assert_pre_change_launch_input(text: str, run: str) -> None:
    for seat in SEATS:
        assert dash_status.instruction(run, seat) not in text
        assert dash_status.task_id(run, seat) not in text


def _pre_change_launch_text(root: Path, calls: list[list[str]]) -> str:
    parts = [" ".join(str(word) for word in call) for call in calls]
    for role in ("validator", "orchestrator"):
        seat = root / role
        prompt = seat / "initial-prompt.txt"
        if prompt.exists():
            parts.append(prompt.read_text(encoding="utf-8"))
        brief = seat / "BRIEF.md"
        if brief.exists():
            parts.append(brief.read_text(encoding="utf-8"))
        if seat.exists():
            for launcher in sorted(seat.glob("launch-*.sh")):
                parts.append(launcher.read_text(encoding="utf-8"))
    return "\n".join(parts)


def _retained_launch_files(root: Path) -> dict[str, bytes]:
    retained: dict[str, bytes] = {}
    for role in ("validator", "orchestrator"):
        seat = root / role
        if not seat.exists():
            continue
        for path in sorted(seat.rglob("*")):
            if not path.is_file():
                continue
            name = path.name
            if name in {"initial-prompt.txt", "BRIEF.md"} or name.startswith("launch-"):
                retained[str(path.relative_to(root))] = path.read_bytes()
    return retained


def _coordinator_prompt(root: Path, role: str) -> str:
    prompt = root / role / "initial-prompt.txt"
    if prompt.exists():
        return prompt.read_text(encoding="utf-8")
    brief = root / "validator" / "BRIEF.md"
    if role == "validator" and brief.exists():
        return brief.read_text(encoding="utf-8")
    raise AssertionError(f"no retained launch input for {role}")


def _creation_json_texts(run: str, instance: str) -> tuple[str, str]:
    payload = dash_status.creation(run, "validator", instance=instance)
    return json.dumps(payload), json.dumps(payload, separators=(",", ":"))


def _assert_no_factory_dash_variable(text: str) -> None:
    assert "FACTORY_DASH_" not in text


def test_coordinator_launch_inputs_carry_only_that_seat_instruction(started_run) -> None:
    # Claim: each coordinator launch input contains instruction(run, role). The
    # Orchestrator input contains the Validator task ID and not the creation JSON.
    # Falsifier: a seat is launched without its instruction, or the Orchestrator
    # is given the Validator creation object.
    root, _, _, capture, _ = started_run
    calls = capture()
    run = _run_id(root)
    instance = json.loads((root / "harness.json").read_text())["dash_reporting_instance"]
    ids = {seat: dash_status.task_id(run, seat, instance=instance) for seat in SEATS}
    spaced, compact = _creation_json_texts(run, instance)
    blob = "\n".join(" ".join(call) for call in calls)
    _assert_no_factory_dash_variable(blob)
    for role in ("validator", "orchestrator"):
        text = _coordinator_prompt(root, role)
        expected = dash_status.instruction(run, role, instance=instance)
        assert expected in text
        _assert_no_factory_dash_variable(text)
        launchers = list((root / role).glob("launch-*.sh"))
        launcher_text = "".join(path.read_text(encoding="utf-8") for path in launchers)
        _assert_no_factory_dash_variable(launcher_text)
    validator_text = _coordinator_prompt(root, "validator")
    assert spaced in validator_text or compact in validator_text
    for other, other_id in ids.items():
        if other != "validator":
            assert other_id not in validator_text
    orchestrator_text = _coordinator_prompt(root, "orchestrator")
    assert ids["validator"] in orchestrator_text
    assert spaced not in orchestrator_text
    assert compact not in orchestrator_text
    for seat in ("orchestrator", "coder", "tester"):
        assert ids[seat] not in orchestrator_text


def test_kickoff_validator_brief_carries_only_its_instruction(
    started_run, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: a kickoff Validator's BRIEF.md contains instruction(run, validator)
    # and no other seat ID.
    # Falsifier: kickoff is launched without the common instruction, or the brief
    # names another seat's task.
    root, _, _, capture, _ = started_run
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    capture()
    run = _run_id(root)
    brief = (root / "validator" / "BRIEF.md").read_text(encoding="utf-8")
    instance = json.loads((root / "harness.json").read_text())["dash_reporting_instance"]
    assert dash_status.instruction(run, "validator", instance=instance) in brief
    _assert_no_factory_dash_variable(brief)
    for seat in SEATS:
        if seat != "validator":
            assert dash_status.task_id(run, seat) not in brief


def test_author_lane_launch_prompts_carry_only_that_seat_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: tmux_lane.sh launch composes a prompt containing instruction(run, role)
    # and no seat's task ID.
    # Falsifier: an author prompt names a Dash task, or authors never receive
    # their instruction.
    from harness.role_inputs import prepare

    synthetic_home(tmp_path, monkeypatch)
    operator = tmp_path / "operator"
    _git_repo(operator)
    root = tmp_path / "runs" / "r1"
    env, tmux_log = factory_ignition_env(tmp_path, root)
    tmux = Path(env["PATH"].split(os.pathsep)[0]) / "tmux"
    tmux.write_text(
        tmux.read_text().replace(
            "#!/usr/bin/env bash\n",
            "#!/usr/bin/env bash\n[ \"$1\" != -L ] || shift 2\n",
        )
    )
    ignited = run(
        [
            "bash",
            str(HARNESS / "factory.sh"),
            "r1",
            "Exercise Dash launch instructions.",
            "--runs",
            str(root.parent),
            "--repo",
            str(operator),
        ],
        operator,
        env,
    )
    assert ignited.returncode == 0, ignited.stdout + ignited.stderr
    strategy = root / "artifacts" / "testing-strategy.md"
    strategy.parent.mkdir(exist_ok=True)
    strategy.write_text("# Testing strategy\nExercise the real launch path.\n")
    prompt = tmp_path / "brief.txt"
    prompt.write_text("Do the lane work.\n", encoding="utf-8")
    run_id = _run_id(root)
    ids = {seat: dash_status.task_id(run_id, seat) for seat in SEATS}
    for role in ("coder", "tester"):
        lane = tmp_path / f"clone-{role}"
        prepare(root.parent, "r1", role, lane, [], [])
        launched = run(
            [
                "bash",
                str(HARNESS / "tmux_lane.sh"),
                "r1",
                role,
                "launch",
                "--repo",
                str(lane),
                "--prompt",
                str(prompt),
                "--runs",
                str(root.parent),
            ],
            operator,
            env,
        )
        assert launched.returncode == 0, launched.stdout + launched.stderr
        composed = (root / "tmux-lanes" / f"{role}-prompt.txt").read_text(encoding="utf-8")
        assert dash_status.instruction(run_id, role) in composed
        _assert_no_factory_dash_variable(composed)
        for other_id in ids.values():
            assert other_id not in composed
        if tmux_log.exists():
            _assert_no_factory_dash_variable(tmux_log.read_text(encoding="utf-8"))


def test_legacy_retained_prompts_are_not_rewritten_on_start(started_run) -> None:
    # Claim: a pre-change run still starts, launches coordinators without the Dash
    # instruction, and a later start leaves any retained launch file unchanged.
    # Falsifier: resume refuses the old run or injects the new instruction into
    # the launched prompt.
    root, _, _, capture, _ = started_run
    _make_pre_change_run(root)
    first_calls = capture()
    run = _run_id(root)
    _assert_pre_change_launch_input(_pre_change_launch_text(root, first_calls), run)
    retained = _retained_launch_files(root)
    second_calls = capture()
    _assert_pre_change_launch_input(_pre_change_launch_text(root, second_calls), run)
    for relative, original in retained.items():
        assert (root / relative).read_bytes() == original


@pytest.mark.parametrize("agent", ["agy", "codex"])
def test_a_run_from_before_reporting_identities_resumes_with_its_saved_prompt(
    started_run, monkeypatch: pytest.MonkeyPatch, agent: str
) -> None:
    # Claim: a run whose saved Validator prompt names the run, not its folder, still starts
    # again on those same bytes.
    # Falsifier: the instruction for such a run is reworded, so its resume is refused with
    # "retained initial coordinator prompt changed".
    root, _, _, capture, _ = started_run
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", agent)
    path = root / "harness.json"
    document = json.loads(path.read_text())
    del document["dash_reporting_instance"]
    path.write_text(json.dumps(document))
    capture()
    saved = root / "validator" / "initial-prompt.txt"
    original = saved.read_bytes()
    assert b"Use dash_status.py update --run RUN --seat validator --state STATE" in original
    capture()
    assert saved.read_bytes() == original


def test_legacy_kickoff_brief_is_not_rewritten_on_start(
    started_run, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: a pre-change kickoff run still starts, writes a brief without the
    # Dash instruction, and a later start leaves those bytes unchanged.
    # Falsifier: kickoff resume refuses the old run or rewrites the retained brief.
    root, _, _, capture, _ = started_run
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    _make_pre_change_run(root)
    capture()
    brief = root / "validator" / "BRIEF.md"
    _assert_pre_change_launch_input(brief.read_text(encoding="utf-8"), _run_id(root))
    original = brief.read_bytes()
    capture()
    assert brief.read_bytes() == original


def test_status_sh_includes_dash_mapping_and_recording_does_not_change_other_state(
    started_run,
) -> None:
    # Claim: status.sh includes status(root) under dash, and recording completed
    # leaves other run records unchanged.
    # Falsifier: a Dash completed row changes acceptance/validation files or is omitted from status.
    root, repository, _, capture, home = started_run
    capture()
    before_files = {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and "dash-status" not in path.parts
    }
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "FACTORY_PYTHON": sys.executable,
        "FACTORY_RUNS_DIR": str(root.parent),
    }
    status_before = _REAL_RUN(
        ["bash", str(HARNESS / "status.sh"), "dash-run"],
        cwd=repository,
        capture_output=True,
        text=True,
        env=env,
    )
    dash_status.record(root, "validator", "started", "validator started", delivered=True)
    dash_status.record(root, "validator", "completed", "validator finished", delivered=True)
    after_files = {
        path.relative_to(root): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file() and "dash-status" not in path.parts
    }
    assert after_files == before_files
    status_after = _REAL_RUN(
        ["bash", str(HARNESS / "status.sh"), "dash-run"],
        cwd=repository,
        capture_output=True,
        text=True,
        env=env,
    )
    mapping = dash_status.status(root)
    assert mapping["validator"]["last_agent"]["state"] == "completed"
    parsed = _status_payload(status_after.stdout)
    assert parsed["dash"] == mapping
    if status_before.returncode == 0:
        before_payload = _status_payload(status_before.stdout)
        before_payload.pop("dash", None)
        after_without_dash = dict(parsed)
        after_without_dash.pop("dash", None)
        assert after_without_dash == before_payload


def test_status_sh_reports_unreadable_dash_ledgers_without_failing(started_run) -> None:
    # Claim: a malformed Dash ledger makes status.sh print dash {"error": "unreadable"}
    # and still exit 0 with every other field unchanged; status(root) still raises.
    # Falsifier: a corrupt ledger fails the status command, or status(root) skips the bad line.
    root, repository, _, capture, home = started_run
    capture()
    dash_status.record(root, "validator", "started", "validator started", delivered=True)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "FACTORY_PYTHON": sys.executable,
        "FACTORY_RUNS_DIR": str(root.parent),
    }
    status_before = _REAL_RUN(
        ["bash", str(HARNESS / "status.sh"), "dash-run"],
        cwd=repository,
        capture_output=True,
        text=True,
        env=env,
    )
    assert status_before.returncode == 0, status_before.stdout + status_before.stderr
    before_payload = _status_payload(status_before.stdout)
    ledger = root / "dash-status" / "validator.jsonl"
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write("{not-json\n")
    status_after = _REAL_RUN(
        ["bash", str(HARNESS / "status.sh"), "dash-run"],
        cwd=repository,
        capture_output=True,
        text=True,
        env=env,
    )
    assert status_after.returncode == 0, status_after.stdout + status_after.stderr
    after_payload = _status_payload(status_after.stdout)
    assert after_payload["dash"] == {"error": "unreadable"}
    before_without_dash = dict(before_payload)
    after_without_dash = dict(after_payload)
    before_without_dash.pop("dash", None)
    after_without_dash.pop("dash", None)
    assert after_without_dash == before_without_dash
    with pytest.raises(ValueError):
        dash_status.status(root)


def test_coordinator_and_kickoff_launches_set_no_factory_dash_variable(
    started_run, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claim: coordinator and kickoff launches set no FACTORY_DASH_ variable.
    # Falsifier: a launch still exports a withdrawn spool or run variable.
    root, repository, binary, capture, _ = started_run
    calls = capture()
    _assert_no_factory_dash_variable("\n".join(" ".join(call) for call in calls))
    for role in ("validator", "orchestrator"):
        seat = root / role
        if not seat.exists():
            continue
        for path in seat.rglob("*"):
            if path.is_file():
                _assert_no_factory_dash_variable(
                    path.read_text(encoding="utf-8", errors="replace")
                )

    kickoff_root = run_record.create(
        root.parent, "dash-kickoff", repository, b"Keep this exact task.\n"
    )
    monkeypatch.setenv("FACTORY_VALIDATOR_AGENT", "kickoff")
    kickoff_calls: list[list[str]] = []

    def kickoff_start() -> None:
        def tmux_only(argv, **kwargs):
            if argv == ["ps", "-A", "-o", "pid=,ppid=,lstart=,stat=,time="]:
                return subprocess.CompletedProcess(argv, 0, "", "")
            assert argv[0] == str(binary / "tmux")
            kickoff_calls.append(argv)
            if "has-session" in argv:
                return subprocess.CompletedProcess(
                    argv, 1, "", "can't find session: dash-kickoff"
                )
            return subprocess.CompletedProcess(argv, 0)

        with monkeypatch.context() as isolated:
            isolated.setattr(subprocess, "run", tmux_only)
            run_record.start(root.parent, "dash-kickoff")

    kickoff_start()
    _assert_no_factory_dash_variable(
        "\n".join(" ".join(call) for call in kickoff_calls)
    )
    brief = (kickoff_root / "validator" / "BRIEF.md").read_text(encoding="utf-8")
    _assert_no_factory_dash_variable(brief)


def test_operator_mcp_configuration_is_left_untouched(started_run) -> None:
    # Claim: Factory does not read or rewrite the operator's agent MCP configuration.
    # Falsifier: start or a status record edits a canary MCP file in the synthetic HOME.
    root, _, _, capture, home = started_run
    cursor = home / ".cursor"
    cursor.mkdir()
    canary = cursor / "mcp.json"
    original = '{"mcpServers":{"operator-owned":{"command":"true"}}}\n'
    canary.write_text(original, encoding="utf-8")
    capture()
    dash_status.record(
        root, "validator", "started", delivered=False, reason="not-configured"
    )
    assert canary.read_text(encoding="utf-8") == original
